"""Strict Pydantic schemas and state machine definitions for S2-07 AI Receptionist."""

from enum import Enum
from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, Field


class BookingState(str, Enum):
    COLLECTING_DETAILS = "COLLECTING_DETAILS"
    READY_FOR_AVAILABILITY = "READY_FOR_AVAILABILITY"
    AWAITING_SLOT_SELECTION = "AWAITING_SLOT_SELECTION"
    AWAITING_BOOKING_CONFIRMATION = "AWAITING_BOOKING_CONFIRMATION"
    BOOKING_IN_PROGRESS = "BOOKING_IN_PROGRESS"
    BOOKED = "BOOKED"
    BOOKING_FAILED = "BOOKING_FAILED"
    AWAITING_HUMAN = "AWAITING_HUMAN"
    CLOSED = "CLOSED"


class ReceptionistToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str = Field(..., min_length=1, max_length=64)
    arguments: Dict[str, Any] = Field(default_factory=dict)


class ReceptionistPlanOutput(BaseModel):
    """Structured output for receptionist.intent_classification."""
    model_config = ConfigDict(extra="forbid")

    intent: Literal[
        "greeting",
        "salon_info",
        "service_enquiry",
        "availability",
        "booking",
        "reschedule",
        "cancel",
        "appointment_lookup",
        "human_handoff",
        "unsupported",
    ] = "salon_info"
    selected_tools: List[ReceptionistToolCall] = Field(default_factory=list, max_length=3)
    needs_human_handoff: bool = False
    handoff_reason: Optional[str] = Field(default=None, max_length=200)


class ReceptionistReplyOutput(BaseModel):
    """Structured output for receptionist.final_response / response_validation."""
    model_config = ConfigDict(extra="forbid")

    reply: str = Field(..., min_length=1, max_length=1500)
    needs_human_handoff: bool = False
    handoff_reason: Optional[str] = Field(default=None, max_length=200)
    cited_facts: List[str] = Field(default_factory=list, max_length=12)


# ---------------------------------------------------------------------------
# Public Webchat & Staff API Schemas
# ---------------------------------------------------------------------------

class WebchatSessionCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    salon_slug: str = Field(..., alias="salonSlug", min_length=1, max_length=128)
    branch_id: Optional[str] = Field(default=None, alias="branchId", max_length=64)
    visitor_name: Optional[str] = Field(default=None, alias="visitorName", max_length=120)


class WebchatMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    salon_slug: str = Field(..., alias="salonSlug", min_length=1, max_length=128)
    conversation_id: str = Field(..., alias="conversationId", min_length=1, max_length=64)
    session_token: str = Field(..., alias="sessionToken", min_length=16, max_length=256)
    message: str = Field(..., min_length=1, max_length=1000)
    client_message_id: Optional[str] = Field(default=None, alias="clientMessageId", max_length=128)
    branch_id: Optional[str] = Field(default=None, alias="branchId", max_length=64)
    visitor_name: Optional[str] = Field(default=None, alias="visitorName", max_length=120)
    visitor_phone: Optional[str] = Field(default=None, alias="visitorPhone", max_length=32)


class WebchatOTPRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    salon_slug: str = Field(..., alias="salonSlug", min_length=1, max_length=128)
    conversation_id: str = Field(..., alias="conversationId", min_length=1, max_length=64)
    session_token: str = Field(..., alias="sessionToken", min_length=16, max_length=256)
    email: str = Field(..., min_length=3, max_length=255)


class WebchatOTPVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    salon_slug: str = Field(..., alias="salonSlug", min_length=1, max_length=128)
    conversation_id: str = Field(..., alias="conversationId", min_length=1, max_length=64)
    session_token: str = Field(..., alias="sessionToken", min_length=16, max_length=256)
    email: str = Field(..., min_length=3, max_length=255)
    otp: str = Field(..., min_length=4, max_length=12)


class ReceptionistSettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: Optional[bool] = None
    webchat_enabled: Optional[bool] = Field(default=None, alias="webchatEnabled")
    whatsapp_enabled: Optional[bool] = Field(default=None, alias="whatsappEnabled")
    handoff_enabled: Optional[bool] = Field(default=None, alias="handoffEnabled")
    auto_create_customer: Optional[bool] = Field(default=None, alias="autoCreateCustomer")
    welcome_message: Optional[str] = Field(default=None, alias="welcomeMessage", max_length=500)
    booking_policies: Optional[str] = Field(default=None, alias="bookingPolicies", max_length=1000)
    faqs: Optional[List[Dict[str, str]]] = None


class StaffHandoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="Escalated by staff", min_length=1, max_length=255)
    assigned_staff_id: Optional[str] = Field(default=None, alias="assignedStaffId", max_length=64)


class StaffReplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=1500)
