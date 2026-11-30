"""Central provider-independent AI orchestrator for RUVEXI (S2-01)."""

import json
import time
from typing import Any, Dict, Optional
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.models import SalonModel, UserModel
from app.services.ai.config import AISettings
from app.services.ai.prompts import AIPromptRegistry
from app.services.ai.registry import AIProviderRegistry
from app.services.ai.routing import AIModelRouter
from app.services.ai.schemas import (
    AIErrorCode,
    AIFeature,
    AIGenerationResult,
    AIProviderError,
    AIUsageMetadata,
    ProviderGenerationRequest,
)
from app.services.ai.security import (
    authorize_ai_feature,
    reject_client_overrides,
    sanitize_output_value,
    wrap_untrusted_prompt,
)
from app.services.ai.usage import (
    calculate_estimated_cost,
    finalize_ai_usage_slot,
    record_ai_audit_event,
    reserve_ai_quota_slot,
)


class AIOrchestrator:
    """Single entry point for all RUVEXI AI features."""

    def __init__(
        self,
        settings: Optional[AISettings] = None,
        registry: Optional[AIProviderRegistry] = None,
        prompts: Optional[AIPromptRegistry] = None,
    ):
        self.settings = settings or AISettings.from_env()
        self.registry = registry or AIProviderRegistry(self.settings)
        self.router = AIModelRouter(self.settings, self.registry)
        self.prompts = prompts or AIPromptRegistry()

    def generate(
        self,
        db: Session,
        user: UserModel,
        salon: SalonModel,
        feature: AIFeature,
        user_prompt: str,
        context: Optional[Dict[str, Any]] = None,
        requested_branch_id: Optional[str] = None,
        raw_payload: Optional[Dict[str, Any]] = None,
        output_schema_override: Any = None,
        prompt_id_override: Optional[str] = None,
    ) -> AIGenerationResult:
        if raw_payload:
            try:
                reject_client_overrides(raw_payload)
            except AIProviderError as exc:
                record_ai_audit_event(
                    db,
                    event_type="provider_override_rejected",
                    outcome="denied",
                    tenant_id=salon.id,
                    user_id=user.id,
                    feature=feature.value,
                    detail_code=exc.code.value,
                )
                raise

        authorized_branch_id = authorize_ai_feature(
            user=user,
            salon_id=salon.id,
            feature=feature,
            requested_branch_id=requested_branch_id,
            db=db,
        )

        actor_user_id = None if getattr(user, "is_customer_actor", False) else getattr(user, "id", None)

        if not self.settings.ai_enabled:
            record_ai_audit_event(
                db,
                event_type="ai_disabled",
                outcome="denied",
                tenant_id=salon.id,
                user_id=actor_user_id,
                feature=feature.value,
                detail_code=AIErrorCode.AI_DISABLED.value,
            )
            raise AIProviderError(
                code=AIErrorCode.AI_DISABLED,
                message="AI capabilities are currently disabled.",
                http_status=503,
            )

        prompt_def = (
            self.prompts.get_by_id(prompt_id_override, feature)
            if prompt_id_override
            else self.prompts.get(feature)
        )
        target_schema = output_schema_override or prompt_def.output_schema
        routes = self.router.resolve_routes(feature)

        usage_id = reserve_ai_quota_slot(
            db=db,
            settings=self.settings,
            tenant_id=salon.id,
            user_id=actor_user_id,
            branch_id=authorized_branch_id,
            feature=feature.value,
            prompt_id=prompt_def.prompt_id,
            prompt_version=prompt_def.version,
        )

        wrapped_prompt = wrap_untrusted_prompt(user_prompt, context=context)
        schema_dict = target_schema.model_json_schema()

        started = time.monotonic()
        last_error: Optional[AIProviderError] = None

        for target in routes:
            if target.provider not in prompt_def.supported_providers:
                continue
            adapter = self.registry.get(target.provider)
            if not adapter.is_configured():
                last_error = AIProviderError(
                    code=AIErrorCode.MISSING_API_KEY,
                    message=f"Provider '{target.provider}' is not configured.",
                    provider=target.provider,
                    http_status=503,
                )
                continue

            req = ProviderGenerationRequest(
                feature=feature,
                model=target.model,
                system_instruction=prompt_def.system_instructions,
                user_prompt=wrapped_prompt,
                max_output_tokens=self.settings.max_output_tokens,
                timeout_seconds=self.settings.request_timeout_seconds,
                max_retries=self.settings.max_retries,
                json_schema=schema_dict,
                schema_name=prompt_def.prompt_id,
            )

            try:
                raw_result = adapter.generate_structured(req)
                validated_obj = self._validate_structured_output(
                    raw_result.raw_text, target_schema, target.provider
                )
                duration_ms = int((time.monotonic() - started) * 1000)
                est_cost, pricing_known = calculate_estimated_cost(
                    self.settings,
                    target.provider,
                    target.model,
                    raw_result.usage.input_tokens,
                    raw_result.usage.output_tokens,
                )
                usage_meta = AIUsageMetadata(
                    input_tokens=raw_result.usage.input_tokens,
                    output_tokens=raw_result.usage.output_tokens,
                    total_tokens=raw_result.usage.total_tokens,
                    estimated_cost=est_cost,
                    pricing_known=pricing_known,
                )
                finalize_ai_usage_slot(
                    db=db,
                    usage_id=usage_id,
                    provider=target.provider,
                    model=target.model,
                    input_tokens=usage_meta.input_tokens,
                    output_tokens=usage_meta.output_tokens,
                    estimated_cost=est_cost,
                    pricing_known=pricing_known,
                    duration_ms=duration_ms,
                    success=True,
                    failure_category=None,
                )
                record_ai_audit_event(
                    db,
                    event_type="generation_succeeded",
                    outcome="success",
                    tenant_id=salon.id,
                    user_id=actor_user_id,
                    feature=feature.value,
                    provider=target.provider,
                    model=target.model,
                )
                return AIGenerationResult(
                    feature=feature,
                    provider=target.provider,
                    model=target.model,
                    prompt_id=prompt_def.prompt_id,
                    prompt_version=prompt_def.version,
                    output=validated_obj,
                    usage=usage_meta,
                    duration_ms=duration_ms,
                    fallback_used=target.is_fallback,
                )
            except AIProviderError as exc:
                last_error = exc
                continue

        duration_ms = int((time.monotonic() - started) * 1000)
        final_err = last_error or AIProviderError(
            code=AIErrorCode.PROVIDER_ERROR,
            message="No configured AI provider was able to fulfill the request.",
            http_status=503,
        )
        finalize_ai_usage_slot(
            db=db,
            usage_id=usage_id,
            provider=final_err.provider or "",
            model="",
            input_tokens=0,
            output_tokens=0,
            estimated_cost=None,
            pricing_known=False,
            duration_ms=duration_ms,
            success=False,
            failure_category=final_err.code.value,
        )
        record_ai_audit_event(
            db,
            event_type="generation_failed",
            outcome="failure",
            tenant_id=salon.id,
            user_id=actor_user_id,
            feature=feature.value,
            provider=final_err.provider,
            detail_code=final_err.code.value,
        )
        raise final_err

    @staticmethod
    def _validate_structured_output(raw_text: str, schema_cls: Any, provider: str) -> Dict[str, Any]:
        try:
            parsed = json.loads(raw_text)
        except Exception:
            raise AIProviderError(
                code=AIErrorCode.MALFORMED_RESPONSE,
                message="AI provider returned invalid JSON.",
                provider=provider,
                http_status=502,
            )
        if not isinstance(parsed, dict):
            raise AIProviderError(
                code=AIErrorCode.VALIDATION_ERROR,
                message="AI provider output must be a JSON object.",
                provider=provider,
                http_status=502,
            )
        try:
            model_obj = schema_cls.model_validate(parsed)
        except ValidationError:
            raise AIProviderError(
                code=AIErrorCode.VALIDATION_ERROR,
                message="AI provider output failed strict schema validation.",
                provider=provider,
                http_status=502,
            )
        return sanitize_output_value(model_obj.model_dump())
