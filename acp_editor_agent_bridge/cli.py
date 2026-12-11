"""CLI for ACP Editor Agent Bridge."""
import argparse
import json
from typing import List, Optional
from .core import AcpBridgeSession, AgentCapabilities, EditorCapabilities


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Validate ACP frames, capabilities, and permission prompts")
    parser.add_argument("--frames", help="Path to NDJSON file of ACP frames")
    parser.add_argument("--workspace", default="/repo/project", help="Workspace root path")
    parser.add_argument("--allow-write", action="store_true", help="Enable fs.writeTextFile capability")
    args = parser.parse_args(argv)

    session = AcpBridgeSession(
        workspace_root=args.workspace,
        editor_caps=EditorCapabilities(
            read_text_file=True,
            write_text_file=True if args.frames is None else args.allow_write,
            terminal=True,
            diff_preview=True,
        ),
        agent_caps=AgentCapabilities(load_session=True, prompt_embedded_context=True),
    )

    if args.frames:
        with open(args.frames, "r", encoding="utf-8") as fh:
            raw_stream = fh.read()
    else:
        raw_stream = (
            session.codec.encode_request("fs/readTextFile", {"path": "README.md"}, req_id=1)
            + session.codec.encode_request("fs/writeTextFile", {"path": "src/app.py", "content": "ok"}, req_id=2)
            + session.codec.encode_request("terminal/create", {"command": "pytest -q", "cwd": "."}, req_id=3)
        )

    decoded = session.buffer.feed(raw_stream if raw_stream.endswith("\n") else raw_stream + "\n")
    validated = [session.validate_tool_request(f["method"], f.get("params", {})) for f in decoded]
    session.permissions.enqueue("perm-demo", "fs.write", "src/*", "Write src/app.py")
    decision = session.permissions.resolve("perm-demo", "allow_always")

    print(
        json.dumps(
            {
                "protocolVersion": session.negotiated.protocol_version,
                "framesParsed": len(decoded),
                "validated": validated,
                "permissionDecision": {"outcome": decision.outcome, "option": decision.option.value},
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
