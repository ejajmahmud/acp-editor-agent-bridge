"""Core ACP bidirectional JSON-RPC codec, capability negotiator, and permission multiplexer."""
import json
import posixpath
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Sequence, Tuple


ACP_PROTOCOL_VERSION = 1


class AcpProtocolError(ValueError):
    """Raised on malformed ACP frames, workspace escapes, or unauthorized actions."""


class PermissionOptionKind(str, Enum):
    ALLOW_ONCE = "allow_once"
    ALLOW_ALWAYS = "allow_always"
    REJECT_ONCE = "reject_once"
    REJECT_ALWAYS = "reject_always"


@dataclass(frozen=True)
class EditorCapabilities:
    read_text_file: bool = True
    write_text_file: bool = False
    terminal: bool = False
    diff_preview: bool = True


@dataclass(frozen=True)
class AgentCapabilities:
    load_session: bool = False
    prompt_image: bool = False
    prompt_embedded_context: bool = True
    mcp_http: bool = False


@dataclass(frozen=True)
class NegotiatedCapabilities:
    protocol_version: int
    can_read_files: bool
    can_write_files: bool
    can_run_terminal: bool
    can_preview_diff: bool
    can_load_session: bool
    can_embed_context: bool


class AcpFrameCodec:
    """Encodes and decodes ACP JSON-RPC 2.0 NDJSON frames."""

    def encode_request(self, method: str, params: Optional[Dict[str, Any]], req_id: Any) -> str:
        if not method:
            raise AcpProtocolError("ACP method must be non-empty")
        frame: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            frame["params"] = params
        return json.dumps(frame, separators=(",", ":")) + "\n"

    def encode_notification(self, method: str, params: Optional[Dict[str, Any]] = None) -> str:
        if not method:
            raise AcpProtocolError("ACP notification method must be non-empty")
        frame: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            frame["params"] = params
        return json.dumps(frame, separators=(",", ":")) + "\n"

    def encode_response(self, req_id: Any, result: Any) -> str:
        frame = {"jsonrpc": "2.0", "id": req_id, "result": result}
        return json.dumps(frame, separators=(",", ":")) + "\n"

    def encode_error(self, req_id: Any, code: int, message: str) -> str:
        frame = {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}
        return json.dumps(frame, separators=(",", ":")) + "\n"

    def decode_line(self, line: str) -> Dict[str, Any]:
        stripped = line.strip()
        if not stripped:
            raise AcpProtocolError("Empty ACP frame line")
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise AcpProtocolError(f"Invalid JSON in ACP frame: {exc.msg}") from exc
        if not isinstance(obj, dict) or obj.get("jsonrpc") != "2.0":
            raise AcpProtocolError("ACP frame must be a JSON-RPC 2.0 object")
        has_method = isinstance(obj.get("method"), str)
        has_result_or_err = "result" in obj or "error" in obj
        if not has_method and not has_result_or_err:
            raise AcpProtocolError("ACP frame missing method, result, or error")
        return obj


class FrameBuffer:
    """Incremental NDJSON stream parser handling arbitrary chunk boundaries."""

    def __init__(self, codec: Optional[AcpFrameCodec] = None) -> None:
        self._codec = codec or AcpFrameCodec()
        self._buf = ""

    def feed(self, chunk: str) -> List[Dict[str, Any]]:
        self._buf += chunk
        frames: List[Dict[str, Any]] = []
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                frames.append(self._codec.decode_line(line))
        return frames

    @property
    def has_pending(self) -> bool:
        return bool(self._buf.strip())


@dataclass(frozen=True)
class PermissionRequest:
    request_id: str
    tool_kind: str
    scope: str
    title: str
    options: Tuple[PermissionOptionKind, ...] = (
        PermissionOptionKind.ALLOW_ONCE,
        PermissionOptionKind.ALLOW_ALWAYS,
        PermissionOptionKind.REJECT_ONCE,
        PermissionOptionKind.REJECT_ALWAYS,
    )


@dataclass(frozen=True)
class PermissionDecision:
    request_id: str
    outcome: str
    option: PermissionOptionKind
    cached: bool = False


