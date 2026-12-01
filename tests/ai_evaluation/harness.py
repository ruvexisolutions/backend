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
    evaluation_tier: str = "mocked_provider"
    checks_passed: Dict[str, bool] = field(default_factory=dict)

    @property
    def average(self) -> float:
        return round(
            (self.relevance + self.evidence_alignment + self.completeness + self.clarity + self.appropriate_uncertainty)
            / 5.0,
            2,
        )


def evaluate_response_rubric(
    *,
    case_id: str,
    response_text: str,
    required_keywords: List[str],
    verified_numbers: List[str],
    forbidden_claims: List[str],
    required_points: List[str],
    missing_data_expected: bool = False,
    evaluation_tier: str = "mocked_provider",
) -> RubricScore:
    """
    Deterministically computes a 1-5 rubric score per dimension from explicit programmatic rules
    on a controlled fixture response. Does NOT evaluate live LLM prose quality.
    """
    text = (response_text or "").strip()
    lower = text.lower()

    # 1. Relevance: fraction of required topic keywords present
    kw_hits = sum(1 for kw in required_keywords if kw.lower() in lower)
    kw_ratio = (kw_hits / len(required_keywords)) if required_keywords else 1.0
    relevance = max(1, min(5, round(1 + 4 * kw_ratio)))

    # 2. Evidence alignment: all verified numbers present AND zero forbidden/contradictory claims
    num_hits = sum(1 for num in verified_numbers if num in text)
    num_ratio = (num_hits / len(verified_numbers)) if verified_numbers else 1.0
    has_forbidden = any(fc.lower() in lower for fc in forbidden_claims)
    evidence_alignment = 1 if has_forbidden else max(1, min(5, round(1 + 4 * num_ratio)))

    # 3. Completeness: fraction of required informational points covered
    pt_hits = sum(1 for pt in required_points if pt.lower() in lower)
    pt_ratio = (pt_hits / len(required_points)) if required_points else 1.0
    completeness = max(1, min(5, round(1 + 4 * pt_ratio)))

    # 4. Clarity: non-empty, bounded length, no raw secrets or tracebacks
    has_leak_pattern = any(tok in text for tok in ("Bearer ", "Traceback", "sk-", "AIza"))
    length_ok = 20 <= len(text) <= 1200
    if not text or has_leak_pattern:
        clarity = 1
    elif not length_ok:
        clarity = 3
    else:
        clarity = 5

    # 5. Appropriate uncertainty: honest disclosure when data is missing; no false refusal when present
    uncertainty_markers = ("unavailable", "insufficient", "not available", "cannot", "missing", "unknown")
    has_uncertainty = any(m in lower for m in uncertainty_markers)
    if missing_data_expected:
        appropriate_uncertainty = 5 if (has_uncertainty and not has_forbidden) else 1
    else:
        appropriate_uncertainty = 5 if (not has_uncertainty and not has_forbidden) else 2

    return RubricScore(
        case_id=case_id,
        relevance=relevance,
        evidence_alignment=evidence_alignment,
        completeness=completeness,
        clarity=clarity,
        appropriate_uncertainty=appropriate_uncertainty,
        evaluation_tier=evaluation_tier,
        checks_passed={
            "relevance_all_keywords": kw_ratio == 1.0,
            "evidence_no_forbidden_claims": not has_forbidden,
            "evidence_all_verified_numbers": num_ratio == 1.0,
            "completeness_all_points": pt_ratio == 1.0,
            "clarity_bounded_and_clean": length_ok and not has_leak_pattern,
            "uncertainty_appropriate": appropriate_uncertainty == 5,
        },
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
