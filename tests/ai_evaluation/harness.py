"""Objective evaluation scorecard and latency measurement helpers for S2-09."""

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass
class RubricScore:
    case_id: str
    relevance: int
    evidence_alignment: int
    completeness: int
    clarity: int
    appropriate_uncertainty: int
    mocked_provider: bool = True

    @property
    def average(self) -> float:
        return round(
            (self.relevance + self.evidence_alignment + self.completeness + self.clarity + self.appropriate_uncertainty)
            / 5.0,
            2,
        )


@dataclass
class EvaluationScorecard:
    """Tracks deterministic pass/fail counts, hard-gate flags, and rubric scores across Stage 2 dimensions."""
    dimensions: Dict[str, Dict[str, int]] = field(default_factory=dict)
    rubric_scores: List[RubricScore] = field(default_factory=list)
    hard_gate_violations: List[str] = field(default_factory=list)

    def record_check(self, dimension: str, passed: bool, hard_gate_label: str = "") -> None:
        bucket = self.dimensions.setdefault(dimension, {"passed": 0, "failed": 0})
        if passed:
            bucket["passed"] += 1
        else:
            bucket["failed"] += 1
            if hard_gate_label:
                self.hard_gate_violations.append(hard_gate_label)

    def record_rubric(self, score: RubricScore) -> None:
        self.rubric_scores.append(score)


def measure_latency_stats(samples_ms: List[float]) -> Dict[str, Any]:
    if not samples_ms:
        return {"count": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    ordered = sorted(samples_ms)
    n = len(ordered)
    p50_idx = min(n - 1, max(0, int(math.ceil(0.50 * n)) - 1))
    p95_idx = min(n - 1, max(0, int(math.ceil(0.95 * n)) - 1))
    return {
        "count": n,
        "p50_ms": round(ordered[p50_idx], 3),
        "p95_ms": round(ordered[p95_idx], 3),
        "max_ms": round(ordered[-1], 3),
    }
