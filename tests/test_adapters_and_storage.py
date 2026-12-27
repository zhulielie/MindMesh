import json
import os
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from relayatlas.adapters import (AntigravityAdapter, ClaudeAdapter, CodexAdapter,
                                GrokExportAdapter, OpenCodeAdapter, scan_all_local)
from relayatlas.adapters.base import (clean_display_title, normalize_path,
                                      open_sqlite_readonly, parse_timestamp)
import relayatlas.config as config_mod
from relayatlas.config import AppConfig, default_data_dir
from relayatlas.models import DispatchTicket, GraphEdge, MachineNode, SessionRecord, TopicCluster
from relayatlas.scrubber import SecretScrubber
from relayatlas.storage import AtlasStore


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def database(self, name, schema):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript(schema)
        return db

    def write(self, name, data):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path


class Helpers(Fixture):
    def test_config(self):
        in_source_tree = (Path(config_mod.__file__).resolve().parents[1] / "pyproject.toml").is_file()
        with patch.dict(os.environ, {}, clear=True):
            config = AppConfig()
            self.assertEqual((config.host, config.port), ("127.0.0.1", 18790))
            if in_source_tree:
                self.assertEqual(config.data_dir, Path(__file__).resolve().parents[1] / "data")
            else:
                self.assertEqual(config.data_dir, default_data_dir())
                self.assertIn("mindmesh", config.data_dir.name.lower())
        values = dict(APP_NAME="Test", DATA_DIR=str(self.root), HOST="localhost", PORT="9000",
                      NODE_ID="node", LLM_API_KEY="test-only", LLM_BASE_URL="local", LLM_MODEL="model")
        with patch.dict(os.environ, {"RELAYATLAS_" + key: val for key, val in values.items()}):
            config = AppConfig()
            for key, val in values.items():
                self.assertEqual(str(getattr(config, key.lower())), val)
            self.assertNotIn(values["LLM_API_KEY"], repr(config))

    def test_normalization(self):
        self.assertEqual(normalize_path(r"\\?\C:\code\\atlas"), "C:/code/atlas")
        self.assertEqual(normalize_path(r"\\?\UNC\server\share"), "//server/share")
        self.assertEqual(normalize_path("D:/"), "D:/")
        self.assertEqual(normalize_path(""), "")
        self.assertEqual(clean_display_title("\n```md\n## **Readable**\n```"), "Readable")
        self.assertEqual(clean_display_title("abcdef", 4), "abc…")
        self.assertEqual(parse_timestamp(1700000000000), parse_timestamp("1700000000"))
        self.assertEqual(parse_timestamp("1970-01-01 01:00:00+01:00"), 0)
        self.assertEqual(parse_timestamp("1970-01-01 00:01:00"), 60)
        self.assertEqual(parse_timestamp(None), 0)

    def test_read_only_busy_snapshot_and_cleanup(self):
        path = self.root / "busy #1.db"
        db = self.database(path.name, "PRAGMA journal_mode=WAL; CREATE TABLE sample(val); INSERT INTO sample VALUES(7);")
        self.assertTrue(Path(str(path) + "-wal").exists())
        original = sqlite3.connect
        calls = []

        def connect(database, **kwargs):
            calls.append(database)
            if len(calls) == 1:
                raise sqlite3.OperationalError("database is locked")
            return original(database, **kwargs)

        with patch("sqlite3.connect", side_effect=connect), open_sqlite_readonly(path) as snapshot:
            copy = Path(snapshot.execute("PRAGMA database_list").fetchone()[2])
            self.assertNotEqual(copy, path)
            self.assertTrue(Path(str(copy) + "-shm").exists())
            self.assertEqual(snapshot.execute("SELECT val FROM sample").fetchone()[0], 7)
            with self.assertRaises(sqlite3.OperationalError):
                snapshot.execute("DELETE FROM sample")
        self.assertFalse(copy.parent.exists())
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(uri.endswith("?mode=ro") for uri in calls))
        self.assertEqual(db.execute("SELECT val FROM sample").fetchone()[0], 7)
        with self.assertRaisesRegex(sqlite3.OperationalError, "no such table"):
            with open_sqlite_readonly(path) as reader:
                reader.execute("SELECT * FROM missing")
        db.close()
        with open_sqlite_readonly(path) as reader:
            self.assertEqual(reader.execute("SELECT val FROM sample").fetchone()[0], 7)
        self.assertFalse(Path(str(path) + "-wal").exists())

    def test_secrets(self):
        scrub = SecretScrubber()
        for prefix in ("sk-", "sk-ant-", "ghp_", "gho_", "github_pat_", "AIza", "xoxb-",
                       "Bearer ", "AKIA", "ASIA", "password=", "token=", "secret=", "api_key=",
                       "AWS_SECRET_ACCESS_KEY=", "OPENAI_API_KEY="):
            with self.subTest(prefix=prefix):
                secret = "Z" * 16
                result = scrub.scrub_text("before " + prefix + secret + " after")
                self.assertNotIn(secret, result)
                self.assertIn("[REDACTED:", result)
                self.assertTrue(result.endswith(" after"))
        pem = "-----BEGIN RSA PRIVATE KEY-----\nprivate material\n-----END RSA PRIVATE KEY-----"
        self.assertEqual(scrub.scrub_text(pem), "[REDACTED:PRIVATE_KEY]")
        self.assertNotIn("two words", scrub.scrub_text('password="two words"'))
        url = "https://sample:private@example.invalid/repo"
        self.assertNotIn("private", scrub.scrub_text(url))
        raw = SessionRecord("node", "manual", "id", "token=private", raw_title="secret=private",
            summary=pem, first_prompt="password=private", last_message="Bearer private",
            git_origin_url=url, artifacts=[url], raw_meta={"nested": [{"api_key": "private"}]})
        clean = scrub.scrub_session(raw)
        self.assertNotIn("private", str(clean.to_dict()))
        self.assertEqual(clean.git_origin_url, "https://example.invalid/repo")
        self.assertEqual(raw.git_origin_url, url)
        self.assertEqual(scrub.scrub_session(clean), clean)
        long_url = "https://sample:" + "private" * 20 + "@example.invalid"
        truncated = SessionRecord("node", "manual", "long", long_url)
        self.assertNotIn("private", scrub.scrub_session(truncated).title)
        for home in ("/home/example", "/Users/example", "C:/Users/example"):
            self.assertEqual(scrub.anonymize_path(home + "/repo"), "~/repo")
        self.assertEqual(scrub.anonymize_path(r"C:\Users\example\repo"), r"~\repo")


