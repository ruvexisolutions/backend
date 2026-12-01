"""Rule-based hairstyle recommendation engine for RUVEXI AI Style Studio."""

from typing import List, Optional, Tuple

from app.services.style_studio.face_style_catalog import HAIRSTYLE_CATALOG
from app.services.style_studio.schemas import (
    FaceMetricsInput,
    FaceShapeLiteral,
    RecommendationRequest,
    RecommendationResponse,
    StyleRecommendationItem,
)

RECOMMENDATION_DISCLAIMER = (
    "Face-shape estimates and hairstyle suggestions are approximate styling guides based on "
    "facial proportions and your selected preferences. Your salon stylist can tailor the final cut "
    "to your hair texture and growth pattern."
)


def estimate_face_shape_from_metrics(metrics: FaceMetricsInput) -> FaceShapeLiteral:
    """Estimates face shape from facial geometry ratios only (no identity or sensitive attributes)."""
    l_w = metrics.face_length_to_width
    jaw_cheek = metrics.jaw_to_cheekbone_ratio
    forehead_cheek = metrics.forehead_to_cheekbone_ratio

    if l_w >= 1.52:
        return "oblong"
    if l_w <= 1.15 and jaw_cheek >= 0.82:
        return "round" if forehead_cheek < 0.92 else "square"
    if jaw_cheek >= 0.92 and forehead_cheek >= 0.90:
        return "square"
    if forehead_cheek >= 0.95 and jaw_cheek <= 0.78:
        return "heart"
    if forehead_cheek <= 0.85 and jaw_cheek <= 0.82:
        return "diamond"
    return "oval"


def resolve_face_shape(req: RecommendationRequest) -> Tuple[FaceShapeLiteral, bool]:
    if req.face_shape is not None:
        return req.face_shape, req.face_metrics is not None
    if req.face_metrics is not None:
        return estimate_face_shape_from_metrics(req.face_metrics), True
    return "oval", True


def generate_recommendations(
    req: RecommendationRequest,
    *,
    tryon_available: bool,
) -> RecommendationResponse:
    """Filters and ranks supported hairstyles using explicit rules (never fabricates claims)."""
    face_shape, is_estimate = resolve_face_shape(req)

    candidates = []
    for item in HAIRSTYLE_CATALOG:
        if req.preferred_length and req.preferred_length != "no_preference":
            if item["length"] != req.preferred_length:
                continue
        if req.category_filter and req.category_filter.strip().lower() != "all":
            if item["category"].lower() != req.category_filter.strip().lower():
                continue
        if req.maintenance and item["maintenance"] != req.maintenance:
            continue
        if req.preferred_style and req.preferred_style not in item["styles"]:
            continue

        score = 0
        if face_shape in item["best_face_shapes"]:
            score += 40
        if req.preferred_style and req.preferred_style in item["styles"]:
            score += 25
        if req.maintenance and item["maintenance"] == req.maintenance:
            score += 20
        if req.preferred_length and req.preferred_length != "no_preference" and item["length"] == req.preferred_length:
            score += 15

        why = item["suitability_reasons"].get(
            face_shape,
            f"Matches your selected {item['length']} length and {item['maintenance']}-maintenance preference.",
        )

        suggested_color: Optional[str] = None
        if req.hair_color and req.hair_color.strip().lower() not in ("", "keep my natural colour", "keep natural"):
            suggested_color = req.hair_color.strip()
        elif item.get("suggested_colors"):
            suggested_color = item["suggested_colors"][0]

        candidates.append(
            (
                -score,
                item["name"],
                StyleRecommendationItem(
                    id=item["id"],
                    name=item["name"],
                    category=item["category"],
                    description=item["description"],
                    why_it_suits=why,
                    maintenance_level=item["maintenance"],
                    recommended_length=item["length"],
                    styles=list(item["styles"]),
                    suggested_color=suggested_color,
                    tryon_available=tryon_available,
                ),
            )
        )

    candidates.sort(key=lambda row: (row[0], row[1]))
    ranked: List[StyleRecommendationItem] = [row[2] for row in candidates]

    return RecommendationResponse(
        estimated_face_shape=face_shape,
        face_shape_is_estimate=is_estimate,
        recommendations=ranked[: req.limit],
        total_matches=len(ranked),
        disclaimer=RECOMMENDATION_DISCLAIMER,
    )
