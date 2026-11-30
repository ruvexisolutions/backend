"""Centralized bounds, retention, and safety configuration for S2-06 AI Assistant."""

ASSISTANT_VERSION: str = "1.0.0"

# Orchestration bounds
MAX_TOOL_CALLS_PER_REQUEST: int = 4
MAX_ORCHESTRATION_ITERATIONS: int = 3
MAX_EXECUTION_SECONDS: float = 20.0
MAX_TOOL_OUTPUT_BYTES: int = 16384

# Conversation bounds & retention
MAX_CONVERSATIONS_IN_STORE: int = 500
MAX_HISTORY_MESSAGES: int = 12
MAX_USER_MESSAGE_CHARS: int = 1500
CONVERSATION_TTL_SECONDS: int = 3600
