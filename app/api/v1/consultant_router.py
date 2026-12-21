"""Authenticated REST API router for RUVEXI AI Personal Hairstyle Consultant."""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
import secrets
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.v1.router import get_current_user_and_salon
from app.core.database import SessionLocal, get_db
from app.core.models import SalonModel, UserModel
from app.core.models_consultant import (
    AnalysisHistoryModel,
    BarberReportModel,
    ConsultantUserProfileModel,
    FacialAnalysisModel,
    GeneratedPreviewModel,
    HairAnalysisModel,
    HairstyleCatalogueModel,
    HairstyleCustomisationModel,
    HairstyleRecommendationModel,
    SavedHairstyleModel,
    UserPreferenceModel,
)
from app.services.hair_consultant.analysis_engine import HairConsultantAnalysisEngine
from app.services.hair_consultant.catalogue import seed_hairstyle_catalogue
from app.services.hair_consultant.config import ConsultantServiceError, ConsultantSettings
from app.services.hair_consultant.image_engine import HairConsultantImageEngine, IDENTITY_DISCLAIMER
from app.services.hair_consultant.pdf_report import build_barber_report_pdf
from app.services.hair_consultant.photo_validator import decode_base64_image, validate_photo_bytes
from app.services.hair_consultant.recommendation_engine import build_recommendations
from app.services.hair_consultant.storage import ConsultantStorageService

logger = logging.getLogger("ruvexi.consultant.api")

consultant_router = APIRouter(prefix="/api/v1/consultant", tags=["AI Hairstyle Consultant"])


