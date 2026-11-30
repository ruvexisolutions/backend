"""Tenant- and branch-scoped TTL cache for S2-02 Business Insights."""

import threading
import time
from typing import Any, Dict, Optional, Tuple


class InsightsTTLCache:
    """Thread-safe in-memory TTL cache strictly partitioned by tenant and branch scope."""

    def __init__(self, max_entries: int = 500):
        self._lock = threading.Lock()
        self._store: Dict[Tuple[str, ...], Tuple[float, Any]] = {}
        self._max_entries = max_entries

    @staticmethod
    def build_key(
        tenant_id: str,
        branch_scope: Optional[str],
        period_type: str,
        start_date: str,
        end_date: str,
        feature: str,
        version: str = "1.0.0",
    ) -> Tuple[str, ...]:
        return (
            tenant_id,
            branch_scope or "SALON_WIDE",
            period_type,
            start_date,
            end_date,
            feature,
            version,
        )

    def get(self, key: Tuple[str, ...]) -> Optional[Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            expires_at, value = entry
            if now >= expires_at:
                self._store.pop(key, None)
                return None
            return value

    def set(self, key: Tuple[str, ...], value: Any, ttl_seconds: int) -> None:
        expires_at = time.monotonic() + max(1, ttl_seconds)
        with self._lock:
            if len(self._store) >= self._max_entries:
                oldest_key = next(iter(self._store))
                self._store.pop(oldest_key, None)
            self._store[key] = (expires_at, value)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


insights_cache = InsightsTTLCache()
