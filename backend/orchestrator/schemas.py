"""Pydantic schemas for the RealtyVoice AI orchestrator."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional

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
    client_request_id: Optional[str] = Field(default=None, max_length=64)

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
    furnishing: Optional[str] = None
    min_bathrooms: Optional[int] = None
    min_balconies: Optional[int] = None
    min_carpet_area_sqft: Optional[float] = None
    min_super_area_sqft: Optional[float] = None
    floor_preference: Optional[str] = None
    parking_required: Optional[bool] = None
    facing: Optional[str] = None
    transaction_type: Optional[str] = None
    area: Optional[str] = None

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
    action: Literal["ask_clarification", "show_properties", "show_map", "offer_callback", "await_user", "error"]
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
    listing_kind: Optional[str] = None
    canonical_source: Optional[str] = None
    title: Optional[str] = None
    source: str = "99acres listings fetched through the API.SH data service"
    url: Optional[str] = None
    locality: Optional[str] = None
    city: Optional[str] = None
    price: Optional[Decimal] = None
    price_max: Optional[Decimal] = None
    currency: Optional[str] = None
    purpose: Optional[str] = None
    price_text: Optional[str] = None
    price_note: Optional[str] = None
    construction_status: Optional[str] = None
    property_type_text: Optional[str] = None
    bedrooms: Optional[int] = None
    bedrooms_min: Optional[int] = None
    area_text: Optional[str] = None
    carpet_area: Optional[float] = None
    carpet_area_unit: Optional[str] = None
    builtup_area: Optional[float] = None
    builtup_area_unit: Optional[str] = None
    super_builtup_area: Optional[float] = None
    super_builtup_area_unit: Optional[str] = None
    covered_area: Optional[float] = None
    covered_area_unit: Optional[str] = None
    plot_area: Optional[float] = None
    plot_area_unit: Optional[str] = None
    furnishing: Optional[str] = None
    possession_text: Optional[str] = None
    fetched_at: Optional[str] = None
    cached: Optional[bool] = None
    thumbnail_url: Optional[str] = None
    gallery_urls: Optional[List[str]] = None
    description: Optional[str] = None
    price_basis: Optional[str] = None
    bathrooms: Optional[int] = None
    balconies: Optional[int] = None
    floor: Optional[str] = None
    total_floors: Optional[int] = None
    ownership: Optional[str] = None
    society: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    formatted_address: Optional[str] = None
    coordinate_source: Optional[str] = None
    location_precision: Optional[str] = None
    location_verified: Optional[bool] = None
    geocoder_version: Optional[str] = None
    validation_warnings: Optional[List[str]] = None
    duplicate_group: Optional[Dict[str, Any]] = None

    @field_validator("url")
    @classmethod
    def _http_only(cls, value):
        if value is None:
            return value
        return value if value.lower().startswith(("https://", "http://")) else None

class ProviderCoverageSummary(BaseModel):
    """Structured live provider coverage and search-credit summary."""
    model_config = ConfigDict(extra="forbid")
    eligible: List[str] = Field(default_factory=list)
    selected: List[str] = Field(default_factory=list)
    searched: List[str] = Field(default_factory=list)
    cache_served: List[str] = Field(default_factory=list)
    skipped_budget: List[str] = Field(default_factory=list)
    skipped_exhausted: List[str] = Field(default_factory=list)
    failed: List[str] = Field(default_factory=list)
    no_results: List[str] = Field(default_factory=list)
    returned_results: List[str] = Field(default_factory=list)
    displayed_count: int = 0
    total_retained: Optional[int] = None
    credits_used_this_search: int = 0
    credits_confirmed_this_search: int = 0
    credits_unconfirmed_this_search: int = 0
    credits_used_in_conversation: Optional[int] = None
    credits_limit_per_conversation: Optional[int] = None
    credits_remaining: Optional[int] = None
    served_from_cache: bool = False
    partial: bool = False


class SearchOutcomeInfo(BaseModel):
    """Minimal search outcome metadata so the UI never guesses from prose."""
    model_config = ConfigDict(extra="forbid")
    status: Literal["no_search", "ok", "empty", "failed"] = "no_search"
    inventory: Optional[Literal["demo", "live"]] = None
    turn_id: Optional[int] = None
    is_previous: bool = False
    referenceable: bool = True
    more_available: Optional[bool] = None
    from_cache: bool = False
    exploratory: bool = False
    message: Optional[str] = None


class LiveInterestSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interest_id: Optional[int] = None
    source: str
    listing_kind: str
    external_id: str
    source_label: Optional[str] = None
    title: Optional[str] = None
    url: Optional[str] = None
    price: Optional[str] = None
    price_max: Optional[str] = None
    currency: Optional[str] = None
    purpose: Optional[str] = None
    location: Optional[str] = None
    configuration: Optional[str] = None
    fetched_at: Optional[str] = None
    cached: Optional[bool] = None
    status: Literal["interested", "withdrawn"] = "interested"


class LeadSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registered: bool = False
    customer_name: Optional[str] = None
    phone_masked: Optional[str] = None
    email_masked: Optional[str] = None
    contact_preference: Optional[str] = None


class ConsentStateSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contact_storage: Literal["not_set", "granted", "refused", "revoked"] = "not_set"
    callback_contact: Literal["not_set", "granted", "refused", "revoked"] = "not_set"
    marketing_communications: Literal["not_set", "granted", "refused", "revoked"] = "not_set"


class CallbackSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    callback_id: int
    status: Literal["Pending", "Scheduled", "Completed", "Cancelled"]
    preferred_date: str
    preferred_time: str
    timezone: str = "Asia/Kolkata"
    preferred_contact_masked: str
    reason: Optional[str] = None
    associated_interests: List[LiveInterestSummary] = Field(default_factory=list)


class CustomerConversionState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lead: LeadSummary = Field(default_factory=LeadSummary)
    consents: ConsentStateSummary = Field(default_factory=ConsentStateSummary)
    active_interests: List[LiveInterestSummary] = Field(default_factory=list)
    open_callback: Optional[CallbackSummary] = None
    callback_history: List[CallbackSummary] = Field(default_factory=list)


class InterestIdentityRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(..., min_length=1, max_length=80)
    listing_kind: str = Field(..., min_length=1, max_length=40)
    external_id: str = Field(..., min_length=1, max_length=128)


class CustomerActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal[
        "save_interest",
        "withdraw_interest",
        "register_or_update_contact",
        "grant_consent",
        "revoke_consent",
        "request_callback",
        "reschedule_callback",
        "cancel_callback",
    ]
    source: Optional[str] = Field(None, max_length=80)
    listing_kind: Optional[str] = Field(None, max_length=40)
    external_id: Optional[str] = Field(None, max_length=128)
    position: Optional[int] = Field(None, ge=1, le=20)
    customer_name: Optional[str] = Field(None, max_length=120)
    phone: Optional[str] = Field(None, max_length=40)
    email: Optional[str] = Field(None, max_length=120)
    contact_preference: Optional[str] = Field(None, max_length=40)
    contact_storage_consent: Optional[bool] = None
    consent_type: Optional[Literal["contact_storage", "callback_contact", "marketing_communications"]] = None
    preferred_contact: Optional[str] = Field(None, max_length=120)
    preferred_date: Optional[date] = None
    preferred_time: Optional[str] = Field(None, max_length=10)
    reason: Optional[str] = Field(None, max_length=300)
    timezone: str = Field("Asia/Kolkata", max_length=40)
    association_mode: Literal["general", "replace", "add", "preserve"] = "preserve"
    interest_identities: Optional[List[InterestIdentityRef]] = None
    idempotency_key: Optional[str] = Field(None, max_length=64)

    @field_validator("contact_storage_consent", mode="before")
    @classmethod
    def _validate_strict_storage_consent(cls, value: Optional[bool]) -> Optional[bool]:
        if value is None:
            return None
        if not isinstance(value, bool):
            raise ValueError("contact_storage_consent must be a boolean (true or false)")
        return value

    @field_validator("idempotency_key")
    @classmethod
    def _validate_idempotency_key(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not value.strip():
            raise ValueError("idempotency_key cannot be blank")
        return value.strip() if value is not None else None

    @model_validator(mode="after")
    def _validate_action_fields(self) -> "CustomerActionRequest":
        allowed_by_action = {
            "save_interest": {"source", "listing_kind", "external_id", "position"},
            "withdraw_interest": {"source", "listing_kind", "external_id"},
            "register_or_update_contact": {"customer_name", "phone", "email", "contact_preference", "contact_storage_consent"},
            "grant_consent": {"consent_type"},
            "revoke_consent": {"consent_type"},
            "request_callback": {"preferred_contact", "preferred_date", "preferred_time", "reason", "timezone", "association_mode", "interest_identities"},
            "reschedule_callback": {"preferred_contact", "preferred_date", "preferred_time", "reason", "timezone", "association_mode", "interest_identities"},
            "cancel_callback": set(),
        }
        allowed = allowed_by_action[self.action]
        all_action_fields = set().union(*allowed_by_action.values())
        for field_name in all_action_fields - allowed:
            val = getattr(self, field_name)
            if field_name == "timezone" and val == "Asia/Kolkata":
                continue
            if field_name == "association_mode" and val == "preserve":
                continue
            if val is not None:
                raise ValueError(f"Field '{field_name}' is not allowed for action '{self.action}'")
        return self


class CustomerActionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: str
    action: str
    status: Literal["ok", "noop"] = "ok"
    message: str
    conversion_state: CustomerConversionState
    open_callback_ids: List[int] = Field(default_factory=list)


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
    search_outcome: SearchOutcomeInfo = Field(default_factory=SearchOutcomeInfo)
    provider_coverage: Optional[ProviderCoverageSummary] = None
    conversion_state: Optional[CustomerConversionState] = None


class ConversationStateResponse(BaseModel):
    """Read-only restored session state from persisted backend audit records."""
    session_id: str
    channel: Literal["browser_voice", "browser_text", "telephone"]
    created_at: datetime
    requirements: CustomerRequirements = Field(default_factory=CustomerRequirements)
    matched_properties: List[PropertySearchItem] = Field(default_factory=list)
    live_listings: List[LiveListingCard] = Field(default_factory=list)
    match_summaries: Dict[str, MatchSummary] = Field(default_factory=dict)
    search_outcome: SearchOutcomeInfo = Field(default_factory=SearchOutcomeInfo)
    provider_coverage: Optional[ProviderCoverageSummary] = None
    conversion_state: Optional[CustomerConversionState] = None
    map_state: Optional[Dict[str, Any]] = None