"""Integration tests for Clustering, Context Baton, Hub HTTP API, HMAC Probe, and Export."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from relayatlas.adapters.claude import ClaudeAdapter
from relayatlas.adapters.doubao import DoubaoAdapter
from relayatlas.adapters.workbuddy import WorkBuddyAdapter
from relayatlas.clustering import build_graph_payload, run_clustering
from relayatlas.config import AppConfig
from relayatlas.hub_server import create_server, verify_probe_hmac
from relayatlas.models import GraphEdge, MachineNode, SessionRecord
from relayatlas.probe_agent import get_json, post_json, sign_request
from relayatlas.storage import AtlasStore


class HubAndProbeIntegrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.template = self.root / "mini-template.html"
        self.template.write_text(
            "<!doctype html><title>__BUILD_TIME__</title><script id='data' type='application/json'>/*__RELAYATLAS_DATA__*/</script>",
            encoding="utf-8",
        )
        self.token = "test-shared-hmac-secret-999"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            free_port = sock.getsockname()[1]
        self.cfg = AppConfig(
            app_name="RelayAtlas",
            data_dir=self.root / "data",
            host="127.0.0.1",
            port=free_port,
            node_id="workstation-a",
            probe_token=self.token,
        )
        self.store = AtlasStore(self.cfg)
        self.addCleanup(self.store.close)
        self._seed_sessions()
        self.server = create_server(self.cfg, self.store, template_path=self.template)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def _seed_sessions(self) -> None:
        now = time.time()
        s1 = SessionRecord(
            machine_id="workstation-a",
            tool="grok",
            source_id="g1",
            title="RelayAtlas Architecture Ideas",
            summary="Design multi-machine mindmap with Context Baton",
            created_at=now - 7200,
            updated_at=now - 7200,
            status="done",
            tags=["mindmesh", "relayatlas"],
        )
        s2 = SessionRecord(
            machine_id="workstation-a",
            tool="antigravity",
            source_id="ag1",
            title="RelayAtlas · Architecture & Mindmap",
            summary="Confirmed Hub + Probe federation protocol",
            cwd="C:/Users/demo/scratch/mindmesh",
            created_at=now - 3600,
            updated_at=now - 3600,
            status="doing",
        )
        s3 = SessionRecord(
            machine_id="workstation-a",
            tool="codex",
            source_id="cx1",
            title="Implement MindMesh adapters and storage",
            summary="14 unit tests green in 0.23s",
            last_message="Wave 1 completed cleanly with WAL read-only snapshot",
            cwd="C:/Users/demo/scratch/mindmesh",
            git_branch="feat/mvp-v01",
            model="gpt-5.4-codex",
            created_at=now - 1200,
            updated_at=now - 600,
            status="doing",
        )
        s4 = SessionRecord(
            machine_id="workstation-a",
            tool="codex",
            source_id="cx2",
            title="Subagent test writer",
            summary="Wrote synthetic fixtures",
            cwd="C:/Users/demo/scratch/mindmesh",
            parent_source_id="cx1",
            created_at=now - 900,
            updated_at=now - 700,
            status="done",
        )
        self.store.upsert_sessions([s1, s2, s3, s4])
        self.store.upsert_edges([GraphEdge(s3.uid, s4.uid, "spawn", label="subagent")])
        self.store.upsert_machine(
            MachineNode(machine_id="workstation-a", hostname="workstation-a", os_name="Windows 11", active_tools=["antigravity", "codex", "grok"], session_count=4)
        )
        run_clustering(self.store, self.cfg)

    def _req(self, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method="POST" if data is not None else "GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def test_hmac_verification_and_replay_window(self) -> None:
        raw = b'{"hello":"world"}'
        nonces: dict[str, float] = {}
        ts, nonce, sig = sign_request(self.token, raw, method="POST", path="/api/v1/probe/delta", machine_id="workstation-b")
        self.assertEqual(
            verify_probe_hmac(self.token, ts, sig, raw, method="POST", path="/api/v1/probe/delta", node_id="workstation-b", nonce=nonce, seen_nonces=nonces),
            (True, ""),
        )
        # Replay with same nonce is rejected
        self.assertFalse(
            verify_probe_hmac(self.token, ts, sig, raw, method="POST", path="/api/v1/probe/delta", node_id="workstation-b", nonce=nonce, seen_nonces=nonces)[0]
        )
        # Path tampering rejected
        self.assertFalse(
            verify_probe_hmac(self.token, ts, sig, raw, method="POST", path="/api/v1/probe/heartbeat", node_id="workstation-b", nonce="fresh-1")[0]
        )
        # Bad signature rejected
        self.assertFalse(
            verify_probe_hmac(self.token, ts, "bad" * 16, raw, method="POST", path="/api/v1/probe/delta", node_id="workstation-b", nonce="fresh-2")[0]
        )
        # Expired timestamp rejected
        old_ts, old_nonce, old_sig = sign_request(self.token, raw, method="POST", path="/api/v1/probe/delta", machine_id="workstation-b", ts=int(time.time()) - 999)
        self.assertFalse(
            verify_probe_hmac(self.token, old_ts, old_sig, raw, method="POST", path="/api/v1/probe/delta", node_id="workstation-b", nonce=old_nonce)[0]
        )

    def test_non_loopback_refuses_without_token(self) -> None:
        bad_cfg = AppConfig(data_dir=self.root / "data2", host="0.0.0.0", port=18795, probe_token="")
        with self.assertRaises(ValueError):
            create_server(bad_cfg, self.store, template_path=self.template)

    def test_graph_overrides_baton_and_dispatch(self) -> None:
        health = self._req("/api/v1/health")
        self.assertTrue(health["ok"])
        graph = self._req("/api/v1/graph")
        self.assertEqual(graph["stats"]["totalSessions"], 4)
        self.assertGreaterEqual(graph["stats"]["relayEdgeCount"], 1)

        # User override persists across re-clustering
        uid = "workstation-a:codex:cx1"
        updated = self._req("/api/v1/node/update", {"id": uid, "status": "ready", "memo": "Ready for review"})
        self.assertTrue(updated["ok"])
        run_clustering(self.store, self.cfg)
        graph2 = self._req("/api/v1/graph")
        found = None
        for dom in graph2["root"]["children"]:
            for clu in dom["children"]:
                for sess in clu["children"]:
                    if sess["id"] == uid:
                        found = sess
        self.assertIsNotNone(found)
        self.assertEqual(found["status"], "ready")
        self.assertEqual(found["memo"], "Ready for review")

        # Context Baton compilation across multiple AIs
        baton_res = self._req(
            "/api/v1/baton/compile",
            {"nodeIds": ["workstation-a:antigravity:ag1", uid], "targetTool": "codex", "targetMachine": "workstation-b", "instruction": "Run Windows GUI smoke test"},
        )
        self.assertTrue(baton_res["ok"])
        md = baton_res["baton"]["baton_md"]
        self.assertIn("Context Baton", md)
        self.assertIn("workstation-b", md)
        self.assertIn("Run Windows GUI smoke test", md)

        # Dispatch & remote Probe poll + ack roundtrip
        disp = self._req(
            "/api/v1/dispatch",
            {"nodeId": uid, "nodeTitle": "Wave 1", "targetMachine": "workstation-b", "targetTool": "codex", "instruction": "Run test on workstation-b"},
        )
        self.assertTrue(disp["ok"])
        cmd_id = disp["ticket"]["id"]

        # Unauthorized probe call rejected
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.base_url + "/api/v1/probe/commands?machine_id=workstation-b", timeout=5)
        self.assertEqual(ctx.exception.code, 401)

        # Signed probe heartbeat, delta, poll & ack succeed
        hb = post_json(
            self.base_url,
            "/api/v1/probe/heartbeat",
            {"machine_id": "workstation-b", "hostname": "WORKSTATION-B", "os_name": "Windows 11", "active_tools": ["codex"], "session_count": 1},
            "workstation-b",
            self.token,
        )
        self.assertTrue(hb["ok"])

        delta = post_json(
            self.base_url,
            "/api/v1/probe/delta",
            {
                "machine_id": "workstation-b",
                "sessions": [
                    {
                        "machine_id": "workstation-b",
                        "tool": "codex",
                        "source_id": "hq-1",
                        "title": "Workstation-B verification run token=sk-secretvalue1234567890",
                        "summary": "Verified build on workstation-b",
                        "cwd": "C:/Users/demo/scratch/mindmesh",
                        "updated_at": time.time(),
                        "status": "doing",
                    }
                ],
                "edges": [],
            },
            "workstation-b",
            self.token,
        )
        self.assertEqual(delta["ingested"], 1)

        # Secret scrubbed even on probe ingest, and cross-machine relay edge created!
        stored_hq = self.store.get_session("workstation-b:codex:hq-1")
        self.assertIsNotNone(stored_hq)
        self.assertNotIn("sk-secretvalue", stored_hq["title"])

        cmds = get_json(self.base_url, "/api/v1/probe/commands?machine_id=workstation-b", "workstation-b", self.token)
        self.assertEqual(len(cmds["commands"]), 1)
        self.assertEqual(cmds["commands"][0]["id"], cmd_id)

        ack = post_json(
            self.base_url,
            f"/api/v1/probe/commands/{cmd_id}/ack",
            {"machine_id": "workstation-b", "status": "done", "reply": "Smoke tests green"},
            "workstation-b",
            self.token,
        )
        self.assertTrue(ack["ok"])
        self.assertEqual(self.store.get_dispatch(cmd_id)["status"], "done")

    def test_offline_html_export_and_privacy_anonymization(self) -> None:
        # Ensure privacy export omits memos/inbox/hostnames/raw paths
        self._req("/api/v1/node/update", {"id": "workstation-a:codex:cx1", "memo": "TOP_SECRET_MEMO_XYZ"})
        self._req("/api/v1/dispatch", {"nodeId": "workstation-a:codex:cx1", "nodeTitle": "Secret", "instruction": "SECRET_DISPATCH_ABC"})
        out_path = self.root / "snapshot-priv.html"
        with urllib.request.urlopen(self.base_url + "/api/v1/export/html?privacy=1", timeout=5) as resp:
            html = resp.read().decode("utf-8")
        out_path.write_text(html, encoding="utf-8")
        self.assertNotIn("C:/Users/demo", html)
        self.assertNotIn("TOP_SECRET_MEMO_XYZ", html)
        self.assertNotIn("SECRET_DISPATCH_ABC", html)
        self.assertIn("~/scratch/mindmesh", html)
        self.assertIn('"mode": "offline"', html)
        from relayatlas.hub_server import render_html
        real_html = render_html(build_graph_payload(self.store, self.cfg, mode="offline"))
        self.assertIn("RelayAtlasStarGraph", real_html)
        self.assertNotIn("/*__STARGRAPH_JS__*/", real_html)

    def test_node_add_delete_and_fts_search(self) -> None:
        graph = self._req("/api/v1/graph")
        first_cluster = graph["root"]["children"][0]["children"][0]["id"]
        added = self._req(
            "/api/v1/node/add",
            {"parent": first_cluster, "title": "Manual Milestone Idea", "summary": "Test manual add", "next": "Ship v0.1"},
        )
        self.assertTrue(added["ok"])
        created_uid = added["createdUid"]
        self.assertTrue(created_uid.startswith("workstation-a:manual:"))

        hits = self._req("/api/v1/search?q=Milestone")
        self.assertTrue(hits["ok"])
        self.assertTrue(any(h["uid"] == created_uid for h in hits["hits"]))

        deleted = self._req("/api/v1/node/delete", {"id": created_uid})
        self.assertTrue(deleted["ok"])
        self.assertIsNone(self.store.get_session(created_uid))

    def test_lan_ui_auth_cookie_gate_and_neutral_login(self) -> None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port2 = sock.getsockname()[1]
        cfg2 = AppConfig(
            app_name="RelayAtlas",
            data_dir=self.root / "data",
            host="127.0.0.1",
            port=port2,
            node_id="workstation-b",
            probe_token=self.token,
            ui_token="lan-pass-1234",
        )
        srv2 = create_server(cfg2, self.store, template_path=self.template)
        # Simulate non-loopback client check by overriding _is_loopback_client to False
        from unittest.mock import patch
        from relayatlas.hub_server import HubRequestHandler

        th2 = threading.Thread(target=srv2.serve_forever, daemon=True)
        th2.start()
        self.addCleanup(lambda: (srv2.shutdown(), srv2.server_close(), th2.join(timeout=3)))
        base2 = f"http://127.0.0.1:{port2}"

        with patch.object(HubRequestHandler, "_is_loopback_client", return_value=False):
            # 1. Unauthenticated health hides internal app/node names
            with urllib.request.urlopen(base2 + "/api/v1/health", timeout=5) as resp:
                h = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(h, {"ok": True})

            # 2. Unauthenticated GET / returns 401 neutral login HTML with zero internal branding
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(base2 + "/", timeout=5)
            self.assertEqual(ctx.exception.code, 401)
            login_html = ctx.exception.read().decode("utf-8")
            self.assertIn("Access Verification", login_html)
            self.assertNotIn("RelayAtlas", login_html)
            self.assertNotIn("workstation-b", login_html)

            # 3. Wrong passcode rejected
            bad_req = urllib.request.Request(
                base2 + "/api/v1/auth/login",
                data=json.dumps({"passcode": "wrong"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx2:
                urllib.request.urlopen(bad_req, timeout=5)
            self.assertEqual(ctx2.exception.code, 401)

            # 4. Right passcode sets HttpOnly cookie & unlocks /api/v1/graph
            ok_req = urllib.request.Request(
                base2 + "/api/v1/auth/login",
                data=json.dumps({"passcode": "lan-pass-1234"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(ok_req, timeout=5) as resp:
                set_cookie = resp.headers.get("Set-Cookie") or ""
            self.assertIn("HttpOnly", set_cookie)
            cookie_pair = set_cookie.split(";", 1)[0]

            authed_req = urllib.request.Request(base2 + "/api/v1/graph", headers={"Cookie": cookie_pair})
            with urllib.request.urlopen(authed_req, timeout=5) as resp:
                g = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(g["ok"])
            self.assertEqual(g["stats"]["totalSessions"], 4)

    def test_title_rescue_and_noise_filtering(self) -> None:
        now = time.time()
        # 1. Substantive session that started with "在吗" -> must be RESCUED, NOT hidden!
        s_real = SessionRecord(
            machine_id="workstation-b",
            tool="claude",
            source_id="zaima-real",
            title="在吗",
            raw_title="在吗",
            first_prompt="在吗",
            last_message="结论先行：**WebSocket Bridge** 与 Browser MCP 在底层原理上是同一条技术路线。",
            summary="结论先行：**WebSocket Bridge** 与 Browser MCP 在底层原理上是同一条技术路线。",
            step_count=7,
            created_at=now - 500,
            updated_at=now - 500,
        )
        # 2. Hollow "在吗" chit-chat -> must be HIDDEN by default!
        s_hollow = SessionRecord(
            machine_id="workstation-a",
            tool="codex",
            source_id="zaima-empty",
            title="在吗",
            raw_title="在吗",
            first_prompt="在吗",
            last_message="在的，请问有什么可以帮您？",
            summary="在吗",
            step_count=1,
            tokens_used=2000,
            created_at=now - 400,
            updated_at=now - 400,
        )
        # 3. Codex internal Guardian review -> must be HIDDEN by default!
        s_guard = SessionRecord(
            machine_id="workstation-b",
            tool="codex",
            source_id="guard-1",
            title="Guardian review",
            raw_title="Guardian review",
            last_message="Approval review",
            created_at=now - 300,
            updated_at=now - 300,
        )
        self.store.upsert_sessions([s_real, s_hollow, s_guard])
        run_clustering(self.store, self.cfg)

        g_clean = self._req("/api/v1/graph")
        cluster_titles = [c["title"] for d in g_clean["root"]["children"] for c in d["children"]]
        self.assertNotIn("在吗", cluster_titles)
        visible_sessions = [
            s
            for d in g_clean["root"]["children"]
            for c in d["children"]
            for s in c["children"]
        ]
        by_id = {s["id"]: s for s in visible_sessions}
        self.assertIn("workstation-b:claude:zaima-real", by_id)
        self.assertIn("WebSocket Bridge", by_id["workstation-b:claude:zaima-real"]["title"])
        self.assertEqual(by_id["workstation-b:claude:zaima-real"]["rescuedFrom"], "在吗")
        self.assertNotIn("workstation-a:codex:zaima-empty", by_id)
        self.assertNotIn("workstation-b:codex:guard-1", by_id)
        self.assertGreaterEqual(g_clean["stats"]["hiddenNoiseCount"], 2)

        g_all = self._req("/api/v1/graph?include_noise=1")
        all_ids = {s["id"] for d in g_all["root"]["children"] for c in d["children"] for s in c["children"]}
        self.assertIn("workstation-a:codex:zaima-empty", all_ids)
        self.assertIn("workstation-b:codex:guard-1", all_ids)

    def test_remote_llm_cache_sync_and_graph_projection(self) -> None:
        pending = get_json(self.base_url, "/api/v1/probe/llm-pending?max_sessions=50&all=1", "workstation-a", self.token)
        self.assertTrue(pending["ok"])
        self.assertGreaterEqual(len(pending["sessions"]), 1)
        self.assertGreaterEqual(len(pending["clusters"]), 1)

        s_key = pending["sessions"][0]["cache_key"]
        c_key = pending["clusters"][0]["cache_key"]
        pushed = post_json(
            self.base_url,
            "/api/v1/probe/llm-cache",
            {
                "entries": [
                    {"key": s_key, "model": "deepseek-chat", "payload": {"title": "AI 提炼会话标题", "summary": "AI 摘要", "next_step": "下一步"}},
                    {"key": c_key, "model": "deepseek-chat", "payload": {"title": "AI 提炼项目簇", "summary": "簇综述", "next_step": "推进"}},
                ]
            },
            "workstation-a",
            self.token,
        )
        self.assertEqual(pushed["saved"], 2)

        graph = self._req("/api/v1/graph")
        self.assertGreaterEqual(graph["stats"]["aiSummarizedCount"], 1)
        cluster_titles = {c["title"] for d in graph["root"]["children"] for c in d["children"]}
        self.assertIn("AI 提炼项目簇", cluster_titles)
        sess_titles = {s["title"] for d in graph["root"]["children"] for c in d["children"] for s in c["children"]}
        self.assertIn("AI 提炼会话标题", sess_titles)

        # Already cached items are NOT returned as pending again (zero repeat token spend)
        pending2 = get_json(self.base_url, "/api/v1/probe/llm-pending?max_sessions=50&all=1", "workstation-a", self.token)
        self.assertNotIn(s_key, {x["cache_key"] for x in pending2["sessions"]})
        self.assertNotIn(c_key, {x["cache_key"] for x in pending2["clusters"]})

    def test_workbuddy_and_doubao_adapters(self) -> None:
        import sqlite3

        # WorkBuddy fixture
        wb_dir = self.root / ".workbuddy"
        wb_dir.mkdir(parents=True, exist_ok=True)
        wb_db = wb_dir / "workbuddy.db"
        conn = sqlite3.connect(wb_db)
        conn.executescript("""
            CREATE TABLE sessions(id TEXT, cwd TEXT, title TEXT, custom_title TEXT, status TEXT,
                created_at INTEGER, updated_at INTEGER, deleted_at INTEGER, model TEXT, mode TEXT,
                source_mode TEXT, last_activity_at INTEGER, session_settings TEXT, group_title TEXT, space_id TEXT);
            CREATE TABLE session_usage(session_id TEXT, used INTEGER);
            CREATE TABLE spaces(id TEXT, name TEXT);
            INSERT INTO spaces VALUES('sp1', '工作空间');
            INSERT INTO session_usage VALUES('wb1', 12345);
            INSERT INTO sessions VALUES('wb1', 'D:/WorkBuddy/2026-12-13-09-34-16', '分析 Rust 异步运行时调度机制', NULL, 'working',
                1797125656269, 1797151838696, NULL, 'gpt-5.4-codex', 'craft', 'craft', 1797151838660, NULL, NULL, 'sp1');
            INSERT INTO sessions VALUES('wb-del', '', 'Deleted', NULL, 'active', 1, 1, 999, '', '', '', 1, NULL, NULL, NULL);
            INSERT INTO sessions VALUES('wb-prewarm', '', NULL, NULL, 'active', 1, 1, NULL, '', '', '', 1, '{"wbHomeTaskPrewarm":"1"}', NULL, NULL);
        """)
        conn.close()
        wb_sessions, _ = WorkBuddyAdapter(wb_dir).scan("workstation-c")
        self.assertEqual(len(wb_sessions), 1)
        self.assertEqual(wb_sessions[0].title, "分析 Rust 异步运行时调度机制")
        self.assertEqual(wb_sessions[0].tokens_used, 12345)

        # Doubao fixture
        local_app = self.root / "LocalApp"
        hist_dir = local_app / "Doubao" / "User Data" / "Default"
        hist_dir.mkdir(parents=True, exist_ok=True)
        hist_db = hist_dir / "History"
        hconn = sqlite3.connect(hist_db)
        wk_us = int((time.time() + 11644473600.0) * 1_000_000)
        hconn.executescript(f"""
            CREATE TABLE urls(url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER);
            INSERT INTO urls VALUES('doubao://doubao-launcher/chat/38458596936726274', '分布式缓存一致性对比 - 豆包', 3, {wk_us});
            INSERT INTO urls VALUES('doubao://doubao-launcher/chat/local_12345', '豆包', 1, {wk_us});
        """)
        hconn.close()
        chat_ws = self.root / "home" / ".doubao" / "chats" / "2026-06-27" / "new-chat"
        chat_ws.mkdir(parents=True, exist_ok=True)
        (chat_ws / "architecture_notes.pdf").write_bytes(b"%PDF-1.4")
        db_sessions, _ = DoubaoAdapter(local_app, self.root / "home").scan("workstation-c")
        self.assertEqual(len(db_sessions), 2)
        titles = {s.title for s in db_sessions}
        self.assertIn("分布式缓存一致性对比", titles)
        self.assertTrue(any("architecture_notes.pdf" in t for t in titles))

    def test_claude_adapter_bounded_large_jsonl(self) -> None:
        proj_dir = self.root / "claude" / "projects" / "demo-proj"
        proj_dir.mkdir(parents=True, exist_ok=True)
        big_file = proj_dir / "sess-big.jsonl"
        first = json.dumps({"sessionId": "sess-big", "cwd": "C:/repo/demo", "timestamp": 1790000000, "message": {"role": "user", "content": "First goal line"}})
        pad = json.dumps({"sessionId": "sess-big", "timestamp": 1790000050, "message": {"role": "assistant", "content": "x" * 2048}})
        last = json.dumps({"sessionId": "sess-big", "cwd": "C:/repo/demo", "timestamp": 1790000100, "message": {"role": "assistant", "content": "Final conclusion reached"}})
        big_file.write_text("\n".join([first] + [pad] * 120 + [last]) + "\n", encoding="utf-8")
        sessions, _ = ClaudeAdapter(self.root / "claude").scan("workstation-a")
        self.assertEqual(len(sessions), 1)
        self.assertIn("First goal line", sessions[0].first_prompt)
        self.assertIn("Final conclusion reached", sessions[0].last_message)

    def test_effort_estimation_and_graph_metrics(self) -> None:
        from relayatlas.clustering import estimate_session_effort_minutes
        now = time.time()
        # Idle 3-day-open tab with only 3 steps should be capped instead of faking 72 hours
        idle = {"created_at": now - 72 * 3600, "updated_at": now, "step_count": 3, "tokens_used": 0}
        self.assertLessEqual(estimate_session_effort_minutes(idle), 15.0)
        # Deep 3-hour multi-step engineering session gets real high effort
        deep = {"created_at": now - 180 * 60, "updated_at": now, "step_count": 350, "tokens_used": 0}
        self.assertGreaterEqual(estimate_session_effort_minutes(deep), 120.0)
        # Graph payload exposes effortMin and activeDays cleanly
        payload = build_graph_payload(self.store, self.cfg)
        clusters = [c for d in payload["root"]["children"] for c in d["children"]]
        self.assertTrue(clusters)
        for c in clusters:
            self.assertGreater(c["effortMin"], 0)
            self.assertGreaterEqual(c["activeDays"], 1)
            for s in c["children"]:
                self.assertGreater(s["effortMin"], 0)

    def test_dirty_xml_tags_and_oversized_bucket_split(self) -> None:
        from relayatlas.text import is_trivial_text, extract_substantive_snippet
        self.assertTrue(is_trivial_text("<system-reminder>"))
        self.assertTrue(is_trivial_text("whoareyou"))
        self.assertTrue(is_trivial_text("Plan updated: step 2 of 2 is in progress."))
        self.assertTrue(is_trivial_text("You are a disciplined Android engineering worker."))
        rescued = extract_substantive_snippet("<system-reminder>hidden block</system-reminder>\n修复向量索引插件并发崩溃问题")
        self.assertEqual(rescued, "修复向量索引插件并发崩溃问题")

        # Verify oversized catch-all bucket (>=42) splits cleanly into >=2 thematic sub-clusters
        now = time.time()
        bulk = []
        for i in range(25):
            bulk.append(SessionRecord(
                machine_id="boxA", tool="codex", source_id=f"gl-{i}",
                title=f"优化着色器管线与刚体碰撞检测性能 {i}",
                summary="着色器 管线 刚体 碰撞检测",
                created_at=now - 1000 - i, updated_at=now - i,
            ))
        for i in range(25):
            bulk.append(SessionRecord(
                machine_id="boxA", tool="codex", source_id=f"pay-{i}",
                title=f"重构数据库索引优化器与查询执行计划 {i}",
                summary="数据库 索引 优化器 执行计划",
                created_at=now - 2000 - i, updated_at=now - 100 - i,
            ))
        self.store.upsert_sessions(bulk)
        clusters, _, _ = run_clustering(self.store, self.cfg)
        box_clusters = [c for c in clusters if "boxA" in (c.meta.get("machines") or [])]
        self.assertGreaterEqual(len(box_clusters), 2)

    def test_settings_api_and_demo_seed(self) -> None:
        # 1. Settings API validates URL, persists settings.json, and NEVER returns plaintext API key
        saved = self._req(
            "/api/v1/settings",
            {"llmBaseUrl": "https://api.deepseek.com/v1", "llmModel": "deepseek-chat", "llmApiKey": "sk-demo-secret-987654"},
        )
        self.assertTrue(saved["ok"])
        self.assertTrue(saved["hasApiKey"])
        loaded = self._req("/api/v1/settings")
        self.assertEqual(loaded["llmBaseUrl"], "https://api.deepseek.com/v1")
        self.assertEqual(loaded["llmModel"], "deepseek-chat")
        self.assertTrue(loaded["hasApiKey"])
        self.assertNotIn("sk-demo-secret-987654", json.dumps(loaded))

        # Invalid URL rejected
        req = urllib.request.Request(
            self.base_url + "/api/v1/settings",
            data=json.dumps({"llmBaseUrl": "javascript:alert(1)"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

        # 2. Demo seed creates rich fictional 3-machine, 6-AI universe in isolated store
        from relayatlas.demo import seed_demo_store
        demo_cfg = AppConfig(data_dir=self.root / "demo-data", node_id="workstation-a", demo_mode=True)
        demo_store = AtlasStore(demo_cfg)
        self.addCleanup(demo_store.close)
        summary = seed_demo_store(demo_store, demo_cfg)
        self.assertEqual(summary["machines"], 3)
        self.assertGreaterEqual(summary["sessions"], 30)
        self.assertGreaterEqual(summary["clusters"], 8)
        self.assertGreaterEqual(summary["relay_edges"], 5)

    def test_gzip_etag_304_and_fast_shell(self) -> None:
        import gzip
        # 1. GET / serves lightweight deferred app shell
        req_home = urllib.request.Request(self.base_url + "/", headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req_home, timeout=5) as resp:
            raw_home = resp.read()
            shell = (gzip.decompress(raw_home) if resp.headers.get("Content-Encoding") == "gzip" else raw_home).decode("utf-8")
        self.assertIn('"deferred": true', shell)

        # 2. GET /api/v1/graph returns gzip + ETag + X-Uncompressed-Length, and second call returns 304 Not Modified
        req_g = urllib.request.Request(self.base_url + "/api/v1/graph", headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req_g, timeout=5) as resp:
            etag = resp.headers.get("ETag") or ""
            self.assertTrue(etag)
            self.assertEqual(resp.headers.get("Content-Encoding"), "gzip")
            self.assertGreater(int(resp.headers.get("X-Uncompressed-Length") or "0"), 100)
            data = json.loads(gzip.decompress(resp.read()).decode("utf-8"))
        self.assertTrue(data["ok"])

        req_304 = urllib.request.Request(
            self.base_url + "/api/v1/graph",
            headers={"Accept-Encoding": "gzip", "If-None-Match": etag},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_304, timeout=5)
        self.assertEqual(ctx.exception.code, 304)

        # 3. Stale-while-revalidate (?swr=1) serves warm snapshot without deadlocking after background mtime bump
        self.store.upsert_sessions([SessionRecord("workstation-a", "codex", "swr-new", "SWR Trigger")])
        req_swr = urllib.request.Request(self.base_url + "/api/v1/graph?swr=1", headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req_swr, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            swr_data = json.loads(gzip.decompress(resp.read()).decode("utf-8"))
        self.assertTrue(swr_data["ok"])

    def test_on_demand_transcript_local_and_remote_probe(self) -> None:
        from relayatlas.transcript import read_local_transcript
        from relayatlas.probe_agent import get_json, post_json

        # 1. Local WorkBuddy reader strips <system-reminder data-role=...> & scrubs secrets, rejects traversal
        wb_proj = self.root / ".workbuddy" / "projects" / "demo"
        wb_proj.mkdir(parents=True, exist_ok=True)
        wb_file = wb_proj / "wb-tr-1.jsonl"
        wb_file.write_text(
            "\n".join([
                json.dumps({
                    "type": "message", "role": "user", "timestamp": 1796102432000,
                    "content": [{"type": "input_text", "text": '<system-reminder data-role="user-context"><user_info>win32</user_info></system-reminder>\n如何实现无锁环形队列 token=sk-secret999999999999'}],
                }),
                json.dumps({
                    "type": "message", "role": "assistant", "timestamp": 1796102442000,
                    "content": [{"type": "output_text", "text": "可以使用单生产者单消费者原子读写指针配合缓存行填充。"}, {"type": "tool_use", "name": "Read"}],
                }),
            ]) + "\n",
            encoding="utf-8",
        )
        local_res = read_local_transcript("workbuddy", "wb-tr-1", home=self.root)
        self.assertTrue(local_res["ok"])
        self.assertEqual(len(local_res["turns"]), 2)
        self.assertNotIn("system-reminder", local_res["turns"][0]["text"])
        self.assertNotIn("sk-secret999999999999", local_res["turns"][0]["text"])
        self.assertIn("环形队列", local_res["turns"][0]["text"])
        self.assertEqual(local_res["turns"][1]["tools"], ["Read"])
        self.assertFalse(read_local_transcript("workbuddy", "../../etc/passwd", home=self.root)["ok"])

        # 2. Remote probe transcript-jobs / transcript-result roundtrip via Hub
        self.store.upsert_sessions([SessionRecord("workstation-d", "workbuddy", "wb-remote-1", "Remote WB")])
        holder: dict[str, object] = {}

        def browser_call() -> None:
            holder["res"] = self._req("/api/v1/transcript/fetch", {"uid": "workstation-d:workbuddy:wb-remote-1"})

        th = threading.Thread(target=browser_call, daemon=True)
        th.start()
        jobs = []
        for _ in range(20):
            time.sleep(0.05)
            r = get_json(self.base_url, "/api/v1/probe/transcript-jobs?machine_id=workstation-d", "workstation-d", self.token)
            jobs = r.get("jobs") or []
            if jobs:
                break
        self.assertEqual(len(jobs), 1)
        post_json(
            self.base_url,
            "/api/v1/probe/transcript-result",
            {
                "request_id": jobs[0]["request_id"],
                "machine_id": "workstation-d",
                "ok": True,
                "turns": [{"role": "user", "text": "远程实测提问", "tools": [], "ts": 1796102432.0}],
                "totalTurns": 1,
                "truncated": False,
            },
            "workstation-d",
            self.token,
        )
        th.join(timeout=5)
        self.assertTrue(holder["res"]["ok"])  # type: ignore[index]
        self.assertEqual(holder["res"]["turns"][0]["text"], "远程实测提问")  # type: ignore[index]

    def test_combined_probe_poll_and_stable_heartbeat_mtime(self) -> None:
        # 1. Steady-state heartbeat keeps mtime stable (no useless ETag/cache invalidation)
        hb_body = {
            "machine_id": "workstation-d", "hostname": "WORKSTATION-D", "os_name": "Windows 11",
            "active_tools": ["workbuddy"], "session_count": 10,
        }
        post_json(self.base_url, "/api/v1/probe/heartbeat", hb_body, "workstation-d", self.token)
        mt1 = self.store.get_state_mtime()
        post_json(self.base_url, "/api/v1/probe/heartbeat", hb_body, "workstation-d", self.token)
        mt2 = self.store.get_state_mtime()
        self.assertEqual(mt1, mt2)
        # Changing session_count DOES bump mtime
        post_json(self.base_url, "/api/v1/probe/heartbeat", {**hb_body, "session_count": 11}, "workstation-d", self.token)
        self.assertGreater(self.store.get_state_mtime(), mt2)

        # 2. Combined /api/v1/probe/poll returns empty fast when idle, and returns dispatches when queued
        idle_poll = get_json(self.base_url, "/api/v1/probe/poll?machine_id=workstation-d", "workstation-d", self.token)
        self.assertTrue(idle_poll["ok"])
        self.assertEqual(idle_poll["commands"], [])
        self.assertEqual(idle_poll["jobs"], [])

        disp = self._req(
            "/api/v1/dispatch",
            {"nodeId": "workstation-a:codex:cx1", "nodeTitle": "Poll Test", "targetMachine": "workstation-d", "targetTool": "codex", "instruction": "Check poll"},
        )
        busy_poll = get_json(self.base_url, "/api/v1/probe/poll?machine_id=workstation-d", "workstation-d", self.token)
        self.assertEqual(len(busy_poll["commands"]), 1)
        self.assertEqual(busy_poll["commands"][0]["id"], disp["ticket"]["id"])

    def test_csrf_null_origin_and_cross_site_rejected(self) -> None:
        # Sandboxed iframe Origin: null must NEVER bypass CSRF check
        req_null = urllib.request.Request(
            self.base_url + "/api/v1/node/update",
            data=json.dumps({"id": "workstation-a:codex:cx1", "status": "done"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": "null"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx1:
            urllib.request.urlopen(req_null, timeout=5)
        self.assertEqual(ctx1.exception.code, 403)

        # Cross-site Sec-Fetch-Site must be rejected
        req_xs = urllib.request.Request(
            self.base_url + "/api/v1/graph",
            headers={"Sec-Fetch-Site": "cross-site"},
            method="GET",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req_xs, timeout=5)
        self.assertEqual(ctx2.exception.code, 403)

    def test_demo_mode_isolated_transcript_and_scan(self) -> None:
        from relayatlas.demo import seed_demo_store
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            demo_port = sock.getsockname()[1]
        demo_cfg = AppConfig(
            app_name="MindMesh",
            data_dir=self.root / "demo-srv",
            host="127.0.0.1",
            port=demo_port,
            node_id="workstation-a",
            demo_mode=True,
        )
        demo_store = AtlasStore(demo_cfg)
        self.addCleanup(demo_store.close)
        seed_demo_store(demo_store, demo_cfg)
        srv = create_server(demo_cfg, demo_store, template_path=self.template)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), th.join(timeout=3)))
        demo_base = f"http://127.0.0.1:{demo_port}"

        # Demo transcript fetch works instantly for remote fictional machines (laptop-b) with zero host I/O
        req_tr = urllib.request.Request(
            demo_base + "/api/v1/transcript/fetch",
            data=json.dumps({"uid": "laptop-b:claude:mm-3"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_tr, timeout=5) as resp:
            tr = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(tr["ok"])
        self.assertTrue(tr["demo"])
        self.assertGreaterEqual(len(tr["turns"]), 4)

        # Demo /api/v1/scan stays 100% isolated inside fictional demo store
        req_scan = urllib.request.Request(
            demo_base + "/api/v1/scan",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_scan, timeout=5) as resp:
            sc = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(sc["ok"])
        self.assertTrue(sc["demo"])
        self.assertEqual(sc["scan"]["machines"], 3)

        # Demo /api/v1/settings NEVER exposes host env API keys (even if set in environment)
        from unittest.mock import patch
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-host-secret-never-expose-123456"}):
            with urllib.request.urlopen(demo_base + "/api/v1/settings", timeout=5) as resp:
                st = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(st["demo"])
        self.assertFalse(st["hasApiKey"])
        self.assertEqual(st["maskedKey"], "")

    def test_demo_cli_never_loads_normal_settings_and_installed_data_dir(self) -> None:
        from unittest.mock import patch
        from relayatlas import cli, config

        # 1. CLI demo initialization must NEVER call load_saved_settings on normal data dir
        demo_dir = self.root / "isolated-cli-demo"
        with patch.object(config, "load_saved_settings", side_effect=AssertionError("demo must not load host settings")):
            rc = cli.main(["--demo", "--seed-only", "--data-dir", str(demo_dir)])
        self.assertEqual(rc, 0)

        # 2. Installed package without pyproject.toml uses a user-writable app dir, not site-packages/data
        fake_pkg = self.root / "site-packages" / "relayatlas" / "config.py"
        fake_pkg.parent.mkdir(parents=True, exist_ok=True)
        fake_pkg.write_text("", encoding="utf-8")
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "LocalAppData"), "XDG_DATA_HOME": str(self.root / "XdgData")}, clear=True):
            with patch.object(config, "__file__", str(fake_pkg)):
                resolved = config.default_data_dir()
        self.assertNotIn("site-packages", str(resolved))

    def test_cli_cp1252_demo_and_baton(self) -> None:
        env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
        demo_dir = self.root / "cp1252-demo"
        res_demo = subprocess.run(
            [sys.executable, "-m", "relayatlas", "--demo", "--seed-only", "--data-dir", str(demo_dir)],
            env=env,
            capture_output=True,
            text=True,
            encoding="cp1252",
            errors="replace",
            timeout=20,
        )
        self.assertEqual(res_demo.returncode, 0, res_demo.stderr)
        self.assertIn("Seeded", res_demo.stdout)

        env_baton = {**env, "MINDMESH_DATA_DIR": str(demo_dir)}
        res_baton = subprocess.run(
            [sys.executable, "-m", "relayatlas", "baton", "workstation-a:antigravity:mm-1"],
            env=env_baton,
            capture_output=True,
            text=True,
            encoding="cp1252",
            errors="replace",
            timeout=20,
        )
        self.assertEqual(res_baton.returncode, 0, res_baton.stderr)
        self.assertIn("Context Baton", res_baton.stdout)


if __name__ == "__main__":
    unittest.main()
