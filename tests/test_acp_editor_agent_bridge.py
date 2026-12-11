import contextlib
import io
import json
import os
import tempfile
import unittest
from acp_editor_agent_bridge import (
    AcpBridgeSession,
    AcpProtocolError,
    AgentCapabilities,
    EditorCapabilities,
    PermissionOptionKind,
)
from acp_editor_agent_bridge.cli import main


class TestAcpEditorAgentBridge(unittest.TestCase):
    def test_incremental_ndjson_codec_handles_split_chunks(self):
        session = AcpBridgeSession()
        line1 = session.codec.encode_request("fs/readTextFile", {"path": "a.py"}, req_id=1)
        line2 = session.codec.encode_notification("session/update", {"progress": 0.5})
        combined = line1 + line2
        part1, part2 = combined[:18], combined[18:]
        self.assertEqual(session.buffer.feed(part1), [])
        self.assertTrue(session.buffer.has_pending)
        frames = session.buffer.feed(part2)
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[0]["method"], "fs/readTextFile")
        self.assertEqual(frames[1]["method"], "session/update")

    def test_blocks_workspace_path_traversal(self):
        session = AcpBridgeSession(workspace_root="/srv/repo")
        self.assertEqual(session.resolve_workspace_path("src/mod.py"), "/srv/repo/src/mod.py")
        with self.assertRaises(AcpProtocolError):
            session.resolve_workspace_path("../../etc/passwd")
        with self.assertRaises(AcpProtocolError):
            session.resolve_workspace_path("/etc/shadow")

    def test_enforces_negotiated_capabilities_and_terminal_guard(self):
        session = AcpBridgeSession(
            workspace_root="/repo",
            editor_caps=EditorCapabilities(read_text_file=True, write_text_file=False, terminal=True),
            agent_caps=AgentCapabilities(load_session=True),
        )
        with self.assertRaises(AcpProtocolError):
            session.validate_tool_request("fs/writeTextFile", {"path": "a.txt"})
        with self.assertRaises(AcpProtocolError):
            session.validate_tool_request("terminal/create", {"command": "rm -rf /", "cwd": "."})
        ok = session.validate_tool_request("terminal/create", {"command": "python -m unittest", "cwd": "."})
        self.assertEqual(ok["cwd"], "/repo")

    def test_permission_multiplexer_caches_allow_always_and_reject_always(self):
        session = AcpBridgeSession()
        self.assertIsNone(session.permissions.enqueue("p1", "fs.write", "src/*", "Modify src/a.py"))
        dec1 = session.permissions.resolve("p1", "allow_always")
        self.assertEqual(dec1.outcome, "selected")
        self.assertFalse(dec1.cached)

        auto = session.permissions.enqueue("p2", "fs.write", "src/*", "Modify src/b.py")
        self.assertIsNotNone(auto)
        self.assertTrue(auto.cached)
        self.assertEqual(auto.option, PermissionOptionKind.ALLOW_ALWAYS)

        self.assertIsNone(session.permissions.enqueue("p3", "terminal", "sudo", "Run sudo"))
        dec3 = session.permissions.resolve("p3", "reject_always")
        self.assertEqual(dec3.outcome, "rejected")
        auto_rej = session.permissions.enqueue("p4", "terminal", "sudo", "Run sudo again")
        self.assertEqual(auto_rej.outcome, "rejected")

    def test_rejects_unsupported_protocol_version_and_bad_frames(self):
        session = AcpBridgeSession()
        with self.assertRaises(AcpProtocolError):
            session.negotiate(99, EditorCapabilities(), AgentCapabilities())
        with self.assertRaises(AcpProtocolError):
            session.codec.decode_line('{"jsonrpc":"1.0","method":"x"}')

    def test_cli_demo_and_frames_file(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main([])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["framesParsed"], 3)
        self.assertEqual(out["permissionDecision"]["option"], "allow_always")

        with tempfile.TemporaryDirectory() as tmp:
            fp = os.path.join(tmp, "frames.ndjson")
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write('{"jsonrpc":"2.0","id":1,"method":"fs/writeTextFile","params":{"path":"docs/a.md"}}\n')
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = main(["--frames", fp, "--workspace", "/w", "--allow-write"])
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(buf2.getvalue())["validated"][0]["resolvedPath"], "/w/docs/a.md")
