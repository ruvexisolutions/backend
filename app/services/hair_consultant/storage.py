"""Private Supabase Storage adapter with signed URLs and hard deletion (no public URLs)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Optional
import uuid

import httpx

from .config import ConsultantServiceError, ConsultantSettings

logger = logging.getLogger("ruvexi.consultant.storage")


class ConsultantStorageService:
    """Stores consultant photos, generated previews, and PDFs strictly in a private bucket."""

    def __init__(self, settings: Optional[ConsultantSettings] = None):
        self.settings = settings or ConsultantSettings.from_env()

    def _local_test_root(self) -> Optional[Path]:
        """Allowed strictly during automated tests (APP_ENV=test / pytest override)."""
        env_val = (os.getenv("CONSULTANT_STORAGE_BACKEND") or "").strip().lower()
        app_env = (os.getenv("APP_ENV") or os.getenv("ENVIRONMENT") or "").strip().lower()
        if env_val == "local_test" and app_env in ("test", "testing"):
            root = Path(os.getenv("CONSULTANT_TEST_STORAGE_DIR") or "/tmp/ruvexi_consultant_test_storage")
            root.mkdir(parents=True, exist_ok=True)
            return root
        return None

    def _require_configured(self) -> None:
        if self._local_test_root() is not None:
            return
        if not self.settings.storage_configured:
            raise ConsultantServiceError(
                503,
                "storage_unconfigured",
                "Private photo storage (Supabase Storage) is not configured. Set SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, and CONSULTANT_STORAGE_BUCKET.",
            )

    def _headers(self, content_type: Optional[str] = None) -> dict:
        headers = {
            "Authorization": f"Bearer {self.settings.supabase_service_role_key}",
            "apikey": self.settings.supabase_service_role_key,
        }
        if content_type:
            headers["Content-Type"] = content_type
        return headers

    def build_object_path(self, salon_id: str, user_id: str, category: str, ext: str) -> str:
        safe_salon = "".join(c for c in salon_id if c.isalnum() or c in ("-", "_")) or "salon"
        safe_user = "".join(c for c in user_id if c.isalnum() or c in ("-", "_")) or "user"
        safe_cat = "".join(c for c in category if c.isalnum() or c in ("-", "_")) or "files"
        clean_ext = ext.lstrip(".").lower() or "bin"
        return f"{safe_salon}/{safe_user}/{safe_cat}/{uuid.uuid4().hex}.{clean_ext}"

    def upload_bytes(self, object_path: str, data: bytes, content_type: str) -> str:
        self._require_configured()
        local_root = self._local_test_root()
        if local_root is not None:
            target = (local_root / object_path).resolve()
            if not str(target).startswith(str(local_root.resolve())):
                raise ConsultantServiceError(400, "invalid_path", "Invalid storage object path.")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            return object_path

        url = f"{self.settings.supabase_url}/storage/v1/object/{self.settings.storage_bucket}/{object_path}"
        headers = self._headers(content_type)
        headers["x-upsert"] = "true"
        try:
            with httpx.Client(timeout=float(self.settings.request_timeout_seconds)) as client:
                res = client.post(url, headers=headers, content=data)
        except httpx.HTTPError as exc:
            raise ConsultantServiceError(502, "storage_network_error", f"Failed to upload file to private storage: {exc}") from exc

        if res.status_code not in (200, 201):
            logger.error("Supabase storage upload failed (%s): %s", res.status_code, res.text[:240])
            raise ConsultantServiceError(502, "storage_upload_failed", "Could not securely store file in private bucket.")
        return object_path

    def download_bytes(self, object_path: str) -> bytes:
        self._require_configured()
        local_root = self._local_test_root()
        if local_root is not None:
            target = (local_root / object_path).resolve()
            if not target.exists():
                raise ConsultantServiceError(404, "storage_not_found", "Stored file was not found.")
            return target.read_bytes()

        url = f"{self.settings.supabase_url}/storage/v1/object/authenticated/{self.settings.storage_bucket}/{object_path}"
        try:
            with httpx.Client(timeout=float(self.settings.request_timeout_seconds)) as client:
                res = client.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            raise ConsultantServiceError(502, "storage_network_error", f"Failed to retrieve file from private storage: {exc}") from exc

        if res.status_code == 404:
            raise ConsultantServiceError(404, "storage_not_found", "Stored file was not found.")
        if res.status_code != 200:
            raise ConsultantServiceError(502, "storage_download_failed", "Could not retrieve file from private bucket.")
        return res.content

    def create_signed_url(self, object_path: Optional[str], expires_in: Optional[int] = None) -> Optional[str]:
        if not object_path:
            return None
        ttl = int(expires_in or self.settings.signed_url_ttl_seconds)
        local_root = self._local_test_root()
        if local_root is not None:
            return f"local-signed://{self.settings.storage_bucket}/{object_path}?ttl={ttl}"
        if not self.settings.storage_configured:
            return None

        url = f"{self.settings.supabase_url}/storage/v1/object/sign/{self.settings.storage_bucket}/{object_path}"
        try:
            with httpx.Client(timeout=10.0) as client:
                res = client.post(url, headers=self._headers("application/json"), json={"expiresIn": ttl})
        except httpx.HTTPError:
            return None

        if res.status_code != 200:
            logger.warning("Signed URL creation failed (%s) for %s", res.status_code, object_path)
            return None
        body = res.json() or {}
        signed_rel = body.get("signedURL") or body.get("signedUrl") or ""
        if not signed_rel:
            return None
        if signed_rel.startswith("http"):
            return signed_rel
        return f"{self.settings.supabase_url}/storage/v1{signed_rel}"

    def delete_object(self, object_path: Optional[str]) -> bool:
        if not object_path:
            return False
        local_root = self._local_test_root()
        if local_root is not None:
            target = (local_root / object_path).resolve()
            if target.exists() and str(target).startswith(str(local_root.resolve())):
                target.unlink()
                return True
            return False
        if not self.settings.storage_configured:
            return False

        url = f"{self.settings.supabase_url}/storage/v1/object/{self.settings.storage_bucket}"
        try:
            with httpx.Client(timeout=10.0) as client:
                res = client.request("DELETE", url, headers=self._headers("application/json"), json={"prefixes": [object_path]})
            return res.status_code in (200, 204)
        except httpx.HTTPError:
            logger.warning("Failed to delete storage object %s", object_path)
            return False