class Adapters(Fixture):
    def test_antigravity_wal(self):
        db = self.database("conversation_summaries.db", """
            PRAGMA journal_mode=WAL;
            CREATE TABLE conversation_summaries(conversation_id,title,preview,step_count,
                last_modified_time,workspace_uris,status,parent_conversation_id,not_fully_idle,killed);
            CREATE TABLE conversation_parents(conversation_id,parent_id);
            INSERT INTO conversation_parents VALUES('child','parent'),('other','parent');
        """)
        stamp = "2026-12-13 08:14:14.6026934+00:00"
        with db:
            db.executemany("INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?,?,?,?)", [
                ("parent", "Root", "preview", 1, stamp, '["file:///C%3A/Some%20Path"]', "", "", 1, 0),
                ("child", "Child", "", 8, 1, "file:///home/test,file:///tmp", "", "parent", 0, 1),
                ("other", "Third", "ok", 2, 1, "", "RUNNING", None, 0, 0),
                ("old", "Old", "ok", 0, 1, None, "", None, 0, 0)])
        tail = self.write("brain/child/.system_generated/logs/transcript.jsonl", {})
        tail.write_text('x' * 40000 + '\n{"type":"USER_INPUT","content":"goal"}\n'
                        '{"role":"agent","text":"answer"}', encoding="utf-8")
        records, edges = AntigravityAdapter(self.root).scan("node")
        rows = {item.source_id: item for item in records}
        expected = datetime(2026, 12, 13, 8, 14, 14, 602693, tzinfo=timezone.utc).timestamp()
        self.assertEqual(rows["parent"].updated_at, expected)
        self.assertEqual(rows["parent"].cwd, "C:/Some Path")
        self.assertEqual(rows["child"].cwd, "/home/test")
        self.assertEqual(rows["child"].first_prompt, "goal")
        self.assertEqual(rows["child"].last_message, "answer")
        self.assertEqual([rows[key].status for key in ("parent", "child", "other", "old")],
                         ["doing", "paused", "doing", "done"])
        self.assertEqual(len(edges), 2)
        self.assertTrue(all(edge.kind == "parent" and edge.src_uid == rows["parent"].uid for edge in edges))

    def test_codex_batch(self):
        state = self.database("state_5.sqlite", """
            CREATE TABLE threads(id TEXT PRIMARY KEY,title,preview,first_user_message,cwd,
                git_origin_url,git_branch,model,tokens_used,created_at,updated_at,archived,project_id);
            CREATE TABLE thread_spawn_edges(parent_thread_id,child_thread_id,status);
            CREATE TABLE projects(id,name);
            CREATE TABLE project_roots(project_id,position,path);
            INSERT INTO projects VALUES('project','Atlas');
            INSERT INTO project_roots VALUES('project',0,'D:/project');
            INSERT INTO thread_spawn_edges VALUES('0','1','done');
        """)
        history = self.database("thread_history_1.sqlite", """
            CREATE TABLE thread_turns(thread_id TEXT,turn_id TEXT,rollout_ordinal INTEGER,
                final_agent_item_id TEXT,PRIMARY KEY(thread_id,turn_id));
            CREATE INDEX turns_order ON thread_turns(thread_id,rollout_ordinal);
            CREATE TABLE thread_items(thread_id TEXT, turn_id TEXT,item_id TEXT,rollout_ordinal,
                item_type,item_json,PRIMARY KEY(thread_id,turn_id,item_id));
            CREATE INDEX items_order ON thread_items(thread_id,rollout_ordinal);
        """)
        prompt = "## " + "long prompt " * 100
        with state, history:
            for index in range(650):
                source = str(index)
                state.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (source, "", "preview", prompt, r"\\?\C:\repo" if index else "", "", "main",
                     "model", 42, 1, time.time(), index == 1, "project"))
                for turn in range(4):
                    history.execute("INSERT INTO thread_turns VALUES(?,?,?,?)", (source, str(turn), turn, "final"))
                    history.execute("INSERT INTO thread_items VALUES(?,?,?,?,?,?)", (source, str(turn),
                        "final", turn, "agentMessage", json.dumps({"text": f"answer {index}-{turn}"})))
            history.execute("UPDATE thread_turns SET final_agent_item_id=NULL WHERE thread_id='2'")
        started = time.perf_counter()
        records, edges = CodexAdapter(self.root).scan("node")
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.5)
        self.assertEqual(len(records), 650)
        rows = {record.source_id: record for record in records}
        self.assertEqual(rows["649"].last_message, "answer 649-3")
        self.assertEqual(rows["2"].last_message, "answer 2-3")
        self.assertEqual(rows["1"].cwd, "C:/repo")
        self.assertEqual(rows["0"].cwd, "D:/project")
        self.assertEqual(rows["0"].raw_meta["project"], "Atlas")
        self.assertEqual(rows["1"].status, "paused")
        self.assertEqual(rows["0"].status, "doing")
        self.assertLessEqual(len(rows["0"].title), 72)
        self.assertEqual(rows["0"].raw_title, prompt)
        self.assertEqual(edges, [GraphEdge("node:codex:0", "node:codex:1", "spawn")])

    def test_grok(self):
        self.write("grok-bot-export-test.json", {"format": "grok-bot-export", "version": 1,
            "bots": [{"name": "helper", "title": "Helper", "instructions": "guide",
                      "memories": [{"memory": f"note {index}"} for index in range(95)],
                      "user_facts": ["fact"], "routines": [{"name": "Daily", "prompt": "digest"}],
                      "apps": [], "skills": []}]})
        self.write("conversations.json", [{"id": "chat", "title": "Chat", "create_time": 1,
            "update_time": 3, "current_node": "answer", "mapping": {
                "ask": {"message": {"author": {"role": "user"}, "content": {"parts": ["question"]}}},
                "answer": {"parent": "ask", "message": {"author": {"role": "assistant"},
                                                       "content": {"parts": ["response"]}}},
                "unused": {"message": {"role": "assistant", "content": "wrong branch"}}}}])
        self.write("grok-bot-export-invalid.json", [{"id": "bad", "mapping": {}}])
        records, _ = GrokExportAdapter([self.root]).scan("node")
        self.assertEqual(len(records), 5)
        bank = next(item for item in records if "memories" in item.tags)
        self.assertIn("note 94", bank.summary)
        chat = next(item for item in records if item.source_id == "chat")
        self.assertEqual((chat.first_prompt, chat.last_message), ("question", "response"))

    def test_claude(self):
        self.write("history.jsonl", {"sessionId": "one", "project": "/repo", "timestamp": 1700000000000,
                                     "display": "first"})
        path = self.write("projects/repo/one.jsonl", {})
        events = [{"sessionId": "one", "type": role, "cwd": "/repo", "timestamp": stamp,
                   "message": {"content": [{"type": "text", "text": text}]}}
                  for role, text, stamp in [("user", "second", 1700000001), ("assistant", "latest", 1700000003),
                                            ("assistant", "earlier", 1700000002)]]
        path.write_text("invalid\n" + "\n".join(map(json.dumps, events)), encoding="utf-8")
        records, _ = ClaudeAdapter(self.root).scan("node")
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0].first_prompt, records[0].last_message), ("first", "latest"))
        self.assertEqual((records[0].created_at, records[0].updated_at), (1700000000, 1700000003))

    def test_opencode(self):
        self.database("opencode.db", """
            CREATE TABLE project(id,name,worktree);
            CREATE TABLE session_v2(id,project_id,parent_id,directory,title,agent,model,
                tokens_input,tokens_output,time_created,time_updated,time_archived);
            INSERT INTO project VALUES('p','Test','/repo');
            INSERT INTO session_v2 VALUES('s','p','root',NULL,'Title','agent','model',10,20,
                1700000000000,1700000001000,1700000002000);
        """)
        records, edges = OpenCodeAdapter(self.root).scan("node")
        self.assertEqual(records[0].cwd, "/repo")
        self.assertEqual(records[0].tokens_used, 30)
        self.assertEqual(records[0].updated_at, 1700000001)
        self.assertEqual(records[0].status, "paused")
        self.assertEqual(edges[0].src_uid, "node:opencode:root")

    def test_isolation(self):
        self.database(".codex/state_5.sqlite", "CREATE TABLE unrelated(val);")
        self.write(".claude/history.jsonl", {"sessionId": "one", "display": "secret=hidden"})
        with patch.object(Path, "home", return_value=self.root), self.assertLogs(level="WARNING"):
            records, edges, tools = scan_all_local("node")
        self.assertEqual(tools, ["claude"])
        self.assertEqual(edges, [])
        self.assertNotIn("hidden", str(records[0].to_dict()))