def _handle_err(exc: ConsultantServiceError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


def _get_or_create_profile(db: Session, user: UserModel, salon: SalonModel) -> ConsultantUserProfileModel:
    profile = db.query(ConsultantUserProfileModel).filter(ConsultantUserProfileModel.user_id == user.id).first()
    if profile is None:
        settings = ConsultantSettings.from_env()
        profile = ConsultantUserProfileModel(
            user_id=user.id,
            salon_id=salon.id,
            photo_processing_consent=False,
            model_training_consent=False,
            retention_days=settings.default_retention_days,
        )
        db.add(profile)
        db.commit()
        db.refresh(profile)
    return profile


def _record_history(
    db: Session,
    *,
    user_id: str,
    salon_id: str,
    event_type: str,
    summary: str,
    facial_analysis_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> None:
    db.add(
        AnalysisHistoryModel(
            user_id=user_id,
            salon_id=salon_id,
            facial_analysis_id=facial_analysis_id,
            event_type=event_type,
            summary=summary[:255],
            metadata_json=json.dumps(metadata or {}),
        )
    )
    db.commit()


def _ensure_catalogue(db: Session) -> List[HairstyleCatalogueModel]:
    items = db.query(HairstyleCatalogueModel).filter(HairstyleCatalogueModel.is_active == True).all()  # noqa: E712
    if not items:
        seed_hairstyle_catalogue(db)
        items = db.query(HairstyleCatalogueModel).filter(HairstyleCatalogueModel.is_active == True).all()  # noqa: E712
    return items


def _owned_analysis(db: Session, analysis_id: str, user: UserModel, salon: SalonModel) -> FacialAnalysisModel:
    row = (
        db.query(FacialAnalysisModel)
        .filter(
            FacialAnalysisModel.id == analysis_id,
            FacialAnalysisModel.user_id == user.id,
            FacialAnalysisModel.salon_id == salon.id,
        )
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Facial analysis not found.")
    return row


def _attach_signed_preview_urls(preview: GeneratedPreviewModel, storage: ConsultantStorageService) -> Dict[str, Any]:
    data = preview.to_dict()
    data["originalImageUrl"] = storage.create_signed_url(preview.source_storage_path)
    data["previewImageUrl"] = storage.create_signed_url(preview.preview_storage_path) if preview.status == "completed" else None
    return data


def _attach_signed_analysis_urls(analysis: FacialAnalysisModel, storage: ConsultantStorageService) -> Dict[str, Any]:
    data = analysis.to_dict()
    if not analysis.photos_deleted_at:
        data["frontPhotoUrl"] = storage.create_signed_url(analysis.front_photo_path)
        data["leftPhotoUrl"] = storage.create_signed_url(analysis.left_photo_path)
        data["rightPhotoUrl"] = storage.create_signed_url(analysis.right_photo_path)
    else:
        data["frontPhotoUrl"] = None
        data["leftPhotoUrl"] = None
        data["rightPhotoUrl"] = None
    return data


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------
class ConsentUpdateRequest(BaseModel):
    photoProcessingConsent: bool
    modelTrainingConsent: bool = False
    retentionDays: int = Field(default=30, ge=1, le=365)


class ValidatePhotosRequest(BaseModel):
    frontPhoto: Optional[str] = None
    leftPhoto: Optional[str] = None
    rightPhoto: Optional[str] = None
    clientQuality: Optional[Dict[str, Any]] = None


class CreateAnalysisRequest(BaseModel):
    frontPhoto: str
    leftPhoto: str
    rightPhoto: str
    clientQuality: Optional[Dict[str, Any]] = None
    mediapipeMetrics: Optional[Dict[str, Any]] = None
    consentAccepted: bool = False


class PreferencesRequest(BaseModel):
    preferredLength: Optional[str] = None
    appearance: Optional[str] = None
    maintenance: Optional[str] = None
    stylingProducts: Optional[str] = None
    fadePreference: Optional[str] = None
    willingnessToExperiment: Optional[str] = None
    notes: str = ""


class CustomisationInput(BaseModel):
    fadeType: str = "default"
    hairLength: str = "recommended"
    frontVolume: str = "medium"
    hairTexture: str = "natural"
    fringe: str = "none"
    sidePart: str = "none"
    hairDirection: str = "natural"
    beardCompatibility: str = "keep_current"
    hairColor: str = "keep_natural"


class GeneratePreviewRequest(BaseModel):
    facialAnalysisId: str
    hairstyleId: str
    viewAngle: str = "front"
    customisation: CustomisationInput = Field(default_factory=CustomisationInput)


class SaveHairstyleRequest(BaseModel):
    facialAnalysisId: str
    hairstyleId: str
    hairstyleName: str
    previewId: Optional[str] = None
    customisationId: Optional[str] = None
    suitabilityScore: Optional[int] = None
    isFinalSelection: bool = False
    notes: str = ""


class PatchSavedHairstyleRequest(BaseModel):
    isFinalSelection: Optional[bool] = None
    notes: Optional[str] = None


class CreateBarberReportRequest(BaseModel):
    facialAnalysisId: str
    hairstyleId: str
    previewId: Optional[str] = None
    sidePreviewId: Optional[str] = None
    customisationId: Optional[str] = None


# ---------------------------------------------------------------------------
# Background Job Runner for Virtual Try-On
# ---------------------------------------------------------------------------
async def _execute_preview_generation(preview_id: str) -> None:
    db = SessionLocal()
    settings = ConsultantSettings.from_env()
    storage = ConsultantStorageService(settings)
    engine = HairConsultantImageEngine(settings)
    try:
        job = db.query(GeneratedPreviewModel).filter(GeneratedPreviewModel.id == preview_id).first()
        if not job:
            return
        job.status = "processing"
        db.commit()

        if not job.source_storage_path:
            raise ConsultantServiceError(400, "missing_source", "Original photo was deleted or unavailable.")

        style = db.query(HairstyleCatalogueModel).filter(HairstyleCatalogueModel.id == job.hairstyle_id).first()
        cust = (
            db.query(HairstyleCustomisationModel)
            .filter(HairstyleCustomisationModel.id == job.customisation_id)
            .first()
            if job.customisation_id
            else None
        )
        src_bytes = storage.download_bytes(job.source_storage_path)
        out_bytes, out_mime, provider, model_name = await engine.generate_preview_bytes(
            source_photo_bytes=src_bytes,
            source_mime="image/jpeg",
            hairstyle_name=style.name if style else job.hairstyle_name,
            hairstyle_description=style.description if style else job.hairstyle_name,
            tryon_haircut_id=(style.tryon_haircut_id or style.id) if style else job.hairstyle_id,
            view_angle=job.view_angle,
            customisation=cust.to_dict() if cust else {},
        )
        ext = "jpg" if "jpeg" in out_mime else "png"
        out_path = storage.build_object_path(job.salon_id, job.user_id, "previews", ext)
        storage.upload_bytes(out_path, out_bytes, out_mime)

        job.preview_storage_path = out_path
        job.provider = provider
        job.model = model_name
        job.status = "completed"
        job.error_message = None
        job.updated_at = datetime.utcnow()
        db.commit()
    except ConsultantServiceError as exc:
        logger.warning("Preview job %s failed: %s", preview_id, exc.message)
        job = db.query(GeneratedPreviewModel).filter(GeneratedPreviewModel.id == preview_id).first()
        if job:
            job.status = "failed"
            job.error_message = exc.message
            job.updated_at = datetime.utcnow()
            db.commit()
    except Exception as exc:
        logger.exception("Unexpected failure in preview job %s", preview_id)
        job = db.query(GeneratedPreviewModel).filter(GeneratedPreviewModel.id == preview_id).first()
        if job:
            job.status = "failed"
            job.error_message = f"Unexpected image generation error: {exc}"
            job.updated_at = datetime.utcnow()
            db.commit()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@consultant_router.get("/status")
def get_consultant_status(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    cat = _ensure_catalogue(db)
    settings = ConsultantSettings.from_env()
    return settings.to_status_dict(catalogue_count=len(cat))


@consultant_router.get("/catalogue")
def get_consultant_catalogue(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    items = _ensure_catalogue(db)
    return {"styles": [item.to_dict() for item in items]}


@consultant_router.put("/profile/consent")
def update_consent(
    req: ConsentUpdateRequest,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    profile = _get_or_create_profile(db, user, salon)
    profile.photo_processing_consent = bool(req.photoProcessingConsent)
    profile.model_training_consent = bool(req.modelTrainingConsent)
    profile.retention_days = int(req.retentionDays)
    if req.photoProcessingConsent:
        profile.consented_at = datetime.utcnow()
    profile.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(profile)
    _record_history(
        db,
        user_id=user.id,
        salon_id=salon.id,
        event_type="consent_updated",
        summary=f"Photo consent {'accepted' if req.photoProcessingConsent else 'withdrawn'} (retention {req.retentionDays}d)",
    )
    return {"profile": profile.to_dict()}


@consultant_router.get("/dashboard")
def get_consultant_dashboard(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    settings = ConsultantSettings.from_env()
    storage = ConsultantStorageService(settings)
    profile = _get_or_create_profile(db, user, salon)
    catalogue = _ensure_catalogue(db)

    analyses = (
        db.query(FacialAnalysisModel)
        .filter(FacialAnalysisModel.user_id == user.id, FacialAnalysisModel.salon_id == salon.id)
        .order_by(FacialAnalysisModel.created_at.desc())
        .limit(20)
        .all()
    )
    active = next((a for a in analyses if a.id == profile.active_analysis_id), analyses[0] if analyses else None)
    hair = (
        db.query(HairAnalysisModel)
        .filter(HairAnalysisModel.facial_analysis_id == active.id, HairAnalysisModel.user_id == user.id)
        .order_by(HairAnalysisModel.created_at.desc())
        .first()
        if active
        else None
    )
    prefs = (
        db.query(UserPreferenceModel)
        .filter(UserPreferenceModel.facial_analysis_id == active.id, UserPreferenceModel.user_id == user.id)
        .order_by(UserPreferenceModel.updated_at.desc())
        .first()
        if active
        else None
    )
    rec = (
        db.query(HairstyleRecommendationModel)
        .filter(HairstyleRecommendationModel.facial_analysis_id == active.id, HairstyleRecommendationModel.user_id == user.id)
        .order_by(HairstyleRecommendationModel.created_at.desc())
        .first()
        if active
        else None
    )
    previews = (
        db.query(GeneratedPreviewModel)
        .filter(GeneratedPreviewModel.user_id == user.id, GeneratedPreviewModel.salon_id == salon.id, GeneratedPreviewModel.status != "deleted")
        .order_by(GeneratedPreviewModel.created_at.desc())
        .limit(30)
        .all()
    )
    saved = (
        db.query(SavedHairstyleModel)
        .filter(SavedHairstyleModel.user_id == user.id, SavedHairstyleModel.salon_id == salon.id)
        .order_by(SavedHairstyleModel.is_final_selection.desc(), SavedHairstyleModel.created_at.desc())
        .all()
    )
    reports = (
        db.query(BarberReportModel)
        .filter(BarberReportModel.user_id == user.id, BarberReportModel.salon_id == salon.id)
        .order_by(BarberReportModel.created_at.desc())
        .limit(20)
        .all()
    )
    history = (
        db.query(AnalysisHistoryModel)
        .filter(AnalysisHistoryModel.user_id == user.id, AnalysisHistoryModel.salon_id == salon.id)
        .order_by(AnalysisHistoryModel.created_at.desc())
        .limit(30)
        .all()
    )

    return {
        "status": settings.to_status_dict(catalogue_count=len(catalogue)),
        "profile": profile.to_dict(),
        "activeAnalysis": _attach_signed_analysis_urls(active, storage) if active else None,
        "hairAnalysis": hair.to_dict() if hair else None,
        "preferences": prefs.to_dict() if prefs else None,
        "recommendations": rec.to_dict() if rec else None,
        "analyses": [_attach_signed_analysis_urls(a, storage) for a in analyses],
        "previews": [_attach_signed_preview_urls(p, storage) for p in previews],
        "savedHairstyles": [s.to_dict() for s in saved],
        "barberReports": [r.to_dict() for r in reports],
        "history": [h.to_dict() for h in history],
    }


@consultant_router.post("/photos/validate")
def validate_photos_endpoint(
    req: ValidatePhotosRequest,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
):
    settings = ConsultantSettings.from_env()
    reports: Dict[str, Any] = {}
    all_valid = True
    for angle, raw in (("front", req.frontPhoto), ("left", req.leftPhoto), ("right", req.rightPhoto)):
        if not raw:
            continue
        try:
            b, mime = decode_base64_image(raw, settings.max_photo_bytes)
            client_q = (req.clientQuality or {}).get(angle) if isinstance(req.clientQuality, dict) else None
            val = validate_photo_bytes(angle=angle, raw_bytes=b, mime_type=mime, settings=settings, client_quality=client_q)
            reports[angle] = val.to_report()
            if not val.valid:
                all_valid = False
        except ConsultantServiceError as exc:
            reports[angle] = {"angle": angle, "valid": False, "issues": [exc.message], "warnings": []}
            all_valid = False
    if not reports:
        raise HTTPException(status_code=400, detail="Provide at least one photograph to validate.")
    return {"valid": all_valid, "reports": reports}


@consultant_router.post("/analyses")
async def create_analysis(
    req: CreateAnalysisRequest,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    settings = ConsultantSettings.from_env()
    profile = _get_or_create_profile(db, user, salon)

    if req.consentAccepted and not profile.photo_processing_consent:
        profile.photo_processing_consent = True
        profile.consented_at = datetime.utcnow()
        db.commit()

    if not profile.photo_processing_consent:
        raise HTTPException(
            status_code=400,
            detail="Explicit privacy and photo-processing consent is required before uploading photographs.",
        )

    # Validate all three angles strictly before storage or AI calls
    validated: Dict[str, Any] = {}
    validation_reports: Dict[str, Any] = {}
    all_issues: List[str] = []
    for angle, raw in (("front", req.frontPhoto), ("left", req.leftPhoto), ("right", req.rightPhoto)):
        try:
            raw_bytes, mime = decode_base64_image(raw, settings.max_photo_bytes)
        except ConsultantServiceError as exc:
            raise _handle_err(exc) from exc
        client_q = (req.clientQuality or {}).get(angle) if isinstance(req.clientQuality, dict) else None
        res = validate_photo_bytes(angle=angle, raw_bytes=raw_bytes, mime_type=mime, settings=settings, client_quality=client_q)
        validated[angle] = res
        validation_reports[angle] = res.to_report()
        if not res.valid:
            all_issues.extend(res.issues)

    if all_issues:
        raise HTTPException(
            status_code=422,
            detail={"message": "One or more photographs did not pass quality validation.", "issues": all_issues, "reports": validation_reports},
        )

    storage = ConsultantStorageService(settings)
    if not settings.analysis_configured:
        raise HTTPException(status_code=503, detail="AI analysis provider (GEMINI_API_KEY) is not configured.")

    uploaded_paths: Dict[str, str] = {}
    try:
        for angle in ("front", "left", "right"):
            path = storage.build_object_path(salon.id, user.id, "uploads", "jpg")
            storage.upload_bytes(path, validated[angle].raw_bytes, "image/jpeg")
            uploaded_paths[angle] = path

        engine = HairConsultantAnalysisEngine(settings)
        analysis_out = await engine.analyze_photos(
            front_bytes=validated["front"].raw_bytes,
            left_bytes=validated["left"].raw_bytes,
            right_bytes=validated["right"].raw_bytes,
            mediapipe_metrics=req.mediapipeMetrics,
        )
    except ConsultantServiceError as exc:
        for p in uploaded_paths.values():
            storage.delete_object(p)
        raise _handle_err(exc) from exc

    facial = analysis_out["facial"]
    hair = analysis_out["hair"]

    fa = FacialAnalysisModel(
        user_id=user.id,
        salon_id=salon.id,
        status="completed",
        front_photo_path=uploaded_paths["front"],
        left_photo_path=uploaded_paths["left"],
        right_photo_path=uploaded_paths["right"],
        photo_validation_json=json.dumps(validation_reports),
        mediapipe_metrics_json=json.dumps(req.mediapipeMetrics or {}),
        primary_face_shape=facial["primaryFaceShape"],
        secondary_characteristics_json=json.dumps(facial["secondaryCharacteristics"]),
        is_hybrid=bool(facial["isHybrid"]),
        proportions_json=json.dumps(facial["proportions"]),
        hairline_shape=facial["hairlineShape"],
        symmetry_notes=facial["symmetryNotes"],
        confidence_score=float(facial["confidenceScore"]),
        confidence_level=facial["confidenceLevel"],
        explanation=facial["explanation"],
        uncertainty_notes=facial["uncertaintyNotes"],
        ai_provider=analysis_out["provider"],
        ai_model=analysis_out["model"],
    )
    db.add(fa)
    db.commit()
    db.refresh(fa)

    ha = HairAnalysisModel(
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        hair_type=hair["hairType"],
        density=hair["density"],
        thickness=hair["thickness"],
        volume=hair["volume"],
        natural_direction=hair["naturalDirection"],
        existing_length=hair["existingLength"],
        hairline_characteristics=hair["hairlineCharacteristics"],
        visible_recession_notes=hair["visibleRecessionNotes"],
        confidence_score=float(hair["confidenceScore"]),
        confidence_level=hair["confidenceLevel"],
        non_medical_disclaimer=hair["nonMedicalDisclaimer"],
        ai_provider=analysis_out["provider"],
        ai_model=analysis_out["model"],
    )
    db.add(ha)
    profile.active_analysis_id = fa.id
    profile.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(ha)

    _record_history(
        db,
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        event_type="analysis_completed",
        summary=f"Completed facial & hair analysis ({fa.primary_face_shape}, {ha.hair_type})",
    )
    return {
        "facialAnalysis": _attach_signed_analysis_urls(fa, storage),
        "hairAnalysis": ha.to_dict(),
    }


@consultant_router.get("/analyses")
def list_analyses(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    storage = ConsultantStorageService()
    rows = (
        db.query(FacialAnalysisModel)
        .filter(FacialAnalysisModel.user_id == user.id, FacialAnalysisModel.salon_id == salon.id)
        .order_by(FacialAnalysisModel.created_at.desc())
        .all()
    )
    return {"analyses": [_attach_signed_analysis_urls(r, storage) for r in rows]}


@consultant_router.get("/analyses/{analysis_id}")
def get_analysis_detail(
    analysis_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    storage = ConsultantStorageService()
    fa = _owned_analysis(db, analysis_id, user, salon)
    ha = db.query(HairAnalysisModel).filter(HairAnalysisModel.facial_analysis_id == fa.id, HairAnalysisModel.user_id == user.id).first()
    prefs = db.query(UserPreferenceModel).filter(UserPreferenceModel.facial_analysis_id == fa.id, UserPreferenceModel.user_id == user.id).order_by(UserPreferenceModel.updated_at.desc()).first()
    rec = db.query(HairstyleRecommendationModel).filter(HairstyleRecommendationModel.facial_analysis_id == fa.id, HairstyleRecommendationModel.user_id == user.id).order_by(HairstyleRecommendationModel.created_at.desc()).first()
    return {
        "facialAnalysis": _attach_signed_analysis_urls(fa, storage),
        "hairAnalysis": ha.to_dict() if ha else None,
        "preferences": prefs.to_dict() if prefs else None,
        "recommendations": rec.to_dict() if rec else None,
    }


@consultant_router.delete("/analyses/{analysis_id}")
def delete_analysis(
    analysis_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    storage = ConsultantStorageService()
    fa = _owned_analysis(db, analysis_id, user, salon)
    for p in (fa.front_photo_path, fa.left_photo_path, fa.right_photo_path):
        storage.delete_object(p)
    for prv in db.query(GeneratedPreviewModel).filter(GeneratedPreviewModel.facial_analysis_id == fa.id).all():
        storage.delete_object(prv.preview_storage_path)
    for rep in db.query(BarberReportModel).filter(BarberReportModel.facial_analysis_id == fa.id).all():
        storage.delete_object(rep.pdf_storage_path)
    profile = _get_or_create_profile(db, user, salon)
    if profile.active_analysis_id == fa.id:
        profile.active_analysis_id = None
    db.delete(fa)
    db.commit()
    return {"status": "deleted", "analysisId": analysis_id}


@consultant_router.put("/analyses/{analysis_id}/preferences")
def save_preferences(
    analysis_id: str,
    req: PreferencesRequest,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    fa = _owned_analysis(db, analysis_id, user, salon)
    pref = db.query(UserPreferenceModel).filter(UserPreferenceModel.facial_analysis_id == fa.id, UserPreferenceModel.user_id == user.id).first()
    if pref is None:
        pref = UserPreferenceModel(user_id=user.id, salon_id=salon.id, facial_analysis_id=fa.id)
        db.add(pref)
    pref.preferred_length = req.preferredLength
    pref.appearance = req.appearance
    pref.maintenance = req.maintenance
    pref.styling_products = req.stylingProducts
    pref.fade_preference = req.fadePreference
    pref.willingness_to_experiment = req.willingnessToExperiment
    pref.notes = (req.notes or "").strip()
    pref.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(pref)
    return {"preferences": pref.to_dict()}


@consultant_router.post("/analyses/{analysis_id}/recommendations")
def generate_consultant_recommendations(
    analysis_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    fa = _owned_analysis(db, analysis_id, user, salon)
    ha = db.query(HairAnalysisModel).filter(HairAnalysisModel.facial_analysis_id == fa.id, HairAnalysisModel.user_id == user.id).first()
    if not ha:
        raise HTTPException(status_code=404, detail="Hair analysis not found for this session.")
    pref = db.query(UserPreferenceModel).filter(UserPreferenceModel.facial_analysis_id == fa.id, UserPreferenceModel.user_id == user.id).order_by(UserPreferenceModel.updated_at.desc()).first()
    catalogue = [c.to_dict() for c in _ensure_catalogue(db)]

    ranked = build_recommendations(
        catalogue=catalogue,
        facial_profile=fa.to_dict(),
        hair_profile=ha.to_dict(),
        preferences=pref.to_dict() if pref else {},
    )
    rec = HairstyleRecommendationModel(
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        hair_analysis_id=ha.id,
        preference_id=pref.id if pref else None,
        top_recommendations_json=json.dumps(ranked["topRecommendations"]),
        experimental_alternatives_json=json.dumps(ranked["experimentalAlternatives"]),
        less_suitable_json=json.dumps(ranked["lessSuitable"]),
        engine_version=ranked["engineVersion"],
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)

    _record_history(
        db,
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        event_type="recommendations_generated",
        summary=f"Generated Top {len(ranked['topRecommendations'])} + {len(ranked['experimentalAlternatives'])} alternative hairstyles",
    )
    return {"recommendations": rec.to_dict()}


@consultant_router.post("/previews")
def create_tryon_preview(
    req: GeneratePreviewRequest,
    background_tasks: BackgroundTasks,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    settings = ConsultantSettings.from_env()
    if not settings.tryon_configured:
        raise HTTPException(status_code=503, detail=f"Virtual try-on provider ({settings.tryon_provider}) is not configured.")
    fa = _owned_analysis(db, req.facialAnalysisId, user, salon)
    if fa.photos_deleted_at:
        raise HTTPException(status_code=400, detail="Source photographs were deleted. Please upload new photos to generate previews.")

    angle = req.viewAngle if req.viewAngle in ("front", "left", "right") else "front"
    src_path = {"front": fa.front_photo_path, "left": fa.left_photo_path, "right": fa.right_photo_path}.get(angle)
    if not src_path:
        raise HTTPException(status_code=400, detail=f"No {angle} photograph stored for this analysis.")

    _ensure_catalogue(db)
    style = db.query(HairstyleCatalogueModel).filter(HairstyleCatalogueModel.id == req.hairstyleId).first()
    if not style:
        raise HTTPException(status_code=404, detail="Selected hairstyle not found in catalogue.")

    cust = HairstyleCustomisationModel(
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        hairstyle_id=style.id,
        fade_type=req.customisation.fadeType,
        hair_length=req.customisation.hairLength,
        front_volume=req.customisation.frontVolume,
        hair_texture=req.customisation.hairTexture,
        fringe=req.customisation.fringe,
        side_part=req.customisation.sidePart,
        hair_direction=req.customisation.hairDirection,
        beard_compatibility=req.customisation.beardCompatibility,
        hair_color=req.customisation.hairColor,
    )
    db.add(cust)
    db.commit()
    db.refresh(cust)

    preview = GeneratedPreviewModel(
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        hairstyle_id=style.id,
        hairstyle_name=style.name,
        customisation_id=cust.id,
        view_angle=angle,
        source_storage_path=src_path,
        provider=settings.tryon_provider,
        model=settings.image_model if settings.tryon_provider == "gemini" else "tryiton-v1",
        status="queued",
        identity_disclaimer=IDENTITY_DISCLAIMER,
    )
    db.add(preview)
    db.commit()
    db.refresh(preview)

    background_tasks.add_task(_execute_preview_generation, preview.id)
    _record_history(
        db,
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        event_type="tryon_requested",
        summary=f"Requested virtual try-on: {style.name} ({angle})",
    )
    storage = ConsultantStorageService(settings)
    return {"preview": _attach_signed_preview_urls(preview, storage), "customisation": cust.to_dict()}


@consultant_router.get("/previews/{preview_id}")
def get_preview_status(
    preview_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    row = (
        db.query(GeneratedPreviewModel)
        .filter(
            GeneratedPreviewModel.id == preview_id,
            GeneratedPreviewModel.user_id == user.id,
            GeneratedPreviewModel.salon_id == salon.id,
        )
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Generated preview not found.")
    return {"preview": _attach_signed_preview_urls(row, ConsultantStorageService())}


@consultant_router.delete("/previews/{preview_id}")
def delete_preview(
    preview_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    row = (
        db.query(GeneratedPreviewModel)
        .filter(
            GeneratedPreviewModel.id == preview_id,
            GeneratedPreviewModel.user_id == user.id,
            GeneratedPreviewModel.salon_id == salon.id,
        )
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Generated preview not found.")
    ConsultantStorageService().delete_object(row.preview_storage_path)
    row.preview_storage_path = None
    row.status = "deleted"
    db.commit()
    return {"status": "deleted", "previewId": preview_id}


@consultant_router.get("/saved")
def list_saved_hairstyles(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    rows = (
        db.query(SavedHairstyleModel)
        .filter(SavedHairstyleModel.user_id == user.id, SavedHairstyleModel.salon_id == salon.id)
        .order_by(SavedHairstyleModel.is_final_selection.desc(), SavedHairstyleModel.created_at.desc())
        .all()
    )
    return {"savedHairstyles": [r.to_dict() for r in rows]}


@consultant_router.post("/saved")
def save_hairstyle(
    req: SaveHairstyleRequest,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    fa = _owned_analysis(db, req.facialAnalysisId, user, salon)
    if req.isFinalSelection:
        db.query(SavedHairstyleModel).filter(
            SavedHairstyleModel.user_id == user.id,
            SavedHairstyleModel.facial_analysis_id == fa.id,
        ).update({"is_final_selection": False})
    row = SavedHairstyleModel(
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        hairstyle_id=req.hairstyleId,
        hairstyle_name=req.hairstyleName,
        preview_id=req.previewId,
        customisation_id=req.customisationId,
        suitability_score=req.suitabilityScore,
        is_final_selection=req.isFinalSelection,
        notes=(req.notes or "").strip(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"savedHairstyle": row.to_dict()}


@consultant_router.patch("/saved/{saved_id}")
def patch_saved_hairstyle(
    saved_id: str,
    req: PatchSavedHairstyleRequest,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    row = (
        db.query(SavedHairstyleModel)
        .filter(SavedHairstyleModel.id == saved_id, SavedHairstyleModel.user_id == user.id, SavedHairstyleModel.salon_id == salon.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Saved hairstyle not found.")
    if req.isFinalSelection is True:
        db.query(SavedHairstyleModel).filter(
            SavedHairstyleModel.user_id == user.id,
            SavedHairstyleModel.facial_analysis_id == row.facial_analysis_id,
        ).update({"is_final_selection": False})
        row.is_final_selection = True
    elif req.isFinalSelection is False:
        row.is_final_selection = False
    if req.notes is not None:
        row.notes = req.notes.strip()
    row.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(row)
    return {"savedHairstyle": row.to_dict()}


@consultant_router.delete("/saved/{saved_id}")
def delete_saved_hairstyle(
    saved_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    row = (
        db.query(SavedHairstyleModel)
        .filter(SavedHairstyleModel.id == saved_id, SavedHairstyleModel.user_id == user.id, SavedHairstyleModel.salon_id == salon.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Saved hairstyle not found.")
    db.delete(row)
    db.commit()
    return {"status": "deleted", "savedId": saved_id}


@consultant_router.post("/reports")
def create_barber_report(
    req: CreateBarberReportRequest,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    fa = _owned_analysis(db, req.facialAnalysisId, user, salon)
    _ensure_catalogue(db)
    style = db.query(HairstyleCatalogueModel).filter(HairstyleCatalogueModel.id == req.hairstyleId).first()
    if not style:
        raise HTTPException(status_code=404, detail="Hairstyle not found in catalogue.")
    style_dict = style.to_dict()

    rec = (
        db.query(HairstyleRecommendationModel)
        .filter(HairstyleRecommendationModel.facial_analysis_id == fa.id, HairstyleRecommendationModel.user_id == user.id)
        .order_by(HairstyleRecommendationModel.created_at.desc())
        .first()
    )
    rec_match = None
    if rec:
        rec_data = rec.to_dict()
        for bucket in (rec_data.get("topRecommendations") or [], rec_data.get("experimentalAlternatives") or [], rec_data.get("lessSuitable") or []):
            for item in bucket:
                if item.get("hairstyleId") == style.id:
                    rec_match = item
                    break

    cust = (
        db.query(HairstyleCustomisationModel)
        .filter(HairstyleCustomisationModel.id == req.customisationId, HairstyleCustomisationModel.user_id == user.id)
        .first()
        if req.customisationId
        else None
    )
    cust_dict = cust.to_dict() if cust else {}

    front_bytes: Optional[bytes] = None
    side_bytes: Optional[bytes] = None
    storage = ConsultantStorageService()
    front_prv = (
        db.query(GeneratedPreviewModel)
        .filter(GeneratedPreviewModel.id == req.previewId, GeneratedPreviewModel.user_id == user.id, GeneratedPreviewModel.status == "completed")
        .first()
        if req.previewId
        else None
    )
    if front_prv and front_prv.preview_storage_path:
        try:
            front_bytes = storage.download_bytes(front_prv.preview_storage_path)
        except ConsultantServiceError:
            front_bytes = None
    side_prv = (
        db.query(GeneratedPreviewModel)
        .filter(GeneratedPreviewModel.id == req.sidePreviewId, GeneratedPreviewModel.user_id == user.id, GeneratedPreviewModel.status == "completed")
        .first()
        if req.sidePreviewId
        else None
    )
    if side_prv and side_prv.preview_storage_path:
        try:
            side_bytes = storage.download_bytes(side_prv.preview_storage_path)
        except ConsultantServiceError:
            side_bytes = None

    fade_label = cust_dict.get("fadeType")
    if not fade_label or fade_label == "default":
        fade_label = (rec_match or {}).get("fadeRecommendation") or style_dict["defaultFade"]
    else:
        fade_label = str(fade_label).replace("_", " ").title()

    direction_label = cust_dict.get("hairDirection")
    if not direction_label or direction_label == "natural":
        direction_label = f"{cust_dict.get('hairTexture', 'Natural').replace('_', ' ').title()} texture · Follow natural crown growth"
    else:
        direction_label = f"{cust_dict.get('hairTexture', 'Natural').replace('_', ' ').title()} texture · {str(direction_label).replace('_', ' ').title()}"

    report_payload = {
        "hairstyleId": style.id,
        "hairstyleName": style.name,
        "suitabilityScore": (rec_match or {}).get("suitabilityScore"),
        "generatedAtLabel": datetime.utcnow().strftime("%d %b %Y"),
        "fadeType": fade_label,
        "recommendedTopLength": style_dict["topLengthRange"],
        "recommendedSideLength": style_dict["sideLengthRange"],
        "textureAndDirection": direction_label,
        "fringeInstructions": (
            f"Requested fringe: {str(cust_dict.get('fringe')).replace('_', ' ').title()}. {style_dict['fringeNotes']}"
            if cust_dict.get("fringe") and cust_dict.get("fringe") != "none"
            else style_dict["fringeNotes"]
        ),
        "beardCompatibility": (
            f"{str(cust_dict.get('beardCompatibility')).replace('_', ' ').title()} · {style_dict['beardCompatibility']}"
            if cust_dict.get("beardCompatibility") and cust_dict.get("beardCompatibility") != "keep_current"
            else style_dict["beardCompatibility"]
        ),
        "barberCuttingInstructions": style_dict["barberCuttingNotes"],
        "dailyStylingInstructions": style_dict["stylingInstructions"],
        "suggestedProducts": style_dict["recommendedProducts"],
        "maintenanceNotes": f"Maintenance level: {style_dict['maintenanceLevel'].title()} (~{style_dict['stylingTimeMinutes']} min daily styling). Refresh sides every 2–4 weeks depending on growth.",
        "hasFrontReference": bool(front_bytes),
        "hasSideReference": bool(side_bytes),
        "hasBackReference": False,
        "measurementsDisclaimer": (
            "Recommended specifications only — lengths are approximate styling ranges, not exact measured dimensions. "
            "Your barber should adapt guard numbers and scissor lengths to your head contour, hair density, and crown growth. "
            "AI-generated preview images are illustrative only."
        ),
    }

    pdf_bytes = build_barber_report_pdf(report=report_payload, front_preview_bytes=front_bytes, side_preview_bytes=side_bytes)
    pdf_path: Optional[str] = None
    try:
        candidate_path = storage.build_object_path(salon.id, user.id, "reports", "pdf")
        pdf_path = storage.upload_bytes(candidate_path, pdf_bytes, "application/pdf")
    except ConsultantServiceError:
        pdf_path = None

    row = BarberReportModel(
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        hairstyle_id=style.id,
        hairstyle_name=style.name,
        preview_id=front_prv.id if front_prv else None,
        customisation_id=cust.id if cust else None,
        share_token=secrets.token_urlsafe(24),
        report_json=json.dumps(report_payload),
        pdf_storage_path=pdf_path,
    )
    db.add(row)
    db.commit()
    db.refresh(row)

    _record_history(
        db,
        user_id=user.id,
        salon_id=salon.id,
        facial_analysis_id=fa.id,
        event_type="barber_report_created",
        summary=f"Created barber-ready report for {style.name}",
    )
    return {"report": row.to_dict()}


@consultant_router.get("/reports")
def list_barber_reports(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    rows = (
        db.query(BarberReportModel)
        .filter(BarberReportModel.user_id == user.id, BarberReportModel.salon_id == salon.id)
        .order_by(BarberReportModel.created_at.desc())
        .all()
    )
    return {"reports": [r.to_dict() for r in rows]}


@consultant_router.get("/reports/{report_id}")
def get_barber_report(
    report_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    row = (
        db.query(BarberReportModel)
        .filter(BarberReportModel.id == report_id, BarberReportModel.user_id == user.id, BarberReportModel.salon_id == salon.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Barber report not found.")
    data = row.to_dict()
    if row.preview_id:
        prv = db.query(GeneratedPreviewModel).filter(GeneratedPreviewModel.id == row.preview_id, GeneratedPreviewModel.user_id == user.id).first()
        if prv:
            data["frontPreviewUrl"] = ConsultantStorageService().create_signed_url(prv.preview_storage_path)
    return {"report": data}


def _render_report_pdf_bytes(row: BarberReportModel, db: Session) -> bytes:
    storage = ConsultantStorageService()
    if row.pdf_storage_path:
        try:
            return storage.download_bytes(row.pdf_storage_path)
        except ConsultantServiceError:
            pass
    front_bytes: Optional[bytes] = None
    if row.preview_id:
        prv = db.query(GeneratedPreviewModel).filter(GeneratedPreviewModel.id == row.preview_id).first()
        if prv and prv.preview_storage_path:
            try:
                front_bytes = storage.download_bytes(prv.preview_storage_path)
            except ConsultantServiceError:
                front_bytes = None
    return build_barber_report_pdf(report=json.loads(row.report_json or "{}"), front_preview_bytes=front_bytes)


@consultant_router.get("/reports/{report_id}/pdf")
def download_barber_report_pdf(
    report_id: str,
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    row = (
        db.query(BarberReportModel)
        .filter(BarberReportModel.id == report_id, BarberReportModel.user_id == user.id, BarberReportModel.salon_id == salon.id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=404, detail="Barber report not found.")
    pdf_bytes = _render_report_pdf_bytes(row, db)
    filename = f"barber-report-{row.hairstyle_id}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@consultant_router.get("/reports/shared/{share_token}")
def get_shared_barber_report(share_token: str, db: Session = Depends(get_db)):
    row = db.query(BarberReportModel).filter(BarberReportModel.share_token == share_token).first()
    if not row:
        raise HTTPException(status_code=404, detail="Shared barber report not found.")
    return {
        "report": {
            "id": row.id,
            "hairstyleName": row.hairstyle_name,
            "report": json.loads(row.report_json or "{}"),
            "createdAt": row.created_at.isoformat() if row.created_at else None,
        }
    }


@consultant_router.get("/reports/shared/{share_token}/pdf")
def download_shared_barber_report_pdf(share_token: str, db: Session = Depends(get_db)):
    row = db.query(BarberReportModel).filter(BarberReportModel.share_token == share_token).first()
    if not row:
        raise HTTPException(status_code=404, detail="Shared barber report not found.")
    pdf_bytes = _render_report_pdf_bytes(row, db)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="barber-report-{row.hairstyle_id}.pdf"'},
    )


@consultant_router.delete("/privacy/photos")
def delete_all_user_photos(
    context: tuple[UserModel, SalonModel] = Depends(get_current_user_and_salon),
    db: Session = Depends(get_db),
):
    user, salon = context
    storage = ConsultantStorageService()
    deleted_objects = 0
    for fa in db.query(FacialAnalysisModel).filter(FacialAnalysisModel.user_id == user.id, FacialAnalysisModel.salon_id == salon.id).all():
        for p in (fa.front_photo_path, fa.left_photo_path, fa.right_photo_path):
            if p and storage.delete_object(p):
                deleted_objects += 1
        fa.front_photo_path = None
        fa.left_photo_path = None
        fa.right_photo_path = None
        fa.photos_deleted_at = datetime.utcnow()
    for prv in db.query(GeneratedPreviewModel).filter(GeneratedPreviewModel.user_id == user.id, GeneratedPreviewModel.salon_id == salon.id).all():
        if prv.preview_storage_path and storage.delete_object(prv.preview_storage_path):
            deleted_objects += 1
        prv.preview_storage_path = None
        prv.source_storage_path = None
        prv.status = "deleted"
    db.commit()
    _record_history(
        db,
        user_id=user.id,
        salon_id=salon.id,
        event_type="photos_deleted",
        summary=f"User deleted all stored photographs & previews ({deleted_objects} objects)",
    )
    return {"status": "deleted", "deletedObjects": deleted_objects}
