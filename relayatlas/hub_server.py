"""RelayAtlas Hub HTTP Server (pure Python stdlib, ThreadingHTTPServer).

Security posture:
- Defaults to strict loopback (`127.0.0.1:18790`).
- Refuses to bind non-loopback hosts unless `probe_token` is configured.
- Verifies HMAC-SHA256 (`X-Relay-Node`, `X-Relay-Ts`, `X-Relay-Sig`) with ±300s replay
  window on all `/api/v1/probe/*` endpoints whenever `probe_token` is configured.
- Enforces local origin/host checks on browser mutation routes to block CSRF/rebinding.
"""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import platform
import socket
import threading
import time
import uuid
from datetime import datetime
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from . import __version__
from .adapters import scan_all_local
from .baton import compile_baton, create_dispatch_ticket
from .clustering import build_graph_payload, run_clustering
from .config import AppConfig, save_settings
from .demo import get_demo_transcript, seed_demo_store
from .llm_enricher import collect_pending_from_store, enrich_store_local, resolve_llm_endpoint
from .models import GraphEdge, MachineNode, SessionRecord
from .scrubber import SecretScrubber
from .storage import AtlasStore
from .transcript import read_local_transcript

MAX_BODY_BYTES = 8 * 1024 * 1024
VALID_STATUSES = {"action", "doing", "ready", "done", "paused"}
VALID_DISPATCH_STATUSES = {"pending", "running", "done", "cancelled"}
REPLAY_WINDOW_SECS = 300
SESSION_TTL_SECS = 7 * 86400
SESSION_COOKIE_NAME = "ra_sess"
TEMPLATE_PATH = Path(__file__).resolve().parent / "web" / "template.html"

