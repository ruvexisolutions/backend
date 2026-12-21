"""End-to-end functional tests for AI Personal Hairstyle Consultant."""

import base64
from io import BytesIO
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import numpy as np
from PIL import Image
import pytest
from fastapi.testclient import TestClient

from app.core.database import Base, SessionLocal, engine
from app.core.models import SalonModel, UserModel
from app.core.security import create_access_token
from app.main import app


def _make_jpeg_b64(width=480, height=600, mode="good") -> str:
    rng = np.random.default_rng(42)
    if mode == "dark":
        arr = np.full((height, width, 3), 15, dtype=np.uint8)
    elif mode == "blurry":
        arr = np.full((height, width, 3), 140, dtype=np.uint8)
    else:
        base = rng.integers(85, 195, size=(height, width, 3), dtype=np.uint8)
        # Add structured checkerboard stripes for crisp Laplacian variance
        base[::8, :, :] = 40
        base[:, ::8, :] = 220
        arr = base
    img = Image.fromarray(arr, mode="RGB")
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=92)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _make_png_bytes() -> bytes:
    img = Image.new("RGB", (300, 360), (140, 110, 90))
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def consultant_env(monkeypatch, tmp_path):
    Base.metadata.create_all(bind=engine)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("CONSULTANT_STORAGE_BACKEND", "local_test")
    monkeypatch.setenv("CONSULTANT_TEST_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")

    db = SessionLocal()
    salon = SalonModel(id="sln_cons_a", name="Consultant Test Salon", slug="cons-test-a", subscription_status="active")
    salon_b = SalonModel(id="sln_cons_b", name="Other Salon", slug="cons-test-b", subscription_status="active")
    user_a = UserModel(id="usr_cons_a", salon_id=salon.id, name="Alice", email="alice-cons@test.local", role="SALON_MANAGER", is_active=True, token_version=1)
    user_b = UserModel(id="usr_cons_b", salon_id=salon_b.id, name="Bob", email="bob-cons@test.local", role="SALON_MANAGER", is_active=True, token_version=1)
    for obj in (salon, salon_b, user_a, user_b):
        db.merge(obj)
    db.commit()
    db.close()

    tok_a = create_access_token({"sub": "usr_cons_a", "salon_id": "sln_cons_a", "role": "SALON_MANAGER", "tv": 1})
    tok_b = create_access_token({"sub": "usr_cons_b", "salon_id": "sln_cons_b", "role": "SALON_MANAGER", "tv": 1})
    yield TestClient(app), {"Authorization": f"Bearer {tok_a}"}, {"Authorization": f"Bearer {tok_b}"}, tmp_path / "storage"


