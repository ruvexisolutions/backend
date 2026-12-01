"""Pydantic schemas for RUVEXI AI Style Studio."""

from typing import List, Literal, Optional
from pydantic import BaseModel, Field


FaceShapeLiteral = Literal["oval", "round", "square", "heart", "oblong", "diamond"]
HairLengthLiteral = Literal["short", "medium", "long", "no_preference"]
StyleVibeLiteral = Literal["classic", "modern", "professional", "casual", "trendy", "low_maintenance"]
MaintenanceLiteral = Literal["low", "medium", "high"]
OutputFormatLiteral = Literal["png", "jpeg"]


class SessionCreateRequest(BaseModel):
    consent_accepted: bool = False


class SessionCreateResponse(BaseModel):
    session_token: str
    expires_in_seconds: int
    max_tryons_per_session: int
    retention_notice: str


class FaceMetricsInput(BaseModel):
    face_length_to_width: float = Field(..., gt=0.5, lt=3.0)
    jaw_to_cheekbone_ratio: float = Field(..., gt=0.3, lt=1.5)
    forehead_to_cheekbone_ratio: float = Field(..., gt=0.3, lt=1.5)


class RecommendationRequest(BaseModel):
    face_shape: Optional[FaceShapeLiteral] = None
    face_metrics: Optional[FaceMetricsInput] = None
    preferred_length: Optional[HairLengthLiteral] = "no_preference"
    preferred_style: Optional[StyleVibeLiteral] = None
    maintenance: Optional[MaintenanceLiteral] = None
    hair_color: Optional[str] = Field(default=None, max_length=60)
    category_filter: Optional[str] = Field(default=None, max_length=60)
    limit: int = Field(default=6, ge=1, le=24)


class StyleRecommendationItem(BaseModel):
    id: str
    name: str
    category: str
    description: str
    why_it_suits: str
    maintenance_level: MaintenanceLiteral
    recommended_length: Literal["short", "medium", "long"]
    styles: List[str]
    suggested_color: Optional[str] = None
    tryon_available: bool


class RecommendationResponse(BaseModel):
    estimated_face_shape: FaceShapeLiteral
    face_shape_is_estimate: bool = True
    recommendations: List[StyleRecommendationItem]
    total_matches: int
    disclaimer: str


class TryOnSubmitRequest(BaseModel):
    haircut_id: str = Field(..., min_length=2, max_length=64)
    face_image_base64: str = Field(..., min_length=32)
    hair_color: Optional[str] = Field(default=None, max_length=80)
    output_format: OutputFormatLiteral = "png"
    session_token: Optional[str] = Field(default=None, max_length=256)
    consent_accepted: bool = False


class TryOnSubmitResponse(BaseModel):
    job_id: str
    status: Literal["pending", "processing", "completed", "failed"]
    haircut_id: str
    haircut_name: str
    hair_color: Optional[str] = None
    disclaimer: str
    retention_notice: str


class TryOnStatusResponse(BaseModel):
    job_id: str
    status: Literal["pending", "processing", "completed", "failed"]
    haircut_id: Optional[str] = None
    haircut_name: Optional[str] = None
    result_image_url: Optional[str] = None
    error_message: Optional[str] = None
    disclaimer: str
