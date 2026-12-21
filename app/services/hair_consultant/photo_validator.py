"""Automatic photo-quality validator for front, left, and right consultant uploads."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageOps

from .config import ConsultantServiceError, ConsultantSettings


@dataclass
class ValidatedPhoto:
    angle: str
    raw_bytes: bytes
    mime_type: str
    width: int
    height: int
    brightness: float
    sharpness: float
    issues: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return len(self.issues) == 0

    def to_report(self) -> Dict[str, Any]:
        return {
            "angle": self.angle,
            "valid": self.valid,
            "width": self.width,
            "height": self.height,
            "mimeType": self.mime_type,
            "brightness": round(self.brightness, 1),
            "sharpness": round(self.sharpness, 1),
            "issues": self.issues,
            "warnings": self.warnings,
        }


def decode_base64_image(raw_input: str, max_bytes: int) -> Tuple[bytes, str]:
    text = (raw_input or "").strip()
    if not text:
        raise ConsultantServiceError(400, "empty_photo", "Photograph data is empty.")
    if text.lower().startswith(("http://", "https://", "file://")):
        raise ConsultantServiceError(400, "external_url_forbidden", "External image URLs are not allowed. Upload or capture photos directly.")

    declared_mime: Optional[str] = None
    b64_payload = text
    if text.startswith("data:"):
        if ";base64," not in text:
            raise ConsultantServiceError(400, "invalid_data_url", "Invalid base64 image data URL.")
        header, b64_payload = text.split(";base64,", 1)
        declared_mime = header[5:].strip().lower()
        if declared_mime not in ("image/jpeg", "image/jpg", "image/png", "image/webp"):
            raise ConsultantServiceError(400, "unsupported_mime", "Only JPEG, PNG, and WebP photographs are supported.")

    try:
        raw = base64.b64decode(b64_payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ConsultantServiceError(400, "invalid_base64", "Could not decode photograph data.") from exc

    if len(raw) < 256:
        raise ConsultantServiceError(400, "corrupt_photo", "Photograph file is too small or corrupted.")
    if len(raw) > max_bytes:
        raise ConsultantServiceError(413, "photo_too_large", f"Photograph exceeds {max_bytes // (1024 * 1024)} MB limit.")

    if raw.startswith(b"\xff\xd8\xff"):
        actual_mime = "image/jpeg"
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        actual_mime = "image/png"
    elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        actual_mime = "image/webp"
    else:
        raise ConsultantServiceError(400, "bad_signature", "File signature does not match a valid JPEG, PNG, or WebP image.")

    if declared_mime is not None:
        norm = "image/jpeg" if declared_mime == "image/jpg" else declared_mime
        if norm != actual_mime:
            raise ConsultantServiceError(400, "mime_mismatch", "Declared image type does not match actual file bytes.")

    return raw, actual_mime


def _compute_metrics(img: Image.Image) -> Tuple[float, float]:
    """Computes grayscale mean brightness (0-255) and Laplacian variance sharpness."""
    gray = ImageOps.exif_transpose(img).convert("L")
    gray.thumbnail((640, 640))
    arr = np.asarray(gray, dtype=np.float32)
    brightness = float(np.mean(arr))
    if arr.shape[0] < 3 or arr.shape[1] < 3:
        return brightness, 0.0
    lap = (
        arr[:-2, 1:-1]
        + arr[2:, 1:-1]
        + arr[1:-1, :-2]
        + arr[1:-1, 2:]
        - 4.0 * arr[1:-1, 1:-1]
    )
    sharpness = float(np.var(lap))
    return brightness, sharpness


def validate_photo_bytes(
    *,
    angle: str,
    raw_bytes: bytes,
    mime_type: str,
    settings: ConsultantSettings,
    client_quality: Optional[Dict[str, Any]] = None,
) -> ValidatedPhoto:
    issues: List[str] = []
    warnings: List[str] = []

    if len(raw_bytes) > settings.max_photo_bytes:
        issues.append(f"{angle.title()} photo exceeds the {settings.max_photo_bytes // (1024 * 1024)} MB maximum size.")
        return ValidatedPhoto(angle, raw_bytes, mime_type, 0, 0, 0.0, 0.0, issues, warnings)

    try:
        img = Image.open(BytesIO(raw_bytes))
        img = ImageOps.exif_transpose(img)
        width, height = img.size
        img.load()
    except Exception:
        issues.append(f"{angle.title()} photo could not be read. Please upload a clear JPEG or PNG.")
        return ValidatedPhoto(angle, raw_bytes, mime_type, 0, 0, 0.0, 0.0, issues, warnings)

    if width < settings.min_photo_dimension or height < settings.min_photo_dimension:
        issues.append(
            f"{angle.title()} photo resolution is too low ({width}×{height}px). Please provide at least {settings.min_photo_dimension}×{settings.min_photo_dimension}px."
        )
    if width > settings.max_photo_dimension or height > settings.max_photo_dimension:
        issues.append(f"{angle.title()} photo dimensions exceed {settings.max_photo_dimension}px.")

    ratio = width / max(1, height)
    if ratio < 0.4 or ratio > 2.4:
        issues.append(f"{angle.title()} photo aspect ratio is too extreme. Frame your head and hairline straight-on.")

    brightness, sharpness = _compute_metrics(img)
    if brightness < 38:
        issues.append(f"{angle.title()} photo is too dark. Move into even natural or well-lit indoor lighting.")
    elif brightness > 232:
        issues.append(f"{angle.title()} photo is overexposed. Avoid harsh backlight directly behind or on your face.")
    elif brightness < 60:
        warnings.append("Lighting is slightly dim; brighter daylight can improve hairline accuracy.")

    if sharpness < 24:
        issues.append(f"{angle.title()} photo appears blurry. Hold the camera steady and retake the shot.")
    elif sharpness < 55:
        warnings.append("Focus is slightly soft; a sharper photo yields better texture analysis.")

    # Optional client-side MediaPipe landmark checks when provided by the web/mobile UI.
    if isinstance(client_quality, dict):
        face_count = client_quality.get("faceCount")
        if face_count is not None:
            if int(face_count) == 0:
                issues.append(f"No clear face detected in {angle} photo. Keep your face centered with no obstructions.")
            elif int(face_count) > 1:
                issues.append(f"Multiple faces detected in {angle} photo. Ensure only you are in the frame.")
        if client_quality.get("heavyFilterDetected"):
            issues.append(f"Heavy filter detected on {angle} photo. Upload an unfiltered photo.")
        if client_quality.get("obstructionDetected"):
            issues.append(f"Sunglasses or face obstruction detected in {angle} photo. Remove accessories covering your face or forehead.")
        if angle == "front":
            yaw = abs(float(client_quality.get("headYaw") or 0.0))
            pitch = abs(float(client_quality.get("headPitch") or 0.0))
            if yaw > 22:
                issues.append("Front photo is turned too far sideways. Look straight into the camera.")
            if pitch > 22:
                issues.append("Front photo camera angle is too tilted. Hold the camera at eye level.")

    # Re-encode stripped metadata copy to prevent leaking EXIF GPS/device info into storage.
    clean_buf = BytesIO()
    rgb = img.convert("RGB")
    rgb.thumbnail((1600, 1600))
    rgb.save(clean_buf, format="JPEG", quality=92, optimize=True)
    clean_bytes = clean_buf.getvalue()

    return ValidatedPhoto(
        angle=angle,
        raw_bytes=clean_bytes,
        mime_type="image/jpeg",
        width=rgb.size[0],
        height=rgb.size[1],
        brightness=brightness,
        sharpness=sharpness,
        issues=issues,
        warnings=warnings,
    )