class Storage(Fixture):
    def setUp(self):
        super().setUp()
        self.store = AtlasStore(self.root)
        self.addCleanup(self.store.close)
        self.session = SessionRecord("node", "manual", "one", "Original", tags=["ledger"],
                                     first_prompt="password=hidden", summary="atlas", artifacts=["report"])

    def test_fts_and_deletion(self):
        before = self.store.get_state_mtime()
        self.store.upsert_sessions([self.session])
        self.assertGreater(self.store.get_state_mtime(), before)
        self.assertEqual(self.store.search_fts("original ledger")[0]["artifacts"], ["report"])
        self.assertFalse(self.store.search_fts("hidden"))
        changed = replace(self.session, title="Updated", tags=["new"])
        self.store.upsert_sessions([changed, changed])
        self.assertFalse(self.store.search_fts("original"))
        self.assertFalse(self.store.search_fts("ledger"))
        self.assertEqual(len(self.store.search_fts("updated")), 1)
        self.assertEqual(self.store.search_fts('"('), [])
        self.store.delete_session(changed.uid)
        self.assertFalse(self.store.search_fts("updated"))
        with closing(sqlite3.connect(self.store.db_path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(db.execute("SELECT count(*) FROM sessions_fts").fetchone()[0], 0)

    def test_clusters_atomic(self):
        self.store.upsert_machine(MachineNode("node", active_tools=["manual"]))
        self.store.upsert_sessions([self.session])
        parent = GraphEdge("root", self.session.uid, "parent")
        relay = GraphEdge("previous", self.session.uid, "relay")
        self.store.upsert_edges([parent])
        self.store.replace_clusters_and_relay_edges([TopicCluster("topic")], [relay], {self.session.uid: "topic"})
        with self.assertRaises(ValueError):
            self.store.replace_clusters_and_relay_edges([], [parent])
        self.store.upsert_sessions([self.session])
        self.assertEqual(self.store.search_fts("atlas")[0]["cluster_id"], "topic")
        with closing(sqlite3.connect(self.store.db_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM edges").fetchone()[0], 2)
            self.store.replace_clusters_and_relay_edges([], [])
            self.assertEqual(db.execute("SELECT kind FROM edges").fetchall(), [("parent",)])

    def test_overrides_dispatches(self):
        self.assertIsNone(self.store.get_user_override("one"))
        self.store.set_user_override("one", title="Mine", pinned=True)
        self.store.set_user_override("one", memo="next")
        self.assertEqual(self.store.get_user_override("one")["title"], "Mine")
        with self.assertRaises(ValueError):
            self.store.set_user_override("one", unknown=1)
        ticket = DispatchTicket(target_machine="node", instruction="task", meta={"key": "value"})
        identity = self.store.create_dispatch(ticket)
        self.assertEqual(self.store.list_dispatches("node", "pending")[0], ticket.to_dict())
        self.store.update_dispatch(identity, "done", "complete")
        self.assertEqual(self.store.list_dispatches(status="done")[0]["reply"], "complete")
        with self.assertRaises(KeyError):
            self.store.update_dispatch("missing", "done")

    def test_parallel_writers(self):
        def add(index):
            self.store.upsert_sessions([SessionRecord("node", "manual", str(index), "Parallel")])
            self.store.search_fts("parallel", 1)

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(add, range(60)))
        self.assertEqual(len(self.store.search_fts("parallel")), 50)
        self.assertEqual(len(self.store.search_fts("parallel", 100)), 60)
