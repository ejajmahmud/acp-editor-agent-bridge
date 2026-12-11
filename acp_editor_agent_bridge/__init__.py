"""ACP Editor Agent Bridge: bidirectional NDJSON codec, capability negotiation, and permission multiplexer."""
from .core import (
    ACP_PROTOCOL_VERSION,
    AcpBridgeSession,
    AcpFrameCodec,
    AcpProtocolError,
    AgentCapabilities,
    EditorCapabilities,
    FrameBuffer,
    NegotiatedCapabilities,
    PermissionDecision,
    PermissionMultiplexer,
    PermissionOptionKind,
    PermissionRequest,
)

__version__ = "0.1.0"
__all__ = [
    "ACP_PROTOCOL_VERSION",
    "AcpBridgeSession",
    "AcpFrameCodec",
    "AcpProtocolError",
    "AgentCapabilities",
    "EditorCapabilities",
    "FrameBuffer",
    "NegotiatedCapabilities",
    "PermissionDecision",
    "PermissionMultiplexer",
    "PermissionOptionKind",
    "PermissionRequest",
]
