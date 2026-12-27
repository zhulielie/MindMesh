"""Command-line entry point for MindMesh (RelayAtlas) Hub, Local Scan, Export, Baton, and Probe."""

from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser
from dataclasses import replace
from pathlib import Path

from . import APP_NAME, __version__
from .baton import compile_baton
from .config import AppConfig, default_data_dir, env
from .demo import seed_demo_store
from .hub_server import create_server, export_offline_html, scan_and_cluster
from .llm_enricher import enrich_pending_items, enrich_store_local
from .probe_agent import get_json, post_json
from .storage import AtlasStore


def _cmd_scan(args: argparse.Namespace, cfg: AppConfig) -> int:
    store = AtlasStore(cfg)
    try:
        summary = scan_and_cluster(store, cfg, extra_grok_paths=args.grok or None)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


def _cmd_hub(args: argparse.Namespace, cfg: AppConfig) -> int:
    cfg = replace(
        cfg,
        host=args.host or cfg.host,
        port=args.port or cfg.port,
        probe_token=args.token if args.token is not None else cfg.probe_token,
        ui_token=args.ui_token if args.ui_token is not None else cfg.ui_token,
        node_id=args.node_id or cfg.node_id,
    )
    store = AtlasStore(cfg)
    try:
        if not args.no_initial_scan:
            summary = scan_and_cluster(store, cfg, extra_grok_paths=args.grok or None)
            print(
                f"[{cfg.app_name}] Scanned {summary['sessions']} sessions across {summary['active_tools']} "
                f"-> {summary['clusters']} clusters, {summary['relay_edges']} relay arcs",
                flush=True,
            )
        server = create_server(cfg, store)
        url_host = "127.0.0.1" if cfg.host == "0.0.0.0" else cfg.host
        url = f"http://{url_host}:{cfg.port}/"
        print(f"[{cfg.app_name}] Hub listening on {url} (bind={cfg.host}:{cfg.port})", flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    finally:
        store.close()


def _cmd_export(args: argparse.Namespace, cfg: AppConfig) -> int:
    store = AtlasStore(cfg)
    try:
        if args.rescan:
            scan_and_cluster(store, cfg)
        out = export_offline_html(store, cfg, Path(args.out), privacy=args.privacy)
        print(str(out.resolve()))
        return 0
    finally:
        store.close()


def _cmd_enrich(args: argparse.Namespace, cfg: AppConfig) -> int:
    if args.hub:
        node_id = args.node_id or cfg.node_id
        token = args.token or cfg.probe_token
        q = f"/api/v1/probe/llm-pending?max_sessions={args.max_sessions}&all={'1' if args.all else '0'}"
        pending = get_json(args.hub, q, node_id, token, timeout=30.0)
        p_sess = pending.get("sessions") or []
        p_clu = pending.get("clusters") or []
        print(
            f"[{cfg.app_name}] Remote pending from {args.hub}: {len(p_sess)} sessions, {len(p_clu)} clusters",
            flush=True,
        )
        pushed = 0

        def flush_batch(done_i: int, total_i: int, batch_entries: list[tuple[str, str, dict[str, str]]]) -> None:
            nonlocal pushed
            chunk = [{"key": k, "model": m, "payload": p} for k, m, p in batch_entries]
            res = post_json(args.hub, "/api/v1/probe/llm-cache", {"entries": chunk}, node_id, token, timeout=30.0)
            pushed += int(res.get("saved") or 0)
            print(f"  [{done_i}/{total_i}] pushed +{len(chunk)} (total={pushed})", flush=True)

        _, stats = enrich_pending_items(
            p_sess, p_clu, config=cfg, batch_size=args.batch_size, workers=args.workers, on_batch=flush_batch
        )
        stats["pushed"] = pushed
        print(json.dumps(stats, ensure_ascii=False, indent=2), flush=True)
        return 0 if stats.get("ok") else 1

    store = AtlasStore(cfg)
    try:
        stats = enrich_store_local(store, cfg, max_sessions=args.max_sessions, all_sessions=args.all)
        print(json.dumps(stats, ensure_ascii=False, indent=2), flush=True)
        return 0 if stats.get("ok") else 1
    finally:
        store.close()


def _cmd_demo(args: argparse.Namespace) -> int:
    demo_dir = Path(args.data_dir).expanduser() if args.data_dir else (default_data_dir() / "demo")
    default_port = int(env("PORT", "18790"))
    demo_cfg = AppConfig(
        app_name=env("APP_NAME", APP_NAME),
        data_dir=demo_dir,
        host=args.host or "127.0.0.1",
        port=args.port or default_port,
        llm_base_url="",
        llm_api_key="",
        llm_model="",
        probe_token="",
        ui_token="",
        node_id="workstation-a",
        demo_mode=True,
    )
    store = AtlasStore(demo_cfg)
    try:
        summary = seed_demo_store(store, demo_cfg)
        print(
            f"[{demo_cfg.app_name} DEMO] Seeded {summary['sessions']} fictional sessions across "
            f"{summary['machines']} machines -> {summary['clusters']} clusters, {summary['relay_edges']} twin-links",
            flush=True,
        )
        if args.seed_only:
            return 0
        server = create_server(demo_cfg, store)
        url = f"http://{demo_cfg.host}:{demo_cfg.port}/"
        print(f"[{demo_cfg.app_name} DEMO] Open {url} (isolated demo mode — zero host files read)", flush=True)
        should_open = bool(args.open) and not bool(getattr(args, "no_open", False)) and not os.getenv("MINDMESH_NO_OPEN")
        if should_open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    finally:
        store.close()


def _cmd_baton(args: argparse.Namespace, cfg: AppConfig) -> int:
    store = AtlasStore(cfg)
    try:
        pkt = compile_baton(
            store,
            args.node_ids,
            target_tool=args.target,
            target_machine=args.machine or cfg.node_id,
            instruction=args.instruction or "",
            privacy=args.privacy,
        )
        print(pkt["baton_md"])
        return 0
    finally:
        store.close()


def _configure_stdio() -> None:
    """Avoid UnicodeEncodeError on legacy Windows cp1252 consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "probe":
        from . import probe_agent

        return probe_agent.main(argv[1:])

    # Ergonomic top-level `--demo` shortcut (`python mindmesh.py --demo [--port 18790] [--no-open]`)
    if argv and argv[0] == "--demo":
        rest = argv[1:]
        has_open_flag = any(f in ("--open", "--no-open", "--seed-only") for f in rest)
        argv = ["demo", *([] if has_open_flag else ["--open"]), *rest]

    parser = argparse.ArgumentParser(
        prog="mindmesh",
        description=f"{APP_NAME} — Zero-dependency multi-machine AI conversation mindmap & Context Baton",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--demo", action="store_true", help="Launch instant 3-machine fictional demo (shortcut for `demo --open`)")
    sub = parser.add_subparsers(dest="command")

    p_hub = sub.add_parser("hub", help="Start the local/LAN MindMesh Hub & interactive mindmap")
    p_hub.add_argument("--host", default="", help="Bind host (default 127.0.0.1; non-loopback requires --token)")
    p_hub.add_argument("--port", type=int, default=0, help="Bind port (default 18790)")
    p_hub.add_argument("--token", default=None, help="Shared HMAC secret for remote probes")
    p_hub.add_argument("--ui-token", default=None, help="Passcode enabling authenticated LAN browser access")
    p_hub.add_argument("--node-id", default="", help="Override local machine node ID")
    p_hub.add_argument("--grok", action="append", default=[], help="Extra Grok/ChatGPT export JSON file or dir")
    p_hub.add_argument("--no-initial-scan", action="store_true", help="Skip local scan at startup")
    p_hub.add_argument("--open", action="store_true", help="Open browser tab automatically")

    p_scan = sub.add_parser("scan", help="Scan local AI tools read-only and update SQLite ledger & clusters")
    p_scan.add_argument("--grok", action="append", default=[], help="Extra Grok/ChatGPT export JSON file or dir")

    p_exp = sub.add_parser("export", help="Export standalone offline single-file HTML mindmap")
    p_exp.add_argument("--out", default="out/mindmesh-snapshot.html", help="Output HTML path")
    p_exp.add_argument("--privacy", action="store_true", help="Anonymize paths for sharing/video demos")
    p_exp.add_argument("--rescan", action="store_true", help="Rescan local tools before exporting")

    p_baton = sub.add_parser("baton", help="Compile a Context Baton Markdown brief from node IDs")
    p_baton.add_argument("node_ids", nargs="+", help="One or more session UIDs or cluster IDs")
    p_baton.add_argument("--target", default="codex", help="Target AI tool (codex|antigravity|claude|opencode|grok)")
    p_baton.add_argument("--machine", default="", help="Target machine ID")
    p_baton.add_argument("--instruction", default="", help="Next-action instruction")
    p_baton.add_argument("--privacy", action="store_true", help="Anonymize paths in baton")

    p_enr = sub.add_parser("enrich", help="Run L2 batch LLM summarization (OpenAI-compatible) into llm_cache")
    p_enr.add_argument("--hub", default="", help="Optional remote Hub URL to pull pending items and push cache")
    p_enr.add_argument("--token", default="", help="Shared HMAC secret for remote Hub")
    p_enr.add_argument("--node-id", default="", help="Probe node ID for HMAC signing")
    p_enr.add_argument("--max-sessions", type=int, default=800, help="Max pending sessions to summarize")
    p_enr.add_argument("--all", action="store_true", help="Summarize all non-noise sessions (not just dirty/long ones)")
    p_enr.add_argument("--batch-size", type=int, default=12, help="Sessions per LLM call")
    p_enr.add_argument("--workers", type=int, default=4, help="Concurrent LLM batch workers")

    p_demo = sub.add_parser("demo", help="Launch instant 3-machine, 6-AI fictional demo showcase (zero setup)")
    p_demo.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    p_demo.add_argument("--port", type=int, default=0, help="Bind port (default 18790)")
    p_demo.add_argument("--data-dir", default="", help="Isolated demo data directory (default data/demo)")
    p_demo.add_argument("--open", action="store_true", help="Open browser tab automatically")
    p_demo.add_argument("--no-open", action="store_true", help="Do not auto-open browser tab")
    p_demo.add_argument("--seed-only", action="store_true", help="Seed demo DB and exit without starting server")

    sub.add_parser("probe", help="Run read-only remote Probe agent (pass --help after probe)")

    args = parser.parse_args(argv)
    if args.command == "demo":
        return _cmd_demo(args)
    if args.command == "hub":
        return _cmd_hub(args, AppConfig())
    if args.command == "scan":
        return _cmd_scan(args, AppConfig())
    if args.command == "export":
        return _cmd_export(args, AppConfig())
    if args.command == "enrich":
        return _cmd_enrich(args, AppConfig())
    if args.command == "baton":
        return _cmd_baton(args, AppConfig())
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
