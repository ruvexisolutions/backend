"""Relational SQLAlchemy models for AI Personal Hairstyle Consultant."""

import json
import uuid
from datetime import datetime
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)

from .database import Base


def _json_load(raw: str | None, fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


class ConsultantUserProfileModel(Base):
    """Per-user consent, photo retention policy, and active profile pointer."""

    __tablename__ = "user_profiles"
    __table_args__ = (
        Index("ix_user_profiles_user_salon", "user_id", "salon_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"upr_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    photo_processing_consent = Column(Boolean, nullable=False, default=False)
    consent_version = Column(String(32), nullable=False, default="v1.0")
    consented_at = Column(DateTime, nullable=True)
    model_training_consent = Column(Boolean, nullable=False, default=False)
    retention_days = Column(Integer, nullable=False, default=30)
    active_analysis_id = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "photoProcessingConsent": bool(self.photo_processing_consent),
            "consentVersion": self.consent_version,
            "consentedAt": self.consented_at.isoformat() if self.consented_at else None,
            "modelTrainingConsent": bool(self.model_training_consent),
            "retentionDays": int(self.retention_days or 30),
            "activeAnalysisId": self.active_analysis_id,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class FacialAnalysisModel(Base):
    """Structured facial geometry, hybrid face-shape, and private photo references."""

    __tablename__ = "facial_analyses"
    __table_args__ = (
        Index("ix_facial_analyses_user_created", "user_id", "created_at"),
        Index("ix_facial_analyses_salon_user", "salon_id", "user_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"fan_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(32), nullable=False, default="completed")
    front_photo_path = Column(Text, nullable=True)
    left_photo_path = Column(Text, nullable=True)
    right_photo_path = Column(Text, nullable=True)
    photos_deleted_at = Column(DateTime, nullable=True)
    photo_validation_json = Column(Text, nullable=False, default="{}")
    mediapipe_metrics_json = Column(Text, nullable=False, default="{}")
    primary_face_shape = Column(String(64), nullable=False, default="uncertain")
    secondary_characteristics_json = Column(Text, nullable=False, default="[]")
    is_hybrid = Column(Boolean, nullable=False, default=False)
    proportions_json = Column(Text, nullable=False, default="{}")
    hairline_shape = Column(String(64), nullable=False, default="")
    symmetry_notes = Column(Text, nullable=False, default="")
    confidence_score = Column(Float, nullable=False, default=0.0)
    confidence_level = Column(String(32), nullable=False, default="low")
    explanation = Column(Text, nullable=False, default="")
    uncertainty_notes = Column(Text, nullable=False, default="")
    ai_provider = Column(String(64), nullable=False, default="")
    ai_model = Column(String(128), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "status": self.status,
            "hasPhotos": bool(self.front_photo_path and not self.photos_deleted_at),
            "frontPhotoPath": None if self.photos_deleted_at else self.front_photo_path,
            "leftPhotoPath": None if self.photos_deleted_at else self.left_photo_path,
            "rightPhotoPath": None if self.photos_deleted_at else self.right_photo_path,
            "photosDeletedAt": self.photos_deleted_at.isoformat() if self.photos_deleted_at else None,
            "photoValidation": _json_load(self.photo_validation_json, {}),
            "mediapipeMetrics": _json_load(self.mediapipe_metrics_json, {}),
            "primaryFaceShape": self.primary_face_shape,
            "secondaryCharacteristics": _json_load(self.secondary_characteristics_json, []),
            "isHybrid": bool(self.is_hybrid),
            "proportions": _json_load(self.proportions_json, {}),
            "hairlineShape": self.hairline_shape,
            "symmetryNotes": self.symmetry_notes,
            "confidenceScore": round(float(self.confidence_score or 0.0), 2),
            "confidenceLevel": self.confidence_level,
            "explanation": self.explanation,
            "uncertaintyNotes": self.uncertainty_notes,
            "aiProvider": self.ai_provider,
            "aiModel": self.ai_model,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class HairAnalysisModel(Base):
    """Non-medical visual hair characteristics derived from uploaded photographs."""

    __tablename__ = "hair_analyses"
    __table_args__ = (
        Index("ix_hair_analyses_user_created", "user_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"han_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    facial_analysis_id = Column(String(64), ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False, index=True)
    hair_type = Column(String(32), nullable=False, default="uncertain")
    density = Column(String(32), nullable=False, default="uncertain")
    thickness = Column(String(32), nullable=False, default="uncertain")
    volume = Column(String(32), nullable=False, default="uncertain")
    natural_direction = Column(String(128), nullable=False, default="")
    existing_length = Column(String(64), nullable=False, default="")
    hairline_characteristics = Column(Text, nullable=False, default="")
    visible_recession_notes = Column(Text, nullable=False, default="")
    confidence_score = Column(Float, nullable=False, default=0.0)
    confidence_level = Column(String(32), nullable=False, default="low")
    non_medical_disclaimer = Column(
        Text,
        nullable=False,
        default="Visual styling observation only — not a medical diagnosis or assessment of hair-loss conditions.",
    )
    ai_provider = Column(String(64), nullable=False, default="")
    ai_model = Column(String(128), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "facialAnalysisId": self.facial_analysis_id,
            "hairType": self.hair_type,
            "density": self.density,
            "thickness": self.thickness,
            "volume": self.volume,
            "naturalDirection": self.natural_direction,
            "existingLength": self.existing_length,
            "hairlineCharacteristics": self.hairline_characteristics,
            "visibleRecessionNotes": self.visible_recession_notes,
            "confidenceScore": round(float(self.confidence_score or 0.0), 2),
            "confidenceLevel": self.confidence_level,
            "nonMedicalDisclaimer": self.non_medical_disclaimer,
            "aiProvider": self.ai_provider,
            "aiModel": self.ai_model,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class UserPreferenceModel(Base):
    """User grooming preferences tied to an analysis session."""

    __tablename__ = "user_preferences"
    __table_args__ = (
        Index("ix_user_preferences_user_analysis", "user_id", "facial_analysis_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"prf_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    facial_analysis_id = Column(String(64), ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False, index=True)
    preferred_length = Column(String(32), nullable=True)
    appearance = Column(String(32), nullable=True)
    maintenance = Column(String(32), nullable=True)
    styling_products = Column(String(32), nullable=True)
    fade_preference = Column(String(32), nullable=True)
    willingness_to_experiment = Column(String(32), nullable=True)
    notes = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "facialAnalysisId": self.facial_analysis_id,
            "preferredLength": self.preferred_length,
            "appearance": self.appearance,
            "maintenance": self.maintenance,
            "stylingProducts": self.styling_products,
            "fadePreference": self.fade_preference,
            "willingnessToExperiment": self.willingness_to_experiment,
            "notes": self.notes,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class HairstyleCatalogueModel(Base):
    """Curated hairstyle metadata used by the deterministic recommendation engine."""

    __tablename__ = "hairstyle_catalogue"

    id = Column(String(64), primary_key=True)
    name = Column(String(128), nullable=False)
    category = Column(String(64), nullable=False, index=True)
    length_class = Column(String(32), nullable=False, index=True)
    description = Column(Text, nullable=False, default="")
    suitable_face_shapes_json = Column(Text, nullable=False, default="[]")
    compatible_hair_types_json = Column(Text, nullable=False, default="[]")
    compatible_densities_json = Column(Text, nullable=False, default="[]")
    appearances_json = Column(Text, nullable=False, default="[]")
    maintenance_level = Column(String(32), nullable=False, default="medium")
    styling_product_level = Column(String(32), nullable=False, default="occasional")
    styling_time_minutes = Column(Integer, nullable=False, default=10)
    top_length_range = Column(String(64), nullable=False, default="")
    side_length_range = Column(String(64), nullable=False, default="")
    fade_options_json = Column(Text, nullable=False, default="[]")
    default_fade = Column(String(64), nullable=False, default="")
    recommended_products_json = Column(Text, nullable=False, default="[]")
    styling_instructions_json = Column(Text, nullable=False, default="[]")
    barber_cutting_notes_json = Column(Text, nullable=False, default="[]")
    fringe_notes = Column(Text, nullable=False, default="")
    beard_compatibility = Column(String(128), nullable=False, default="")
    recession_friendly = Column(Boolean, nullable=False, default=False)
    experimental_level = Column(String(32), nullable=False, default="conservative")
    less_suitable_notes_json = Column(Text, nullable=False, default="{}")
    tryon_haircut_id = Column(String(64), nullable=False, default="")
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "lengthClass": self.length_class,
            "description": self.description,
            "suitableFaceShapes": _json_load(self.suitable_face_shapes_json, []),
            "compatibleHairTypes": _json_load(self.compatible_hair_types_json, []),
            "compatibleDensities": _json_load(self.compatible_densities_json, []),
            "appearances": _json_load(self.appearances_json, []),
            "maintenanceLevel": self.maintenance_level,
            "stylingProductLevel": self.styling_product_level,
            "stylingTimeMinutes": int(self.styling_time_minutes or 10),
            "topLengthRange": self.top_length_range,
            "sideLengthRange": self.side_length_range,
            "fadeOptions": _json_load(self.fade_options_json, []),
            "defaultFade": self.default_fade,
            "recommendedProducts": _json_load(self.recommended_products_json, []),
            "stylingInstructions": _json_load(self.styling_instructions_json, []),
            "barberCuttingNotes": _json_load(self.barber_cutting_notes_json, []),
            "fringeNotes": self.fringe_notes,
            "beardCompatibility": self.beard_compatibility,
            "recessionFriendly": bool(self.recession_friendly),
            "experimentalLevel": self.experimental_level,
            "lessSuitableNotes": _json_load(self.less_suitable_notes_json, {}),
            "tryonHaircutId": self.tryon_haircut_id or self.id,
            "isActive": bool(self.is_active),
        }


class HairstyleRecommendationModel(Base):
    """Persisted ranked recommendation snapshot for an analysis + preference set."""

    __tablename__ = "hairstyle_recommendations"
    __table_args__ = (
        Index("ix_hairstyle_recs_user_analysis", "user_id", "facial_analysis_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"rec_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    facial_analysis_id = Column(String(64), ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False, index=True)
    hair_analysis_id = Column(String(64), ForeignKey("hair_analyses.id", ondelete="CASCADE"), nullable=False)
    preference_id = Column(String(64), ForeignKey("user_preferences.id", ondelete="SET NULL"), nullable=True)
    top_recommendations_json = Column(Text, nullable=False, default="[]")
    experimental_alternatives_json = Column(Text, nullable=False, default="[]")
    less_suitable_json = Column(Text, nullable=False, default="[]")
    engine_version = Column(String(32), nullable=False, default="v1.0")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "facialAnalysisId": self.facial_analysis_id,
            "hairAnalysisId": self.hair_analysis_id,
            "preferenceId": self.preference_id,
            "topRecommendations": _json_load(self.top_recommendations_json, []),
            "experimentalAlternatives": _json_load(self.experimental_alternatives_json, []),
            "lessSuitable": _json_load(self.less_suitable_json, []),
            "engineVersion": self.engine_version,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class HairstyleCustomisationModel(Base):
    """Per-try-on customisation parameters (fade, volume, texture, fringe, beard, etc.)."""

    __tablename__ = "hairstyle_customisations"
    __table_args__ = (
        Index("ix_hairstyle_custom_user_style", "user_id", "hairstyle_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"cst_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    facial_analysis_id = Column(String(64), ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False, index=True)
    hairstyle_id = Column(String(64), nullable=False)
    fade_type = Column(String(32), nullable=False, default="default")
    hair_length = Column(String(32), nullable=False, default="recommended")
    front_volume = Column(String(32), nullable=False, default="medium")
    hair_texture = Column(String(32), nullable=False, default="natural")
    fringe = Column(String(32), nullable=False, default="none")
    side_part = Column(String(32), nullable=False, default="none")
    hair_direction = Column(String(64), nullable=False, default="natural")
    beard_compatibility = Column(String(64), nullable=False, default="keep_current")
    hair_color = Column(String(64), nullable=False, default="keep_natural")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "facialAnalysisId": self.facial_analysis_id,
            "hairstyleId": self.hairstyle_id,
            "fadeType": self.fade_type,
            "hairLength": self.hair_length,
            "frontVolume": self.front_volume,
            "hairTexture": self.hair_texture,
            "fringe": self.fringe,
            "sidePart": self.side_part,
            "hairDirection": self.hair_direction,
            "beardCompatibility": self.beard_compatibility,
            "hairColor": self.hair_color,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }


class GeneratedPreviewModel(Base):
    """Background virtual try-on job state and private storage references."""

    __tablename__ = "generated_previews"
    __table_args__ = (
        Index("ix_generated_previews_user_created", "user_id", "created_at"),
        Index("ix_generated_previews_analysis", "facial_analysis_id", "status"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"prv_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    facial_analysis_id = Column(String(64), ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False, index=True)
    hairstyle_id = Column(String(64), nullable=False)
    hairstyle_name = Column(String(128), nullable=False)
    customisation_id = Column(String(64), ForeignKey("hairstyle_customisations.id", ondelete="SET NULL"), nullable=True)
    view_angle = Column(String(16), nullable=False, default="front")
    source_storage_path = Column(Text, nullable=True)
    preview_storage_path = Column(Text, nullable=True)
    provider = Column(String(64), nullable=False, default="gemini")
    model = Column(String(128), nullable=False, default="")
    status = Column(String(32), nullable=False, default="queued")  # queued | processing | completed | failed | deleted
    error_message = Column(Text, nullable=True)
    identity_disclaimer = Column(
        Text,
        nullable=False,
        default="AI-generated preview is illustrative only and may differ slightly from an actual haircut outcome.",
    )
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "facialAnalysisId": self.facial_analysis_id,
            "hairstyleId": self.hairstyle_id,
            "hairstyleName": self.hairstyle_name,
            "customisationId": self.customisation_id,
            "viewAngle": self.view_angle,
            "provider": self.provider,
            "model": self.model,
            "status": self.status,
            "errorMessage": self.error_message,
            "identityDisclaimer": self.identity_disclaimer,
            "hasImage": bool(self.preview_storage_path and self.status == "completed"),
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class SavedHairstyleModel(Base):
    """Shortlisted favourite hairstyles and the user's final chosen look."""

    __tablename__ = "saved_hairstyles"
    __table_args__ = (
        Index("ix_saved_hairstyles_user_analysis", "user_id", "facial_analysis_id"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"svd_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    facial_analysis_id = Column(String(64), ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False, index=True)
    hairstyle_id = Column(String(64), nullable=False)
    hairstyle_name = Column(String(128), nullable=False)
    preview_id = Column(String(64), ForeignKey("generated_previews.id", ondelete="SET NULL"), nullable=True)
    customisation_id = Column(String(64), ForeignKey("hairstyle_customisations.id", ondelete="SET NULL"), nullable=True)
    suitability_score = Column(Integer, nullable=True)
    is_final_selection = Column(Boolean, nullable=False, default=False)
    notes = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "facialAnalysisId": self.facial_analysis_id,
            "hairstyleId": self.hairstyle_id,
            "hairstyleName": self.hairstyle_name,
            "previewId": self.preview_id,
            "customisationId": self.customisation_id,
            "suitabilityScore": self.suitability_score,
            "isFinalSelection": bool(self.is_final_selection),
            "notes": self.notes,
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class BarberReportModel(Base):
    """Professional barber-ready haircut specification report and private PDF pointer."""

    __tablename__ = "barber_reports"
    __table_args__ = (
        Index("ix_barber_reports_user_created", "user_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"brp_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    facial_analysis_id = Column(String(64), ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=False, index=True)
    hairstyle_id = Column(String(64), nullable=False)
    hairstyle_name = Column(String(128), nullable=False)
    preview_id = Column(String(64), ForeignKey("generated_previews.id", ondelete="SET NULL"), nullable=True)
    customisation_id = Column(String(64), ForeignKey("hairstyle_customisations.id", ondelete="SET NULL"), nullable=True)
    share_token = Column(String(64), nullable=False, unique=True, index=True)
    report_json = Column(Text, nullable=False, default="{}")
    pdf_storage_path = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "facialAnalysisId": self.facial_analysis_id,
            "hairstyleId": self.hairstyle_id,
            "hairstyleName": self.hairstyle_name,
            "previewId": self.preview_id,
            "customisationId": self.customisation_id,
            "shareToken": self.share_token,
            "report": _json_load(self.report_json, {}),
            "hasPdf": bool(self.pdf_storage_path),
            "createdAt": self.created_at.isoformat() if self.created_at else None,
            "updatedAt": self.updated_at.isoformat() if self.updated_at else None,
        }


class AnalysisHistoryModel(Base):
    """Immutable timeline of consultation milestones per user."""

    __tablename__ = "analysis_history"
    __table_args__ = (
        Index("ix_analysis_history_user_created", "user_id", "created_at"),
    )

    id = Column(String(64), primary_key=True, default=lambda: f"hst_{uuid.uuid4().hex[:14]}")
    user_id = Column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    salon_id = Column(String(64), ForeignKey("salons.id", ondelete="CASCADE"), nullable=False, index=True)
    facial_analysis_id = Column(String(64), ForeignKey("facial_analyses.id", ondelete="CASCADE"), nullable=True, index=True)
    event_type = Column(String(64), nullable=False)
    summary = Column(String(255), nullable=False, default="")
    metadata_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "userId": self.user_id,
            "salonId": self.salon_id,
            "facialAnalysisId": self.facial_analysis_id,
            "eventType": self.event_type,
            "summary": self.summary,
            "metadata": _json_load(self.metadata_json, {}),
            "createdAt": self.created_at.isoformat() if self.created_at else None,
        }
