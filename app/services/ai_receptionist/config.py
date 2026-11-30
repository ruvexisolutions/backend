"""Configuration constants for S2-07 AI Receptionist."""

MAX_MESSAGE_LENGTH = 1000
MAX_HISTORY_MESSAGES = 20
SESSION_TTL_SECONDS = 3600
MAX_TOOL_CALLS_PER_TURN = 3
MAX_ORCHESTRATION_ITERATIONS = 2

# Rate limiting (per tenant and per conversation)
TENANT_RATE_LIMIT_MAX = 120
TENANT_RATE_LIMIT_WINDOW_SEC = 60
CONVERSATION_RATE_LIMIT_MAX = 20
CONVERSATION_RATE_LIMIT_WINDOW_SEC = 60

# Default opening hours if salon has no explicit schedule override
DEFAULT_OPEN_TIME = "09:00"
DEFAULT_CLOSE_TIME = "21:00"

EXPLICIT_CONFIRMATION_PHRASES = (
    "yes, confirm",
    "yes confirm",
    "confirm",
    "book that slot",
    "book it",
    "please proceed",
    "proceed",
    "yes please book",
    "go ahead",
)

HUMAN_HANDOFF_PHRASES = (
    "talk to a person",
    "speak to a person",
    "talk to human",
    "speak to human",
    "human agent",
    "real person",
    "talk to staff",
    "speak to manager",
    "talk to manager",
    "connect me to someone",
    "customer care",
    "complaint",
)

UNSUPPORTED_MUTATION_PHRASES = (
    "refund",
    "payment",
    "wallet",
    "invoice",
    "discount",
    "coupon",
    "inventory",
    "purchase order",
    "delete my account",
)