class PermissionMultiplexer:
    """Multiplexes editor permission prompts and caches persistent allow/reject rules."""

    def __init__(self) -> None:
        self._pending: Dict[str, PermissionRequest] = {}
        self._policy_cache: Dict[Tuple[str, str], PermissionOptionKind] = {}

    def enqueue(
        self,
        request_id: str,
        tool_kind: str,
        scope: str,
        title: str,
    ) -> Optional[PermissionDecision]:
        """Queue a permission request, or auto-resolve if a persistent rule matches."""
        cached_opt = self._policy_cache.get((tool_kind, scope))
        if cached_opt is not None:
            outcome = "selected" if cached_opt == PermissionOptionKind.ALLOW_ALWAYS else "rejected"
            return PermissionDecision(request_id=request_id, outcome=outcome, option=cached_opt, cached=True)

        if request_id in self._pending:
            raise AcpProtocolError(f"Duplicate pending permission request '{request_id}'")
        self._pending[request_id] = PermissionRequest(
            request_id=request_id,
            tool_kind=tool_kind,
            scope=scope,
            title=title,
        )
        return None

    def pending_ids(self) -> Tuple[str, ...]:
        return tuple(self._pending.keys())

    def resolve(self, request_id: str, option: str) -> PermissionDecision:
        if request_id not in self._pending:
            raise AcpProtocolError(f"Unknown pending permission request '{request_id}'")
        opt = PermissionOptionKind(option)
        req = self._pending.pop(request_id)
        if opt in (PermissionOptionKind.ALLOW_ALWAYS, PermissionOptionKind.REJECT_ALWAYS):
            self._policy_cache[(req.tool_kind, req.scope)] = opt
        outcome = "selected" if opt in (PermissionOptionKind.ALLOW_ONCE, PermissionOptionKind.ALLOW_ALWAYS) else "rejected"
        return PermissionDecision(request_id=request_id, outcome=outcome, option=opt, cached=False)

    def cancel(self, request_id: str) -> bool:
        return self._pending.pop(request_id, None) is not None


class AcpBridgeSession:
    """Coordinates ACP capability negotiation, workspace path safety, and permission multiplexing."""

    def __init__(
        self,
        workspace_root: str = "/workspace",
        editor_caps: Optional[EditorCapabilities] = None,
        agent_caps: Optional[AgentCapabilities] = None,
        blocked_commands: Sequence[str] = ("rm -rf", "mkfs", "shutdown"),
    ) -> None:
        self.workspace_root = posixpath.normpath(workspace_root.replace("\\", "/"))
        self.editor_caps = editor_caps or EditorCapabilities()
        self.agent_caps = agent_caps or AgentCapabilities()
        self.blocked_commands = tuple(blocked_commands)
        self.codec = AcpFrameCodec()
        self.buffer = FrameBuffer(self.codec)
        self.permissions = PermissionMultiplexer()
        self.negotiated = self.negotiate(ACP_PROTOCOL_VERSION, self.editor_caps, self.agent_caps)

    def negotiate(
        self,
        requested_version: int,
        editor_caps: EditorCapabilities,
        agent_caps: AgentCapabilities,
    ) -> NegotiatedCapabilities:
        if requested_version != ACP_PROTOCOL_VERSION:
            raise AcpProtocolError(f"Unsupported ACP protocol version {requested_version}")
        return NegotiatedCapabilities(
            protocol_version=ACP_PROTOCOL_VERSION,
            can_read_files=editor_caps.read_text_file,
            can_write_files=editor_caps.write_text_file,
            can_run_terminal=editor_caps.terminal,
            can_preview_diff=editor_caps.diff_preview,
            can_load_session=agent_caps.load_session,
            can_embed_context=agent_caps.prompt_embedded_context,
        )

    def resolve_workspace_path(self, rel_or_abs_path: str) -> str:
        cleaned = rel_or_abs_path.replace("\\", "/").strip()
        if not cleaned:
            raise AcpProtocolError("Workspace path cannot be empty")
        if cleaned.startswith("/"):
            joined = posixpath.normpath(cleaned)
        else:
            joined = posixpath.normpath(posixpath.join(self.workspace_root, cleaned))
        root_prefix = self.workspace_root.rstrip("/") + "/"
        if joined != self.workspace_root and not joined.startswith(root_prefix):
            raise AcpProtocolError(f"Path '{rel_or_abs_path}' escapes workspace root '{self.workspace_root}'")
        return joined

    def validate_tool_request(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if method == "fs/readTextFile":
            if not self.negotiated.can_read_files:
                raise AcpProtocolError("Editor did not advertise fs.readTextFile capability")
            return {"resolvedPath": self.resolve_workspace_path(str(params.get("path", "")))}
        if method == "fs/writeTextFile":
            if not self.negotiated.can_write_files:
                raise AcpProtocolError("Editor did not advertise fs.writeTextFile capability")
            return {
                "resolvedPath": self.resolve_workspace_path(str(params.get("path", ""))),
                "diffPreview": self.negotiated.can_preview_diff,
            }
        if method == "terminal/create":
            if not self.negotiated.can_run_terminal:
                raise AcpProtocolError("Editor did not advertise terminal capability")
            cmd = str(params.get("command", "")).strip()
            if not cmd:
                raise AcpProtocolError("Terminal command cannot be empty")
            lowered = cmd.lower()
            for bad in self.blocked_commands:
                if bad in lowered:
                    raise AcpProtocolError(f"Blocked dangerous terminal command pattern '{bad}'")
            cwd = self.resolve_workspace_path(str(params.get("cwd", ".")))
            return {"command": cmd, "cwd": cwd}
        raise AcpProtocolError(f"Unsupported ACP bridge method '{method}'")
