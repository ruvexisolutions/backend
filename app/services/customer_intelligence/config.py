"""Centralized segmentation thresholds and configuration for S2-03 Customer Intelligence.

All thresholds are defined here — never hardcoded in individual modules.
"""

# Recency / retention thresholds (days since last paid invoice)
INACTIVE_DAYS: int = 90       # 90+ days → INACTIVE
AT_RISK_DAYS: int = 45        # 45–89 days → AT_RISK
RECOVERED_WINDOW_DAYS: int = 30  # Was inactive; visited within last 30 days → RECOVERED

# Frequency thresholds (count of paid invoices as visit proxy)
LOYAL_VISITS_MIN: int = 5     # 5+ paid invoices → LOYAL candidate
REGULAR_VISITS_MIN: int = 3   # 3–4 paid invoices → REGULAR candidate
NEW_CUSTOMER_DAYS: int = 30   # Created within last 30 days → NEW

# Value threshold
HIGH_VALUE_PERCENTILE: float = 0.80  # Top 20% by net_collected → HIGH_VALUE

# AI payload limits
AI_TOP_SERVICES_MAX: int = 3    # Max service names sent to AI per customer
AI_CUSTOMER_SAMPLE_MAX: int = 50  # Max anonymised customer rows sent to AI

# Cache TTL (seconds)
METRICS_CACHE_TTL_SECONDS: int = 180
AI_CACHE_TTL_SECONDS: int = 300

# Minimum invoices to compute meaningful per-customer analytics
MIN_INVOICES_FOR_ANALYTICS: int = 1

# Paid invoice statuses (must match S2-02 definition)
PAID_STATUSES: frozenset = frozenset({"paid", "partially_refunded", "refunded"})
