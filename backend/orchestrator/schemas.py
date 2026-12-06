"""Pydantic schemas for the RealtyVoice AI orchestrator."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from ..schemas.property_search import PropertySearchItem
from ..services.qualification_values import (
    normalize_contact_preference,
    normalize_purchase_timeline,
    normalize_visit_readiness,
)

class ConversationStartRequest(BaseModel):
    channel: Literal["browser_voice", "browser_text", "telephone"] = Field(..., description="Channel through which the user is interacting.")

class ConversationStartResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    session_id: str = Field(..., description="Opaque session identifier.")
    channel: Literal["browser_voice", "browser_text", "telephone"]
    created_at: datetime

class AgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str = Field(..., min_length=1, max_length=128)
    message: str = Field(..., min_length=1, max_length=4000)

    @field_validator("session_id", "message")
    @classmethod
    def reject_whitespace_only(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Value cannot contain only whitespace.")
        return value

class CustomerRequirements(BaseModel):
    budget_min: Optional[Decimal] = None
    budget_max: Optional[Decimal] = None
    location: Optional[str] = None
    property_type: Optional[str] = None
    configuration: Optional[str] = None
    possession_before: Optional[date] = None
    availability: Optional[str] = None
    purchase_timeline: Optional[str] = None
    visit_readiness: Optional[str] = None
    contact_preference: Optional[str] = None

    _purchase_timeline_norm = field_validator("purchase_timeline", mode="before")(
        normalize_purchase_timeline
    )
    _visit_readiness_norm = field_validator("visit_readiness", mode="before")(
        normalize_visit_readiness
    )
    _contact_preference_norm = field_validator("contact_preference", mode="before")(
        normalize_contact_preference
    )

    @model_validator(mode="after")
    def validate_budget(self) -> CustomerRequirements:
        if self.budget_min is not None and self.budget_min < 0:
            raise ValueError("budget_min must be non-negative.")
        if self.budget_max is not None and self.budget_max < 0:
            raise ValueError("budget_max must be non-negative.")
        if self.budget_min is not None and self.budget_max is not None and self.budget_min > self.budget_max:
            raise ValueError("budget_min cannot exceed budget_max.")
        return self

class NextAction(BaseModel):
    action: Literal["ask_clarification", "show_properties", "offer_callback", "await_user", "error"]
    message: Optional[str] = None
    property_ids: List[int] = Field(default_factory=list)

class MatchFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filter: str
    requested: str
    actual: str


class MatchNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str
    message: str


class MatchSummary(BaseModel):
    """Why a demo property fits the search, and where it only partly fits."""
    model_config = ConfigDict(extra="forbid")
    matched: List[MatchFilter] = Field(default_factory=list)
    notes: List[MatchNote] = Field(default_factory=list)


class LiveListingCard(BaseModel):
    """One live listing shown to the customer, kept apart from demo records."""
    model_config = ConfigDict(extra="forbid")
    inventory: Literal["live"] = "live"
    listing_id: Optional[str] = None
    title: Optional[str] = None
    source: str = "99acres listings fetched through the API.SH data service"
    url: Optional[str] = None
    locality: Optional[str] = None
    city: Optional[str] = None
    price: Optional[Decimal] = None
    price_text: Optional[str] = None
    price_note: Optional[str] = None
    construction_status: Optional[str] = None
    property_type_text: Optional[str] = None
    bedrooms: Optional[int] = None
    bedrooms_min: Optional[int] = None
    area_text: Optional[str] = None
    covered_area: Optional[float] = None
    covered_area_unit: Optional[str] = None
    plot_area: Optional[float] = None
    plot_area_unit: Optional[str] = None
    furnishing: Optional[str] = None
    possession_text: Optional[str] = None
    fetched_at: Optional[str] = None

    @field_validator("url")
    @classmethod
    def _http_only(cls, value):
        if value is None:
            return value
        return value if value.lower().startswith(("https://", "http://")) else None

class AgentResponse(BaseModel):
    session_id: str
    turn_id: int = Field(..., ge=0)
    reply: str
    spoken_reply: str = Field("", description="Speech-friendly version of the reply, stripped of markdown and tables.")
    intent: Literal["property_search", "property_details", "callback_request", "general_question", "unknown"]
    requirements: CustomerRequirements = Field(default_factory=CustomerRequirements)
    matched_properties: List[PropertySearchItem] = Field(default_factory=list)
    live_listings: List[LiveListingCard] = Field(default_factory=list)
    match_summaries: Dict[str, MatchSummary] = Field(
        default_factory=dict,
        description="Keyed by property_id as text; only for matched_properties.",
    )
    next_action: NextAction