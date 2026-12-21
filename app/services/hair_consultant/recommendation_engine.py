"""Component B — Independent Multi-Factor Hairstyle Recommendation Engine."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

ENGINE_VERSION = "consultant-rec-v1.0"


def _normalize_list(values: Any) -> List[str]:
    if not isinstance(values, list):
        return []
    return [str(v).strip().lower() for v in values if str(v).strip()]


def _infer_secondary_shapes(primary: str, secondary_chars: List[str], proportions: Dict[str, Any]) -> List[str]:
    shapes: List[str] = []
    if primary and primary not in ("uncertain", "combination"):
        shapes.append(primary)
    joined = " ".join(secondary_chars).lower()
    jaw = str(proportions.get("jawlineStructure") or "").lower()
    face_len = str(proportions.get("faceLength") or "").lower()
    forehead = str(proportions.get("foreheadWidth") or "").lower()
    for candidate in ("oval", "round", "square", "oblong", "heart", "diamond"):
        if candidate in joined and candidate not in shapes:
            shapes.append(candidate)
    if face_len == "long" and "oblong" not in shapes:
        shapes.append("oblong")
    if jaw in ("angular", "broad") and "square" not in shapes:
        shapes.append("square")
    if forehead == "broad" and jaw in ("narrow", "pointed", "soft") and "heart" not in shapes:
        shapes.append("heart")
    return shapes or ["oval"]


def _has_recession_indicator(facial: Dict[str, Any], hair: Dict[str, Any]) -> bool:
    combined = (
        f"{facial.get('hairlineShape', '')} "
        f"{hair.get('hairlineCharacteristics', '')} "
        f"{hair.get('visibleRecessionNotes', '')}"
    ).lower()
    if any(neg in combined for neg in ("none clearly visible", "no visible recession", "no recession", "straight and full")):
        return False
    return any(tok in combined for tok in ("reced", "temple", "m-shape", "widow", "thinning front", "higher corner"))


def _score_style(
    item: Dict[str, Any],
    *,
    primary_shape: str,
    secondary_shapes: List[str],
    proportions: Dict[str, Any],
    hair_type: str,
    density: str,
    thickness: str,
    volume: str,
    has_recession: bool,
    prefs: Dict[str, Any],
) -> Dict[str, Any]:
    suitable_shapes = _normalize_list(item.get("suitableFaceShapes"))
    compat_hair = _normalize_list(item.get("compatibleHairTypes"))
    compat_density = _normalize_list(item.get("compatibleDensities"))
    appearances = _normalize_list(item.get("appearances"))
    fade_opts = _normalize_list(item.get("fadeOptions"))
    less_notes = item.get("lessSuitableNotes") if isinstance(item.get("lessSuitableNotes"), dict) else {}

    score = 35
    face_reasons: List[str] = []
    hair_reasons: List[str] = []
    caution_reasons: List[str] = []

    # 1) Facial geometry fit (up to +26)
    if primary_shape in suitable_shapes:
        score += 22
        face_reasons.append(f"Balances your {primary_shape} primary facial structure cleanly.")
    elif any(s in suitable_shapes for s in secondary_shapes):
        score += 13
        matched = next(s for s in secondary_shapes if s in suitable_shapes)
        face_reasons.append(f"Supports your secondary {matched} characteristics.")
    elif primary_shape == "combination":
        score += 12
        face_reasons.append("Adapts flexibly across hybrid facial proportions.")
    else:
        score -= 10
        if primary_shape in less_notes:
            caution_reasons.append(str(less_notes[primary_shape]))
        else:
            caution_reasons.append(f"Proportion balance is less ideal for a primarily {primary_shape} structure.")

    # Extra proportion nuance
    jaw = str(proportions.get("jawlineStructure") or "").lower()
    forehead = str(proportions.get("foreheadWidth") or "").lower()
    if forehead == "broad" and "fringe" in str(item.get("fringeNotes") or "").lower():
        score += 4
        face_reasons.append("Soft framing around the brow helps balance a broader forehead.")
    if jaw in ("soft", "rounded") and item.get("defaultFade") and "no fade" not in str(item.get("defaultFade")).lower():
        score += 3
        face_reasons.append("Cleaner tapered sides sharpen softer jawline contours.")

    # 2) Hair characteristics fit (up to +24)
    if hair_type in compat_hair:
        score += 14
        hair_reasons.append(f"Built directly for natural {hair_type} hair movement.")
    elif hair_type == "uncertain":
        score += 6
        hair_reasons.append("Adaptable silhouette — confirm exact layering with your stylist in person.")
    else:
        score -= 14
        if hair_type in less_notes:
            caution_reasons.append(str(less_notes[hair_type]))
        else:
            caution_reasons.append(f"Naturally suited for {', '.join(compat_hair)} rather than {hair_type} hair.")

    if density in compat_density:
        score += 6
        hair_reasons.append(f"Works smoothly with {density} hair density.")
    elif density == "low" and "low" not in compat_density:
        score -= 10
        caution_reasons.append(str(less_notes.get("low") or "Typically requires medium-to-high density for full shape."))

    if has_recession:
        if item.get("recessionFriendly"):
            score += 6
            hair_reasons.append("Recommended hairline-friendly shape with soft forward or textured balance.")
        elif str(item.get("name") or "").lower() in ("sculpted classic pompadour", "structured slick back with mid fade", "relaxed top knot with soft taper"):
            score -= 12
            caution_reasons.append("Pulled-back styles leave temples more exposed compared with textured forward shapes.")

    if thickness == "fine" and volume == "low" and item.get("lengthClass") == "long":
        score -= 6
        caution_reasons.append("Long heavy lengths can flatten fine, low-volume hair unless layered carefully.")

    # 3) Personal preferences fit (up to +22)
    pref_len = str(prefs.get("preferredLength") or "").strip().lower()
    if pref_len and pref_len != "skip":
        if str(item.get("lengthClass") or "").lower() == pref_len:
            score += 8
        else:
            score -= 5

    pref_app = str(prefs.get("appearance") or "").strip().lower()
    if pref_app and pref_app != "skip":
        if pref_app in appearances:
            score += 6
        elif pref_app in less_notes:
            score -= 6
            caution_reasons.append(str(less_notes[pref_app]))

    pref_maint = str(prefs.get("maintenance") or "").strip().lower()
    if pref_maint and pref_maint != "skip":
        if str(item.get("maintenanceLevel") or "").lower() == pref_maint:
            score += 5
        elif pref_maint == "low" and str(item.get("maintenanceLevel") or "").lower() == "high":
            score -= 8
            caution_reasons.append("Higher daily maintenance than your stated preference.")

    pref_prod = str(prefs.get("stylingProducts") or "").strip().lower()
    if pref_prod == "none" and str(item.get("stylingProductLevel") or "").lower() == "daily":
        score -= 6
        caution_reasons.append("Usually relies on daily styling product to hold its shape.")

    pref_fade = str(prefs.get("fadePreference") or "").strip().lower()
    if pref_fade and pref_fade != "skip":
        if pref_fade in fade_opts:
            score += 4

    final_score = max(12, min(98, int(round(score))))
    suggested_fade = item.get("defaultFade") or ""
    if pref_fade and pref_fade != "skip" and pref_fade in fade_opts:
        label_map = {"low": "Low Fade", "mid": "Mid Fade", "high": "High Fade", "no_fade": "No Fade (Scissor Taper)", "taper": "Taper Fade"}
        suggested_fade = label_map.get(pref_fade, suggested_fade)

    why_face = " ".join(face_reasons) or f"Evaluated against your {primary_shape} proportions."
    why_hair = " ".join(hair_reasons) or f"Matched against {hair_type} hair with {density} density."
    less_reason = " ".join(caution_reasons) if caution_reasons else "Scores lower against your combined facial, hair texture, and maintenance profile."

    return {
        "hairstyleId": item["id"],
        "tryonHaircutId": item.get("tryonHaircutId") or item["id"],
        "name": item["name"],
        "category": item["category"],
        "description": item["description"],
        "suitabilityScore": final_score,
        "whyItSuitsFace": why_face,
        "hairTextureCompatibility": why_hair,
        "suggestedTopLength": item.get("topLengthRange") or "Discuss exact inches in chair",
        "suggestedSideLength": item.get("sideLengthRange") or "Tailored taper",
        "fadeRecommendation": suggested_fade,
        "fadeOptions": item.get("fadeOptions") or [],
        "maintenanceDifficulty": item.get("maintenanceLevel") or "medium",
        "stylingTimeMinutes": int(item.get("stylingTimeMinutes") or 8),
        "recommendedProducts": list(item.get("recommendedProducts") or []),
        "stylingInstructions": list(item.get("stylingInstructions") or []),
        "barberCuttingNotes": list(item.get("barberCuttingNotes") or []),
        "fringeNotes": item.get("fringeNotes") or "",
        "beardCompatibility": item.get("beardCompatibility") or "",
        "experimentalLevel": item.get("experimentalLevel") or "conservative",
        "lessSuitableReason": less_reason,
    }


def build_recommendations(
    *,
    catalogue: List[Dict[str, Any]],
    facial_profile: Dict[str, Any],
    hair_profile: Dict[str, Any],
    preferences: Dict[str, Any],
) -> Dict[str, Any]:
    """Combines actual facial analysis + hair profile + preferences into ranked recommendations."""
    primary_shape = str(facial_profile.get("primaryFaceShape") or "oval").strip().lower()
    secondary_chars = facial_profile.get("secondaryCharacteristics") or []
    proportions = facial_profile.get("proportions") or {}
    secondary_shapes = _infer_secondary_shapes(primary_shape, secondary_chars, proportions)

    hair_type = str(hair_profile.get("hairType") or "uncertain").strip().lower()
    density = str(hair_profile.get("density") or "medium").strip().lower()
    thickness = str(hair_profile.get("thickness") or "medium").strip().lower()
    volume = str(hair_profile.get("volume") or "medium").strip().lower()
    has_recession = _has_recession_indicator(facial_profile, hair_profile)

    willingness = str(preferences.get("willingnessToExperiment") or "moderate").strip().lower()

    scored = [
        _score_style(
            item,
            primary_shape=primary_shape,
            secondary_shapes=secondary_shapes,
            proportions=proportions,
            hair_type=hair_type,
            density=density,
            thickness=thickness,
            volume=volume,
            has_recession=has_recession,
            prefs=preferences,
        )
        for item in catalogue
        if item.get("isActive", True)
    ]

    scored.sort(key=lambda x: (-x["suitabilityScore"], x["name"]))

    # Top 5 primary recommendations
    if willingness == "conservative":
        conservative_pool = [s for s in scored if s["experimentalLevel"] != "experimental"]
        top_5 = (conservative_pool if len(conservative_pool) >= 5 else scored)[:5]
    else:
        top_5 = scored[:5]

    top_ids = {t["hairstyleId"] for t in top_5}

    # 3 experimental alternatives worth trying (not already in top 5)
    exp_candidates = [
        s for s in scored
        if s["hairstyleId"] not in top_ids and s["experimentalLevel"] in ("experimental", "moderate")
    ]
    if len(exp_candidates) < 3:
        exp_candidates = [s for s in scored if s["hairstyleId"] not in top_ids]
    alternatives = exp_candidates[:3]
    alt_ids = {a["hairstyleId"] for a in alternatives}

    # Bottom 3 less-suitable hairstyles with honest explanations
    remaining = [s for s in reversed(scored) if s["hairstyleId"] not in top_ids and s["hairstyleId"] not in alt_ids]
    less_suitable = remaining[:3]

    return {
        "engineVersion": ENGINE_VERSION,
        "topRecommendations": top_5,
        "experimentalAlternatives": alternatives,
        "lessSuitable": less_suitable,
    }