# Intentionally neutral unauthenticated login gate (exposes zero project/customer identifiers)
_NEUTRAL_LOGIN_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; form-action 'self'">
<title>Sign In</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100dvh;display:grid;place-items:center;background:#0f141d;color:#edf2fc;font:14px/1.5 system-ui,sans-serif}
form{width:min(360px,92vw);padding:28px;border-radius:16px;background:#161e2b;border:1px solid #344051;box-shadow:0 16px 48px #0006}
h1{margin:0 0 18px;font-size:18px;font-weight:600}
input{width:100%;padding:11px 12px;border-radius:9px;border:1px solid #344051;background:#1e2837;color:#edf2fc;font:inherit;outline:none}
input:focus{border-color:#93baff}
button{margin-top:14px;width:100%;padding:11px;border:0;border-radius:9px;background:#28539b;color:#fff;font:600 14px system-ui,sans-serif;cursor:pointer}
button:hover{filter:brightness(1.12)}
p{margin:10px 0 0;min-height:20px;font-size:12px;color:#f87171}
</style>
</head>
<body>
<form id="f" method="post" action="/api/v1/auth/login">
<h1>Access Verification</h1>
<input id="p" name="passcode" type="password" placeholder="Passcode" autocomplete="current-password" required autofocus>
<button type="submit">Continue</button>
<p id="e"></p>
</form>
<script>
'use strict';
document.getElementById('f').onsubmit=async ev=>{
 ev.preventDefault();
 const e=document.getElementById('e');e.textContent='';
 try{
  const r=await fetch('/api/v1/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({passcode:document.getElementById('p').value})});
  if(r.ok){location.replace('/');return}
  e.textContent='Invalid passcode';
 }catch{e.textContent='Connection failed'}
};
</script>
</body>
</html>"""


def _make_session_cookie(ui_token: str, expires_at: int) -> str:
    sig = hmac.new(ui_token.encode("utf-8"), f"sess:{expires_at}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{expires_at}.{sig}"


def _verify_session_cookie(ui_token: str, cookie_val: str) -> bool:
    if not ui_token or not cookie_val or "." not in cookie_val:
        return False
    exp_str, sig = cookie_val.split(".", 1)
    try:
        exp_val = int(exp_str)
    except ValueError:
        return False
    if exp_val < int(time.time()):
        return False
    expected = hmac.new(ui_token.encode("utf-8"), f"sess:{exp_val}".encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig.strip().lower())


def scan_and_cluster(
    store: AtlasStore,
    config: AppConfig,
    extra_grok_paths: list[str | Path] | None = None,
) -> dict[str, Any]:
    """Scan all local AI tools read-only, persist scrubbed records, and run clustering."""
    sessions, edges, active_tools = scan_all_local(config.node_id, extra_grok_paths=extra_grok_paths)
    store.upsert_sessions(sessions)
    store.upsert_edges(edges)
    workspaces = sorted({s.cwd for s in sessions if s.cwd})[:30]
    store.upsert_machine(
        MachineNode(
            machine_id=config.node_id,
            hostname=socket.gethostname(),
            os_name=f"{platform.system()} {platform.release()}",
            status="online",
            active_tools=active_tools,
            session_count=len(sessions),
            workspaces=workspaces,
            last_seen=time.time(),
            meta={"role": "hub"},
        )
    )
    clusters, relays, _ = run_clustering(store, config)
    return {
        "ok": True,
        "machine_id": config.node_id,
        "active_tools": active_tools,
        "sessions": len(sessions),
        "edges": len(edges),
        "clusters": len(clusters),
        "relay_edges": len(relays),
    }


def render_html(payload: dict[str, Any], template_path: Path = TEMPLATE_PATH) -> str:
    template = template_path.read_text(encoding="utf-8")
    embedded = (
        json.dumps(payload, ensure_ascii=False, allow_nan=False)
        .replace("<", r"\u003c")
        .replace("\u2028", r"\u2028")
        .replace("\u2029", r"\u2029")
    )
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    html = template.replace("__BUILD_TIME__", stamp)
    star_marker = "/*__STARGRAPH_JS__*/"
    if star_marker in html:
        star_path = template_path.parent / "stargraph.js"
        star_js = star_path.read_text(encoding="utf-8") if star_path.is_file() else ""
        html = html.replace(star_marker, star_js, 1)
    marker = "/*__RELAYATLAS_DATA__*/"
    if marker not in html:
        raise RuntimeError(f"Template missing marker {marker}")
    return html.replace(marker, embedded, 1)


def export_offline_html(
    store: AtlasStore,
    config: AppConfig,
    output_path: Path,
    *,
    privacy: bool = False,
) -> Path:
    payload = build_graph_payload(store, config, privacy=privacy, mode="offline")
    html = render_html(payload)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(output_path)
    return output_path


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val or default)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        num = float(val or default)
        return num if num == num and num not in (float("inf"), float("-inf")) else default
    except (TypeError, ValueError):
        return default


def verify_probe_hmac(
    token: str,
    ts_header: str,
    sig_header: str,
    raw_body: bytes,
    *,
    method: str = "POST",
    path: str = "",
    node_id: str = "",
    nonce: str = "",
    seen_nonces: dict[str, float] | None = None,
) -> tuple[bool, str]:
    if not token:
        return True, ""
    if not ts_header or not sig_header or not nonce or not node_id:
        return False, "missing hmac headers"
    try:
        ts_val = int(ts_header)
    except (TypeError, ValueError):
        return False, "invalid timestamp"
    now = time.time()
    if abs(now - ts_val) > REPLAY_WINDOW_SECS:
        return False, "timestamp outside replay window"
    body_hash = hashlib.sha256(raw_body).hexdigest()
    msg = f"{method.upper()}\n{path}\n{node_id}\n{ts_header}\n{nonce}\n{body_hash}".encode("utf-8")
    expected = hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    try:
        sig_clean = sig_header.strip().lower()
        if not hmac.compare_digest(expected, sig_clean):
            return False, "signature mismatch"
    except (TypeError, ValueError):
        return False, "invalid signature"
    if seen_nonces is not None:
        cutoff = now - REPLAY_WINDOW_SECS
        for k in [k for k, t in seen_nonces.items() if t < cutoff]:
            del seen_nonces[k]
        replay_key = f"{node_id}:{nonce}"
        if replay_key in seen_nonces:
            return False, "replay detected"
        seen_nonces[replay_key] = now
    return True, ""


def _parse_remote_session(raw: dict[str, Any], fallback_machine: str) -> SessionRecord | None:
    tool = str(raw.get("tool") or "").strip().lower()
    if tool not in {"antigravity", "codex", "claude", "opencode", "grok", "cursor", "workbuddy", "doubao", "manual"}:
        return None
    source_id = str(raw.get("source_id") or "").strip()
    if not source_id:
        return None
    machine_id = str(raw.get("machine_id") or fallback_machine).strip() or fallback_machine
    status = str(raw.get("status") or "done").strip().lower()
    if status not in VALID_STATUSES:
        status = "done"
    return SessionRecord(
        machine_id=machine_id,
        tool=tool,  # type: ignore[arg-type]
        source_id=source_id,
        title=str(raw.get("title") or source_id),
        raw_title=str(raw.get("raw_title") or raw.get("title") or source_id),
        summary=str(raw.get("summary") or ""),
        first_prompt=str(raw.get("first_prompt") or ""),
        last_message=str(raw.get("last_message") or ""),
        status=status,  # type: ignore[arg-type]
        cwd=str(raw.get("cwd") or ""),
        git_origin_url=str(raw.get("git_origin_url") or ""),
        git_branch=str(raw.get("git_branch") or ""),
        model=str(raw.get("model") or ""),
        tokens_used=_safe_int(raw.get("tokens_used")),
        step_count=_safe_int(raw.get("step_count")),
        parent_source_id=str(raw.get("parent_source_id") or ""),
        created_at=_safe_float(raw.get("created_at")),
        updated_at=_safe_float(raw.get("updated_at")),
        tags=[str(t) for t in (raw.get("tags") or []) if t],
        artifacts=[str(a) for a in (raw.get("artifacts") or []) if a],
        content_hash=str(raw.get("content_hash") or ""),
        archived=bool(raw.get("archived")),
        raw_meta=raw.get("raw_meta") if isinstance(raw.get("raw_meta"), dict) else {},
    )


def _parse_remote_edge(raw: dict[str, Any]) -> GraphEdge | None:
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in {"spawn", "parent", "relay"}:
        return None
    src = str(raw.get("src_uid") or "").strip()
    dst = str(raw.get("dst_uid") or "").strip()
    if not src or not dst:
        return None
    return GraphEdge(
        src_uid=src,
        dst_uid=dst,
        kind=kind,  # type: ignore[arg-type]
        edge_id=str(raw.get("edge_id") or ""),
        weight=_safe_float(raw.get("weight"), 1.0),
        label=str(raw.get("label") or ""),
        meta=raw.get("meta") if isinstance(raw.get("meta"), dict) else {},
    )


class RelayAtlasHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(
        self,
        server_address: tuple[str, int],
        store: AtlasStore,
        config: AppConfig,
        *,
        template_path: Path = TEMPLATE_PATH,
    ) -> None:
        self.store = store
        self.config = config
        self.template_path = template_path
        self.cluster_lock = threading.Lock()
        self.replay_lock = threading.Lock()
        self.graph_cache_lock = threading.RLock()
        self.graph_cache: dict[tuple[float, bool, bool], tuple[float, bytes, bytes, str]] = {}
        self.latest_graph_by_flags: dict[tuple[bool, bool], tuple[float, float, bytes, bytes, str]] = {}
        self._warming_flags: set[tuple[bool, bool]] = set()
        self._shell_cache_lock = threading.Lock()
        self._shell_cache: dict[tuple[float, float, bool, bool], tuple[bytes, bytes]] = {}
        self._dispatch_hint_lock = threading.Lock()
        self._dispatch_hint_mtime: float = -1.0
        self._pending_dispatch_machines: set[str] = set()
        self.transcript_lock = threading.Lock()
        self.transcript_jobs: dict[str, dict[str, Any]] = {}
        self.transcript_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.seen_nonces: dict[str, float] = {}
        self.allowed_hosts = {"127.0.0.1", "localhost", "::1"}
        super().__init__(server_address, HubRequestHandler)
        # Pre-warm default live graph snapshot in background so first F5 hits warm RAM (<20ms)
        self.trigger_background_warm(privacy=False, include_noise=False)

    def get_cached_shell_bytes(self, *, privacy: bool, include_noise: bool) -> tuple[bytes, bytes]:
        tpl_mtime = self.template_path.stat().st_mtime if self.template_path.is_file() else 0.0
        star_path = self.template_path.parent / "stargraph.js"
        star_mtime = star_path.stat().st_mtime if star_path.is_file() else 0.0
        key = (tpl_mtime, star_mtime, privacy, include_noise)
        with self._shell_cache_lock:
            hit = self._shell_cache.get(key)
            if hit is not None:
                return hit
        shell_payload = {
            "ok": True,
            "mode": "live",
            "deferred": True,
            "demo": bool(self.config.demo_mode),
            "appName": self.config.app_name,
            "privacy": privacy,
            "includeNoise": include_noise,
        }
        raw = render_html(shell_payload, self.template_path).encode("utf-8")
        gz = gzip.compress(raw, compresslevel=5)
        with self._shell_cache_lock:
            if len(self._shell_cache) >= 8:
                self._shell_cache.clear()
            self._shell_cache[key] = (raw, gz)
        return raw, gz

    def list_pending_commands_fast(self, machine_id: str) -> list[dict[str, Any]]:
        mtime = self.store.get_state_mtime()
        with self._dispatch_hint_lock:
            if self._dispatch_hint_mtime == mtime and machine_id not in self._pending_dispatch_machines:
                return []
        all_pending = self.store.list_dispatches(status="pending")
        machines = {str(d.get("target_machine") or "") for d in all_pending if d.get("target_machine")}
        with self._dispatch_hint_lock:
            self._dispatch_hint_mtime = self.store.get_state_mtime()
            self._pending_dispatch_machines = machines
        return [d for d in all_pending if str(d.get("target_machine") or "") == machine_id]

    def claim_transcript_jobs(self, machine_id: str) -> list[dict[str, Any]]:
        now = time.time()
        jobs: list[dict[str, Any]] = []
        with self.transcript_lock:
            expired = [k for k, j in self.transcript_jobs.items() if now - j["created_at"] > 180]
            for k in expired:
                self.transcript_jobs.pop(k, None)
            for j in self.transcript_jobs.values():
                if j["machine_id"] == machine_id and j["status"] == "pending":
                    j["status"] = "claimed"
                    jobs.append({
                        "request_id": j["id"],
                        "uid": j["uid"],
                        "tool": j["tool"],
                        "source_id": j["source_id"],
                        "max_turns": j["max_turns"],
                    })
        return jobs

    def _build_and_store_graph_bytes(self, *, privacy: bool, include_noise: bool) -> tuple[bytes, bytes, str]:
        mtime = self.store.get_state_mtime()
        payload = build_graph_payload(
            self.store, self.config, privacy=privacy, include_noise=include_noise, mode="live"
        )
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        gz = gzip.compress(raw, compresslevel=5)
        etag = f'"{mtime:.6f}-{int(privacy)}-{int(include_noise)}-{len(raw)}"'
        now = time.time()
        key = (mtime, privacy, include_noise)
        with self.graph_cache_lock:
            if len(self.graph_cache) >= 8:
                self.graph_cache.clear()
            self.graph_cache[key] = (now, raw, gz, etag)
            self.latest_graph_by_flags[(privacy, include_noise)] = (now, mtime, raw, gz, etag)
        return raw, gz, etag

    def trigger_background_warm(self, *, privacy: bool, include_noise: bool) -> None:
        fkey = (privacy, include_noise)
        with self.graph_cache_lock:
            if fkey in self._warming_flags:
                return
            self._warming_flags.add(fkey)

        def _worker() -> None:
            try:
                self._build_and_store_graph_bytes(privacy=privacy, include_noise=include_noise)
            except Exception:
                pass
            finally:
                with self.graph_cache_lock:
                    self._warming_flags.discard(fkey)

        threading.Thread(target=_worker, daemon=True).start()

    def get_cached_graph_bytes(self, *, privacy: bool, include_noise: bool, allow_stale: bool = False) -> tuple[bytes, bytes, str]:
        mtime = self.store.get_state_mtime()
        key = (mtime, privacy, include_noise)
        now = time.time()
        stale_hit: tuple[bytes, bytes, str] | None = None
        with self.graph_cache_lock:
            hit = self.graph_cache.get(key)
            if hit and (now - hit[0]) < 45.0:
                return hit[1], hit[2], hit[3]
            if allow_stale:
                prev = self.latest_graph_by_flags.get((privacy, include_noise))
                if prev is not None:
                    stale_hit = (prev[2], prev[3], prev[4])
        if stale_hit is not None:
            self.trigger_background_warm(privacy=privacy, include_noise=include_noise)
            return stale_hit
        return self._build_and_store_graph_bytes(privacy=privacy, include_noise=include_noise)


class HubRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: RelayAtlasHTTPServer  # type: ignore[assignment]

    def setup(self) -> None:
        self.request.settimeout(15.0)
        super().setup()

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _is_loopback_client(self) -> bool:
        peer = (self.client_address[0] or "").strip()
        return peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _has_valid_ui_auth(self) -> bool:
        ui_token = self.server.config.ui_token
        if not ui_token:
            return False
        auth = (self.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            if hmac.compare_digest(auth[7:].strip(), ui_token):
                return True
        raw_cookie = self.headers.get("Cookie") or ""
        if raw_cookie:
            jar = SimpleCookie()
            try:
                jar.load(raw_cookie)
            except Exception:
                return False
            morsel = jar.get(SESSION_COOKIE_NAME)
            if morsel and _verify_session_cookie(ui_token, morsel.value):
                return True
        return False

    @staticmethod
    def _extract_hostname(host_header: str) -> str:
        raw = (host_header or "").strip().lower()
        if not raw:
            return ""
        if raw.startswith("["):
            end = raw.find("]")
            return raw[1:end] if end > 1 else ""
        if ":" in raw:
            return raw.rsplit(":", 1)[0]
        return raw

    def _is_same_host_origin(self) -> bool:
        sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sfs == "cross-site":
            return False
        host = self._extract_hostname(self.headers.get("Host") or "")
        origin = self.headers.get("Origin")
        if origin is not None:
            parsed = urlparse(origin.strip())
            ohost = (parsed.hostname or "").lower()
            if not ohost:
                return False
            if ohost != host and ohost not in self.server.allowed_hosts:
                return False
        return True

    def _is_browser_allowed(self) -> bool:
        if self._is_loopback_client():
            host = self._extract_hostname(self.headers.get("Host") or "")
            if not host or host not in self.server.allowed_hosts:
                return False
            return self._is_same_host_origin()
        if self.server.config.ui_token and self._is_same_host_origin() and self._has_valid_ui_auth():
            return True
        return False

    def _accepts_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        payload: bytes,
        extra_headers: dict[str, str] | None = None,
        *,
        pre_gzipped: bytes | None = None,
    ) -> None:
        headers = dict(extra_headers or {})
        body = payload
        if pre_gzipped is not None and self._accepts_gzip():
            body = pre_gzipped
            headers["Content-Encoding"] = "gzip"
            headers["Vary"] = "Accept-Encoding"
            headers["X-Uncompressed-Length"] = str(len(payload))
        elif (
            pre_gzipped is None
            and len(payload) >= 1024
            and self._accepts_gzip()
            and content_type.startswith(("text/html", "application/json"))
        ):
            body = gzip.compress(payload, compresslevel=5)
            headers["Content-Encoding"] = "gzip"
            headers["Vary"] = "Accept-Encoding"
            headers["X-Uncompressed-Length"] = str(len(payload))
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", raw)

    def _read_raw_body(self) -> bytes | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid content-length"})
            return None
        if length < 0 or length > MAX_BODY_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "body out of bounds"})
            return None
        return self.rfile.read(length) if length > 0 else b""

    def _parse_json(self, raw: bytes) -> dict[str, Any] | None:
        if not raw:
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid json"})
            return None
        if not isinstance(parsed, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "json object required"})
            return None
        return parsed

    def _check_probe_auth(self, method: str, raw_body: bytes) -> str | None:
        node_id = (self.headers.get("X-Relay-Node") or "").strip()
        if not self.server.config.probe_token:
            if not self._is_browser_allowed():
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "loopback only without token"})
                return None
            return node_id
        with self.server.replay_lock:
            ok, err = verify_probe_hmac(
                self.server.config.probe_token,
                self.headers.get("X-Relay-Ts") or "",
                self.headers.get("X-Relay-Sig") or "",
                raw_body,
                method=method,
                path=self.path,
                node_id=node_id,
                nonce=self.headers.get("X-Relay-Nonce") or "",
                seen_nonces=self.server.seen_nonces,
            )
        if not ok:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": err})
            return None
        return node_id

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/v1/health":
            if self._is_browser_allowed():
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "service": "relayatlas-hub",
                        "appName": self.server.config.app_name,
                        "version": __version__,
                        "nodeId": self.server.config.node_id,
                        "host": self.server.config.host,
                        "port": self.server.config.port,
                    },
                )
            else:
                self._send_json(HTTPStatus.OK, {"ok": True})
            return

        if path == "/api/v1/probe/poll":
            auth_node = self._check_probe_auth("GET", b"")
            if auth_node is None:
                return
            machine_id = (qs.get("machine_id") or [auth_node])[0].strip()
            if not machine_id or (auth_node and machine_id != auth_node):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "machine_id mismatch"})
                return
            pending = self.server.list_pending_commands_fast(machine_id)
            jobs = self.server.claim_transcript_jobs(machine_id)
            self._send_json(HTTPStatus.OK, {"ok": True, "commands": pending, "jobs": jobs})
            return

        if path == "/api/v1/probe/commands":
            auth_node = self._check_probe_auth("GET", b"")
            if auth_node is None:
                return
            machine_id = (qs.get("machine_id") or [auth_node])[0].strip()
            if not machine_id or (auth_node and machine_id != auth_node):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "machine_id mismatch"})
                return
            pending = self.server.list_pending_commands_fast(machine_id)
            self._send_json(HTTPStatus.OK, {"ok": True, "commands": pending})
            return

        if path == "/api/v1/probe/transcript-jobs":
            auth_node = self._check_probe_auth("GET", b"")
            if auth_node is None:
                return
            machine_id = (qs.get("machine_id") or [auth_node])[0].strip()
            if not machine_id or (auth_node and machine_id != auth_node):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "machine_id mismatch"})
                return
            jobs = self.server.claim_transcript_jobs(machine_id)
            self._send_json(HTTPStatus.OK, {"ok": True, "jobs": jobs})
            return

        if path == "/api/v1/probe/llm-pending":
            auth_node = self._check_probe_auth("GET", b"")
            if auth_node is None:
                return
            max_s = min(1500, max(1, _safe_int((qs.get("max_sessions") or ["600"])[0], 600)))
            all_s = (qs.get("all") or ["0"])[0] in ("1", "true", "yes")
            p_sess, p_clu = collect_pending_from_store(self.server.store, max_sessions=max_s, all_sessions=all_s)
            self._send_json(HTTPStatus.OK, {"ok": True, "sessions": p_sess, "clusters": p_clu})
            return

        if not self._is_browser_allowed():
            if path in ("/", "/index.html") and self.server.config.ui_token:
                self._send_bytes(HTTPStatus.UNAUTHORIZED, "text/html; charset=utf-8", _NEUTRAL_LOGIN_HTML.encode("utf-8"))
                return
            self._send_json(HTTPStatus.UNAUTHORIZED if self.server.config.ui_token else HTTPStatus.FORBIDDEN, {"ok": False, "error": "unauthorized"})
            return

        privacy = (qs.get("privacy") or ["0"])[0] in ("1", "true", "yes")
        include_noise = (qs.get("include_noise") or ["0"])[0] in ("1", "true", "yes")

        if path in ("/", "/index.html"):
            # Serve cached pre-gzipped lightweight app shell immediately (<5ms)
            raw_shell, gz_shell = self.server.get_cached_shell_bytes(privacy=privacy, include_noise=include_noise)
            self._send_bytes(HTTPStatus.OK, "text/html; charset=utf-8", raw_shell, pre_gzipped=gz_shell)
            return

        if path == "/api/v1/graph":
            allow_stale = (qs.get("swr") or ["0"])[0] in ("1", "true", "yes")
            raw, gz, etag = self.server.get_cached_graph_bytes(
                privacy=privacy, include_noise=include_noise, allow_stale=allow_stale
            )
            inm = (self.headers.get("If-None-Match") or "").strip()
            if inm and inm == etag:
                self.send_response(HTTPStatus.NOT_MODIFIED)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            self._send_bytes(
                HTTPStatus.OK,
                "application/json; charset=utf-8",
                raw,
                extra_headers={"ETag": etag},
                pre_gzipped=gz,
            )
            return

        if path == "/api/v1/transcript/result":
            req_id = (qs.get("id") or [""])[0].strip()
            with self.server.transcript_lock:
                job = self.server.transcript_jobs.get(req_id)
                if not job:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "request not found or expired"})
                    return
                if job["status"] == "done":
                    res = dict(job["result"] or {})
                    res.setdefault("ok", True)
                    res["pending"] = False
                    self._send_json(HTTPStatus.OK, res)
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "pending": True, "requestId": req_id, "machine": job["machine_id"]})
                return

        if path == "/api/v1/settings":
            cfg = self.server.config
            if cfg.demo_mode:
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "demo": True,
                        "llmBaseUrl": "",
                        "llmModel": "",
                        "hasApiKey": False,
                        "maskedKey": "",
                        "nodeId": cfg.node_id,
                        "port": cfg.port,
                        "hasProbeToken": False,
                    },
                )
                return
            eff_url, eff_key, eff_model = resolve_llm_endpoint(cfg)
            masked = (eff_key[:4] + "••••" + eff_key[-2:]) if len(eff_key) >= 8 else ("••••" if eff_key else "")
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "llmBaseUrl": cfg.llm_base_url or eff_url,
                    "llmModel": cfg.llm_model or eff_model,
                    "hasApiKey": bool(eff_key),
                    "maskedKey": masked,
                    "nodeId": cfg.node_id,
                    "port": cfg.port,
                    "hasProbeToken": bool(cfg.probe_token),
                },
            )
            return

        if path == "/api/v1/search":
            q = (qs.get("q") or [""])[0].strip()
            try:
                limit = min(200, max(1, int((qs.get("limit") or ["50"])[0])))
            except ValueError:
                limit = 50
            hits = self.server.store.search_fts(q, limit=limit)
            self._send_json(HTTPStatus.OK, {"ok": True, "query": q, "hits": hits})
            return

        if path == "/api/v1/export/html":
            payload = build_graph_payload(self.server.store, self.server.config, privacy=privacy, include_noise=include_noise, mode="offline")
            html = render_html(payload, self.server.template_path).encode("utf-8")
            fname = "mindmesh-privacy-snapshot.html" if privacy else "mindmesh-snapshot.html"
            self._send_bytes(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                html,
                extra_headers={"Content-Disposition": f'attachment; filename="{fname}"'},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        raw = self._read_raw_body()
        if raw is None:
            return

        # UI authentication routes (when ui_token is enabled)
        if path == "/api/v1/auth/login":
            if not self.server.config.ui_token or not self._is_same_host_origin():
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "forbidden"})
                return
            body = self._parse_json(raw)
            if body is None:
                return
            passcode = str(body.get("passcode") or "").strip()
            if not passcode or not hmac.compare_digest(passcode, self.server.config.ui_token):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "invalid passcode"})
                return
            expires_at = int(time.time()) + SESSION_TTL_SECS
            cookie_val = _make_session_cookie(self.server.config.ui_token, expires_at)
            self._send_bytes(
                HTTPStatus.OK,
                "application/json; charset=utf-8",
                b'{"ok":true}',
                extra_headers={
                    "Set-Cookie": f"{SESSION_COOKIE_NAME}={cookie_val}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_TTL_SECS}",
                },
            )
            return

        if path == "/api/v1/auth/logout":
            self._send_bytes(
                HTTPStatus.OK,
                "application/json; charset=utf-8",
                b'{"ok":true}',
                extra_headers={"Set-Cookie": f"{SESSION_COOKIE_NAME}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"},
            )
            return

        # Probe federation routes (HMAC verified)
        if path.startswith("/api/v1/probe/"):
            auth_node = self._check_probe_auth("POST", raw)
            if auth_node is None:
                return
            body = self._parse_json(raw)
            if body is None:
                return
            self._handle_probe_post(path, body, auth_node)
            return

        # Local or authenticated browser routes
        if not self._is_browser_allowed():
            self._send_json(HTTPStatus.UNAUTHORIZED if self.server.config.ui_token else HTTPStatus.FORBIDDEN, {"ok": False, "error": "unauthorized"})
            return
        body = self._parse_json(raw)
        if body is None:
            return
        self._handle_browser_post(path, body)

    def _handle_probe_post(self, path: str, body: dict[str, Any], auth_node: str) -> None:
        if path == "/api/v1/probe/heartbeat":
            machine_id = str(body.get("machine_id") or auth_node).strip()
            if not machine_id or (auth_node and machine_id != auth_node):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "machine_id mismatch"})
                return
            node = MachineNode(
                machine_id=machine_id[:80],
                hostname=str(body.get("hostname") or machine_id)[:120],
                os_name=str(body.get("os_name") or "")[:80],
                status=str(body.get("status") or "online")[:24],
                active_tools=[str(t) for t in (body.get("active_tools") or [])[:12]],
                session_count=_safe_int(body.get("session_count")),
                workspaces=[str(w) for w in (body.get("workspaces") or [])[:40]],
                last_seen=time.time(),
                meta={"probe_version": str(body.get("probe_version") or "")},
            )
            self.server.store.upsert_machine(node, heartbeat_only=True)
            self._send_json(HTTPStatus.OK, {"ok": True, "machine_id": node.machine_id})
            return

        if path == "/api/v1/probe/delta":
            machine_id = str(body.get("machine_id") or auth_node).strip()
            if not machine_id or (auth_node and machine_id != auth_node):
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "machine_id mismatch"})
                return
            raw_sessions = body.get("sessions") or []
            raw_edges = body.get("edges") or []
            if not isinstance(raw_sessions, list) or not isinstance(raw_edges, list):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "sessions and edges must be lists"})
                return
            parsed_sessions = [
                rec for item in raw_sessions if isinstance(item, dict)
                and (rec := _parse_remote_session({**item, "machine_id": machine_id}, machine_id)) is not None
            ]
            parsed_edges = [
                ed for item in raw_edges if isinstance(item, dict)
                and (ed := _parse_remote_edge(item)) is not None
            ]
            should_recluster = body.get("recluster", True) is not False and bool(parsed_sessions or parsed_edges)
            with self.server.cluster_lock:
                if parsed_sessions:
                    self.server.store.upsert_sessions(parsed_sessions)
                if parsed_edges:
                    self.server.store.upsert_edges(parsed_edges)
                if should_recluster:
                    run_clustering(self.server.store, self.server.config)
            if parsed_sessions or parsed_edges:
                self.server.trigger_background_warm(privacy=False, include_noise=False)
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "ingested": len(parsed_sessions), "edges": len(parsed_edges)},
            )
            return

        if path == "/api/v1/probe/llm-cache":
            raw_entries = body.get("entries") or []
            if not isinstance(raw_entries, list):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "entries list required"})
                return
            clean_entries: list[tuple[str, str, dict]] = []
            for item in raw_entries[:2000]:
                if not isinstance(item, dict):
                    continue
                key = str(item.get("key") or "").strip()
                model = str(item.get("model") or "")[:80]
                payload = item.get("payload")
                if key.startswith(("sess:", "clu:")) and isinstance(payload, dict):
                    clean_entries.append((key, model, payload))
            saved = self.server.store.set_llm_cache_batch(clean_entries)
            self._send_json(HTTPStatus.OK, {"ok": True, "saved": saved})
            return

        if path == "/api/v1/probe/transcript-result":
            req_id = str(body.get("request_id") or "").strip()
            with self.server.transcript_lock:
                job = self.server.transcript_jobs.get(req_id)
                if not job:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "transcript job not found"})
                    return
                if auth_node and job["machine_id"] != auth_node:
                    self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "transcript ownership mismatch"})
                    return
                raw_turns = body.get("turns") or []
                clean_turns = []
                if isinstance(raw_turns, list):
                    for item in raw_turns[:160]:
                        if not isinstance(item, dict):
                            continue
                        role = str(item.get("role") or "").lower()
                        if role not in ("user", "assistant"):
                            continue
                        clean_turns.append({
                            "role": role,
                            "text": SecretScrubber.scrub_text(str(item.get("text") or ""))[:5000],
                            "tools": [str(t)[:60] for t in (item.get("tools") or [])[:6]],
                            "ts": _safe_float(item.get("ts"), 0.0),
                        })
                result_obj = {
                    "ok": bool(body.get("ok")),
                    "uid": job["uid"],
                    "machine": job["machine_id"],
                    "tool": job["tool"],
                    "turns": clean_turns,
                    "totalTurns": _safe_int(body.get("totalTurns"), len(clean_turns)),
                    "truncated": bool(body.get("truncated")),
                    "error": str(body.get("error") or ""),
                }
                job["result"] = result_obj
                job["status"] = "done"
                if result_obj["ok"]:
                    if len(self.server.transcript_cache) >= 40:
                        self.server.transcript_cache.clear()
                    self.server.transcript_cache[job["uid"]] = (time.time(), result_obj)
                job["event"].set()
            self._send_json(HTTPStatus.OK, {"ok": True, "request_id": req_id})
            return

        if path.startswith("/api/v1/probe/commands/") and path.endswith("/ack"):
            cmd_id = unquote(path.removeprefix("/api/v1/probe/commands/").removesuffix("/ack")).strip("/")
            status = str(body.get("status") or "done").strip()
            reply = str(body.get("reply") or "").strip()
            if not cmd_id or status not in VALID_DISPATCH_STATUSES:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid ack"})
                return
            existing_cmd = self.server.store.get_dispatch(cmd_id)
            if existing_cmd is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "dispatch not found"})
                return
            if auth_node and existing_cmd.get("target_machine") and existing_cmd["target_machine"] != auth_node:
                self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "dispatch ownership mismatch"})
                return
            self.server.store.update_dispatch(cmd_id, status, reply or None)
            self.server.trigger_background_warm(privacy=False, include_noise=False)
            self._send_json(HTTPStatus.OK, {"ok": True, "id": cmd_id, "status": status})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def _handle_browser_post(self, path: str, body: dict[str, Any]) -> None:
        if path == "/api/v1/transcript/fetch":
            uid = str(body.get("uid") or "").strip()
            force = bool(body.get("force"))
            max_turns = min(160, max(10, _safe_int(body.get("maxTurns"), 120)))
            sess = self.server.store.get_session(uid) if uid else None
            if not sess:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "未找到该会话"})
                return
            if self.server.config.demo_mode:
                res = get_demo_transcript(sess)
                self._send_json(HTTPStatus.OK, res)
                return
            now = time.time()
            if not force:
                with self.server.transcript_lock:
                    cached = self.server.transcript_cache.get(uid)
                    if cached and (now - cached[0]) < 180.0:
                        out = dict(cached[1])
                        out["cached"] = True
                        self._send_json(HTTPStatus.OK, out)
                        return
            mach = str(sess.get("machine_id") or "")
            tool = str(sess.get("tool") or "")
            src_id = str(sess.get("source_id") or "")
            if mach == self.server.config.node_id:
                res = read_local_transcript(tool, src_id, max_turns=max_turns)
                res.update({"uid": uid, "machine": mach, "tool": tool, "cached": False})
                if res.get("ok"):
                    with self.server.transcript_lock:
                        self.server.transcript_cache[uid] = (now, res)
                self._send_json(HTTPStatus.OK, res)
                return

            # Queue on-demand remote probe pull and wait briefly (probes poll every ~2.5s!)
            req_id = "tr-" + uuid.uuid4().hex[:10]
            ev = threading.Event()
            job = {
                "id": req_id,
                "uid": uid,
                "machine_id": mach,
                "tool": tool,
                "source_id": src_id,
                "max_turns": max_turns,
                "status": "pending",
                "created_at": now,
                "event": ev,
                "result": None,
            }
            with self.server.transcript_lock:
                self.server.transcript_jobs[req_id] = job
            if ev.wait(timeout=7.5):
                res = dict(job["result"] or {"ok": False, "error": "探针未返回结果"})
                res["pending"] = False
                self._send_json(HTTPStatus.OK, res)
            else:
                self._send_json(
                    HTTPStatus.ACCEPTED,
                    {"ok": True, "pending": True, "requestId": req_id, "machine": mach},
                )
            return

        if path == "/api/v1/scan":
            with self.server.cluster_lock:
                if self.server.config.demo_mode:
                    summary = seed_demo_store(self.server.store, self.server.config)
                else:
                    summary = scan_and_cluster(self.server.store, self.server.config)
            self.server.trigger_background_warm(privacy=False, include_noise=False)
            graph = build_graph_payload(self.server.store, self.server.config, mode="live")
            graph["scan"] = summary
            self._send_json(HTTPStatus.OK, graph)
            return

        if path == "/api/v1/settings":
            cfg = self.server.config
            if cfg.demo_mode:
                self._send_json(HTTPStatus.OK, {"ok": False, "demo": True, "error": "演示模式已隔离，不会读取或写入本机密钥设置"})
                return
            base_url = str(body.get("llmBaseUrl") or "").strip()
            model = str(body.get("llmModel") or "").strip()
            raw_key = body.get("llmApiKey")
            clear_key = bool(body.get("clearApiKey"))
            if base_url and not base_url.startswith(("http://", "https://")):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Base URL must start with http:// or https://"})
                return
            if clear_key:
                new_key = ""
            elif raw_key is not None and str(raw_key).strip():
                new_key = str(raw_key).strip()
            else:
                new_key = cfg.llm_api_key
            cfg.llm_base_url = base_url
            cfg.llm_model = model
            cfg.llm_api_key = new_key
            save_settings(cfg.data_dir, llm_base_url=base_url, llm_api_key=new_key, llm_model=model)
            eff_url, eff_key, eff_model = resolve_llm_endpoint(cfg)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "llmBaseUrl": cfg.llm_base_url or eff_url,
                    "llmModel": cfg.llm_model or eff_model,
                    "hasApiKey": bool(eff_key),
                },
            )
            return

        if path == "/api/v1/llm/enrich":
            if self.server.config.demo_mode:
                self._send_json(HTTPStatus.OK, {"ok": False, "demo": True, "error": "演示模式不发起外部 LLM API 请求"})
                return
            max_s = min(1000, max(1, _safe_int(body.get("maxSessions"), 300)))
            all_s = bool(body.get("all"))
            stats = enrich_store_local(self.server.store, self.server.config, max_sessions=max_s, all_sessions=all_s)
            self.server.trigger_background_warm(privacy=False, include_noise=False)
            graph = build_graph_payload(self.server.store, self.server.config, mode="live")
            graph["enrich"] = stats
            self._send_json(HTTPStatus.OK, graph)
            return

        if path == "/api/v1/node/update":
            node_id = str(body.get("id") or "").strip()
            if not node_id or node_id == "root":
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid node id"})
                return
            target_type = str(body.get("targetType") or ("cluster" if node_id.startswith("clu-") else "session"))
            existing = self.server.store.get_user_override(node_id) or {}
            changes: dict[str, Any] = {
                k: existing[k]
                for k in ("title", "status", "memo", "next_step", "owner", "path", "cluster_id", "pinned", "deleted")
                if k in existing and existing[k] is not None
            }
            if "status" in body:
                st = str(body["status"]).strip()
                if st not in VALID_STATUSES:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid status"})
                    return
                changes["status"] = st
            for src_key, dst_key in (
                ("title", "title"),
                ("memo", "memo"),
                ("next", "next_step"),
                ("next_step", "next_step"),
                ("owner", "owner"),
                ("path", "path"),
                ("cluster_id", "cluster_id"),
            ):
                if src_key in body and body[src_key] is not None:
                    val = str(body[src_key])
                    if dst_key == "title" and not val.strip():
                        continue
                    changes[dst_key] = val[:2000]
            if "pinned" in body:
                changes["pinned"] = 1 if body["pinned"] else 0
            self.server.store.set_user_override(node_id, target_type=target_type, **changes)
            self.server.trigger_background_warm(privacy=False, include_noise=False)
            graph = build_graph_payload(self.server.store, self.server.config, mode="live")
            self._send_json(HTTPStatus.OK, graph)
            return

        if path == "/api/v1/node/add":
            title = str(body.get("title") or "").strip()
            parent = str(body.get("parent") or "").strip()
            if not title:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "title required"})
                return
            status = str(body.get("status") or "doing").strip()
            if status not in VALID_STATUSES:
                status = "doing"
            source_id = "manual-" + uuid.uuid4().hex[:8]
            now = time.time()
            rec = SessionRecord(
                machine_id=self.server.config.node_id,
                tool="manual",
                source_id=source_id,
                title=title[:120],
                raw_title=title[:200],
                summary=str(body.get("summary") or "").strip()[:1000],
                status=status,  # type: ignore[arg-type]
                cwd=str(body.get("path") or "").strip(),
                created_at=now,
                updated_at=now,
                tags=["manual"],
                raw_meta={"domain_hint": parent} if parent.startswith("dom-") else {},
            )
            with self.server.cluster_lock:
                self.server.store.upsert_sessions([rec])
                override_fields: dict[str, Any] = {"pinned": 1}
                if parent.startswith("clu-"):
                    override_fields["cluster_id"] = parent
                elif parent.startswith("dom-"):
                    dom_clusters = [c for c in self.server.store.list_clusters() if c.get("domain_id") == parent]
                    if dom_clusters:
                        override_fields["cluster_id"] = dom_clusters[0]["cluster_id"]
                elif parent and parent != "root":
                    parent_sess = self.server.store.get_session(parent)
                    if parent_sess:
                        if parent_sess.get("cluster_id"):
                            override_fields["cluster_id"] = parent_sess["cluster_id"]
                        self.server.store.upsert_edges([GraphEdge(parent, rec.uid, "parent", label="manual")])
                if body.get("next"):
                    override_fields["next_step"] = str(body["next"]).strip()[:500]
                self.server.store.set_user_override(rec.uid, target_type="session", **override_fields)
                run_clustering(self.server.store, self.server.config)
            self.server.trigger_background_warm(privacy=False, include_noise=False)
            graph = build_graph_payload(self.server.store, self.server.config, mode="live")
            graph["createdUid"] = rec.uid
            self._send_json(HTTPStatus.OK, graph)
            return

        if path == "/api/v1/node/delete":
            node_id = str(body.get("id") or "").strip()
            if not node_id or node_id == "root" or node_id.startswith("dom-"):
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "cannot delete root or domain"})
                return
            sess = self.server.store.get_session(node_id)
            with self.server.cluster_lock:
                if sess and sess.get("tool") == "manual":
                    self.server.store.delete_session(node_id)
                    self.server.store.delete_user_override(node_id)
                else:
                    self.server.store.set_user_override(node_id, target_type="session", deleted=1)
                run_clustering(self.server.store, self.server.config)
            self.server.trigger_background_warm(privacy=False, include_noise=False)
            graph = build_graph_payload(self.server.store, self.server.config, mode="live")
            self._send_json(HTTPStatus.OK, graph)
            return

        if path == "/api/v1/baton/compile":
            raw_ids = body.get("nodeIds") or ([body.get("nodeId")] if body.get("nodeId") else [])
            node_ids = [str(x).strip() for x in raw_ids if str(x).strip()]
            baton = compile_baton(
                self.server.store,
                node_ids,
                target_tool=str(body.get("targetTool") or "codex").strip().lower(),
                target_machine=str(body.get("targetMachine") or self.server.config.node_id).strip(),
                instruction=str(body.get("instruction") or "").strip(),
                privacy=bool(body.get("privacy")),
            )
            self._send_json(HTTPStatus.OK, {"ok": True, "baton": baton})
            return

        if path == "/api/v1/dispatch":
            instruction = str(body.get("instruction") or "").strip()
            if not instruction:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "instruction required"})
                return
            node_id = str(body.get("nodeId") or "").strip()
            node_ids = [str(x).strip() for x in (body.get("nodeIds") or []) if str(x).strip()]
            if node_id and node_id not in node_ids:
                node_ids.insert(0, node_id)
            node_title = str(body.get("nodeTitle") or "全局指令").strip()
            target_machine = str(body.get("targetMachine") or self.server.config.node_id).strip()
            target_tool = str(body.get("targetTool") or "antigravity").strip().lower()
            baton_md = str(body.get("batonMd") or "").strip()
            if not baton_md and node_ids:
                baton_md = compile_baton(
                    self.server.store,
                    node_ids,
                    target_tool=target_tool,
                    target_machine=target_machine,
                    instruction=instruction,
                )["baton_md"]
            ticket = create_dispatch_ticket(
                self.server.store,
                node_id=node_id,
                node_title=node_title,
                target_machine=target_machine,
                target_tool=target_tool,
                instruction=instruction,
                baton_md=baton_md,
            )
            if node_id and node_id != "root":
                existing = self.server.store.get_user_override(node_id) or {}
                keep = {
                    k: existing[k]
                    for k in ("title", "status", "next_step", "owner", "path", "cluster_id", "pinned", "deleted")
                    if k in existing and existing[k] is not None
                }
                keep["memo"] = instruction[:2000]
                self.server.store.set_user_override(
                    node_id,
                    target_type="cluster" if node_id.startswith("clu-") else "session",
                    **keep,
                )
            graph = build_graph_payload(self.server.store, self.server.config, mode="live")
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "ticket": ticket.to_dict(),
                    "mtime": graph["mtime"],
                    "inbox": graph["inbox"],
                },
            )
            return

        if path == "/api/v1/dispatch/reply":
            ticket_id = str(body.get("id") or "").strip()
            status = str(body.get("status") or "done").strip()
            reply = str(body.get("reply") or "").strip()
            if not ticket_id or status not in VALID_DISPATCH_STATUSES:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "invalid reply"})
                return
            try:
                self.server.store.update_dispatch(ticket_id, status, reply or None)
            except KeyError:
                self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "dispatch not found"})
                return
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "ticket": self.server.store.get_dispatch(ticket_id), "mtime": self.server.store.get_state_mtime()},
            )
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})


def create_server(config: AppConfig, store: AtlasStore, *, template_path: Path = TEMPLATE_PATH) -> RelayAtlasHTTPServer:
    if config.host not in ("127.0.0.1", "localhost", "::1") and not config.probe_token:
        raise ValueError("Refusing to bind non-loopback host without MINDMESH_PROBE_TOKEN / RELAYATLAS_PROBE_TOKEN / --token")
    return RelayAtlasHTTPServer((config.host, config.port), store, config, template_path=template_path)
