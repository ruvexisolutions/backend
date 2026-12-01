"""Provider abstraction interface for virtual hairstyle try-on."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


class TryOnProviderError(Exception):
    """Structured error raised by a virtual try-on provider adapter."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        *,
        definitive_rejection: bool = False,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.definitive_rejection = definitive_rejection


@dataclass(frozen=True)
class ProviderJobSubmitResult:
    provider_job_id: str
    status: str  # "pending" | "processing" | "completed" | "failed"


@dataclass(frozen=True)
class ProviderJobStatusResult:
    provider_job_id: str
    status: str  # "pending" | "processing" | "completed" | "failed"
    result_image_url: Optional[str] = None
    error_message: Optional[str] = None


class StyleTryOnProvider(ABC):
    """Abstract base class for virtual hairstyle try-on providers."""

    @abstractmethod
    async def submit_hairstyle_tryon(
        self,
        *,
        face_image_data_url: str,
        haircut_id: str,
        hair_color: Optional[str] = None,
        output_format: str = "png",
    ) -> ProviderJobSubmitResult:
        """Submits a try-on generation job and returns the provider job identifier."""

    @abstractmethod
    async def get_job_status(self, *, provider_job_id: str) -> ProviderJobStatusResult:
        """Polls provider job status and returns completed image URL if ready."""