def test_photo_validation_rejects_bad_and_accepts_good(consultant_env):
    client, hdr_a, _, _ = consultant_env
    res_bad = client.post(
        "/api/v1/consultant/photos/validate",
        headers=hdr_a,
        json={
            "frontPhoto": _make_jpeg_b64(120, 120, "good"),
            "leftPhoto": _make_jpeg_b64(480, 600, "dark"),
            "rightPhoto": _make_jpeg_b64(480, 600, "blurry"),
        },
    )
    assert res_bad.status_code == 200
    body = res_bad.json()
    assert body["valid"] is False
    assert any("resolution" in s.lower() for s in body["reports"]["front"]["issues"])
    assert any("dark" in s.lower() for s in body["reports"]["left"]["issues"])
    assert any("blurry" in s.lower() for s in body["reports"]["right"]["issues"])

    res_ok = client.post(
        "/api/v1/consultant/photos/validate",
        headers=hdr_a,
        json={"frontPhoto": _make_jpeg_b64()},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["valid"] is True


def test_consent_required_and_fail_closed_without_keys(consultant_env, monkeypatch):
    client, hdr_a, _, _ = consultant_env
    good = _make_jpeg_b64()
    res = client.post(
        "/api/v1/consultant/analyses",
        headers=hdr_a,
        json={"frontPhoto": good, "leftPhoto": good, "rightPhoto": good, "consentAccepted": False},
    )
    assert res.status_code == 400

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    res_503 = client.post(
        "/api/v1/consultant/analyses",
        headers=hdr_a,
        json={"frontPhoto": good, "leftPhoto": good, "rightPhoto": good, "consentAccepted": True},
    )
    assert res_503.status_code == 503


def test_full_10_step_journey_and_isolation(consultant_env):
    client, hdr_a, hdr_b, storage_root = consultant_env
    good = _make_jpeg_b64()

    # Step 1: Consent
    c_res = client.put(
        "/api/v1/consultant/profile/consent",
        headers=hdr_a,
        json={"photoProcessingConsent": True, "modelTrainingConsent": False, "retentionDays": 30},
    )
    assert c_res.status_code == 200
    assert c_res.json()["profile"]["modelTrainingConsent"] is False

    # Step 2–4: Analysis (stub only the external Gemini HTTP response boundary)
    mock_analysis = {
        "provider": "gemini",
        "model": "gemini-2.5-flash",
        "facial": {
            "primaryFaceShape": "oval",
            "secondaryCharacteristics": ["slightly angular jawline"],
            "isHybrid": True,
            "proportions": {"faceLength": "balanced", "faceWidth": "balanced", "foreheadWidth": "balanced", "cheekboneWidth": "prominent", "jawlineStructure": "angular", "chinProportions": "balanced"},
            "hairlineShape": "straight",
            "symmetryNotes": "Balanced left-right symmetry.",
            "confidenceScore": 0.84,
            "confidenceLevel": "high",
            "explanation": "Balanced oval proportions with subtle square jaw definition.",
            "uncertaintyNotes": "Side lighting slightly softens temple edge.",
        },
        "hair": {
            "hairType": "wavy",
            "density": "medium",
            "thickness": "medium",
            "volume": "medium",
            "naturalDirection": "forward-right crown growth",
            "existingLength": "short",
            "hairlineCharacteristics": "Even frontal edge.",
            "visibleRecessionNotes": "None clearly visible.",
            "confidenceScore": 0.79,
            "confidenceLevel": "high",
            "nonMedicalDisclaimer": "Visual styling observation only — not a medical diagnosis.",
        },
    }
    with patch(
        "app.services.hair_consultant.analysis_engine.HairConsultantAnalysisEngine.analyze_photos",
        new=AsyncMock(return_value=mock_analysis),
    ):
        a_res = client.post(
            "/api/v1/consultant/analyses",
            headers=hdr_a,
            json={"frontPhoto": good, "leftPhoto": good, "rightPhoto": good, "consentAccepted": True},
        )
    assert a_res.status_code == 200, a_res.text
    analysis_id = a_res.json()["facialAnalysis"]["id"]
    assert a_res.json()["facialAnalysis"]["isHybrid"] is True
    assert a_res.json()["hairAnalysis"]["hairType"] == "wavy"

    # Cross-user isolation check
    assert client.get(f"/api/v1/consultant/analyses/{analysis_id}", headers=hdr_b).status_code == 404

    # Step 5: Preferences
    p_res = client.put(
        f"/api/v1/consultant/analyses/{analysis_id}/preferences",
        headers=hdr_a,
        json={"preferredLength": "short", "appearance": "casual", "maintenance": "low", "stylingProducts": "occasional", "fadePreference": "low", "willingnessToExperiment": "moderate"},
    )
    assert p_res.status_code == 200

    # Step 6: Recommendations
    r_res = client.post(f"/api/v1/consultant/analyses/{analysis_id}/recommendations", headers=hdr_a)
    assert r_res.status_code == 200
    recs = r_res.json()["recommendations"]
    assert len(recs["topRecommendations"]) == 5
    assert len(recs["experimentalAlternatives"]) == 3
    assert len(recs["lessSuitable"]) >= 1
    top_style = recs["topRecommendations"][0]

    # Step 7–8: Virtual try-on with customisation (stub only external image bytes generation)
    with patch(
        "app.services.hair_consultant.image_engine.HairConsultantImageEngine.generate_preview_bytes",
        new=AsyncMock(return_value=(_make_png_bytes(), "image/png", "gemini", "gemini-2.5-flash-image")),
    ):
        prv_res = client.post(
            "/api/v1/consultant/previews",
            headers=hdr_a,
            json={
                "facialAnalysisId": analysis_id,
                "hairstyleId": top_style["hairstyleId"],
                "viewAngle": "front",
                "customisation": {
                    "fadeType": "low",
                    "hairLength": "recommended",
                    "frontVolume": "medium",
                    "hairTexture": "matte_textured",
                    "fringe": "textured_forward",
                    "sidePart": "none",
                    "hairDirection": "forward",
                    "beardCompatibility": "light_stubble",
                    "hairColor": "keep_natural",
                },
            },
        )
    assert prv_res.status_code == 200, prv_res.text
    preview_id = prv_res.json()["preview"]["id"]
    poll = client.get(f"/api/v1/consultant/previews/{preview_id}", headers=hdr_a)
    assert poll.status_code == 200
    assert poll.json()["preview"]["status"] == "completed"
    assert poll.json()["preview"]["previewImageUrl"].startswith("local-signed://")
    assert client.get(f"/api/v1/consultant/previews/{preview_id}", headers=hdr_b).status_code == 404

    # Step 9: Shortlist & Final selection
    s1 = client.post(
        "/api/v1/consultant/saved",
        headers=hdr_a,
        json={"facialAnalysisId": analysis_id, "hairstyleId": top_style["hairstyleId"], "hairstyleName": top_style["name"], "previewId": preview_id, "suitabilityScore": top_style["suitabilityScore"], "isFinalSelection": True},
    )
    assert s1.status_code == 200
    s2 = client.post(
        "/api/v1/consultant/saved",
        headers=hdr_a,
        json={"facialAnalysisId": analysis_id, "hairstyleId": recs["topRecommendations"][1]["hairstyleId"], "hairstyleName": recs["topRecommendations"][1]["name"], "isFinalSelection": True},
    )
    assert s2.status_code == 200
    saved_list = client.get("/api/v1/consultant/saved", headers=hdr_a).json()["savedHairstyles"]
    finals = [s for s in saved_list if s["isFinalSelection"]]
    assert len(finals) == 1 and finals[0]["id"] == s2.json()["savedHairstyle"]["id"]

    # Step 10: Barber Report & PDF download
    rep_res = client.post(
        "/api/v1/consultant/reports",
        headers=hdr_a,
        json={"facialAnalysisId": analysis_id, "hairstyleId": top_style["hairstyleId"], "previewId": preview_id},
    )
    assert rep_res.status_code == 200, rep_res.text
    rep = rep_res.json()["report"]
    pdf_res = client.get(f"/api/v1/consultant/reports/{rep['id']}/pdf", headers=hdr_a)
    assert pdf_res.status_code == 200
    assert pdf_res.headers["content-type"] == "application/pdf"
    assert pdf_res.content.startswith(b"%PDF-")

    shared_pdf = client.get(f"/api/v1/consultant/reports/shared/{rep['shareToken']}/pdf")
    assert shared_pdf.status_code == 200
    assert shared_pdf.content.startswith(b"%PDF-")

    # Privacy: delete all photos
    del_res = client.delete("/api/v1/consultant/privacy/photos", headers=hdr_a)
    assert del_res.status_code == 200
    assert del_res.json()["deletedObjects"] >= 4
    dash = client.get("/api/v1/consultant/dashboard", headers=hdr_a).json()
    assert dash["activeAnalysis"]["hasPhotos"] is False
