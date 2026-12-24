
"""Pydantic request schemas for agent tools.

This module defines the input models for the four backend tools required by
Phase 5C Increment 3B. All models forbid extra fields, use Pydantic v2
validation, and perform the same budget-range and whitespace checks as the
existing CustomerRequirements model.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from re import fullmatch
from typing import Literal, Optional

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from backend.services.qualification_values import (
    normalize_contact_preference,
    normalize_purchase_timeline,
    normalize_visit_readiness,
)


# ---------------------------------------------------------------------------
# Helper validators
# ---------------------------------------------------------------------------

def _ensure_decimal(value: Optional[object]) -> Optional[Decimal]:
    """Convert None or a numeric/string value to a finite Decimal.

    Anything that is not a plain finite number (text such as "abc", an empty
    string, NaN, Infinity) raises ``ValueError`` so the caller gets a normal
    validation error instead of a raw ``decimal.InvalidOperation``.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("value must be a number")
    try:
        number = Decimal(str(value).strip())
    except ArithmeticError:  # decimal.InvalidOperation
        raise ValueError("value must be a valid number") from None
    if not number.is_finite():
        raise ValueError("value must be a finite number")
    return number


def _reject_whitespace(value: Optional[str]) -> Optional[str]:
    """Reject strings containing only whitespace."""
    if value is None:
        return None
    if not value.strip():
        raise ValueError("value cannot be whitespace only")
    return value


# Canonical availability_status values used by the property dataset, and the
# customer phrasings that map onto them. Values not listed here pass through
# unchanged (apart from trimming) so other statuses keep matching exactly.
AVAILABILITY_READY = "Ready to Move"
AVAILABILITY_UNDER_CONSTRUCTION = "Under Construction"

_AVAILABILITY_SYNONYMS = {
    "ready": AVAILABILITY_READY,
    "ready to move": AVAILABILITY_READY,
    "ready to move in": AVAILABILITY_READY,
    "move in ready": AVAILABILITY_READY,
    "rtm": AVAILABILITY_READY,
    "ready possession": AVAILABILITY_READY,
    "immediate possession": AVAILABILITY_READY,
    "immediate": AVAILABILITY_READY,
    "under construction": AVAILABILITY_UNDER_CONSTRUCTION,
    "still under construction": AVAILABILITY_UNDER_CONSTRUCTION,
    "uc": AVAILABILITY_UNDER_CONSTRUCTION,
    "construction": AVAILABILITY_UNDER_CONSTRUCTION,
    "being built": AVAILABILITY_UNDER_CONSTRUCTION,
}


def _normalize_availability(value: Optional[str]) -> Optional[str]:
    """Reject whitespace-only input and map common phrasings to the
    canonical availability_status values."""
    value = _reject_whitespace(value)
    if value is None or not isinstance(value, str):
        return value
    key = " ".join(value.lower().replace("-", " ").replace("_", " ").split())
    return _AVAILABILITY_SYNONYMS.get(key, value.strip())


# ---------------------------------------------------------------------------
# 1. SearchPropertiesRequest
# ---------------------------------------------------------------------------

DEFAULT_DEMO_PAGE_SIZE = 20
MAX_DEMO_PAGE_SIZE = 50


class SearchPropertiesModelInput(BaseModel):
    """Model-facing parameters exposed to the LLM for search_properties.

    Pagination offsets, page sizes, and internal requirement-sync flags are
    owned by the backend and intentionally omitted from the model schema.
    """

    model_config = ConfigDict(extra="forbid")

    location: Optional[str] = Field(default=None)
    property_type: Optional[str] = Field(default=None)
    configuration: Optional[str] = Field(default=None)
    min_budget: Optional[Decimal] = Field(default=None, description="Lower price bound")
    max_budget: Optional[Decimal] = Field(default=None, description="Upper price bound")
    possession_before: Optional[date] = Field(default=None, description="Desired possession date")
    availability: Optional[str] = Field(
        default=None,
        description=(
            "Availability status the customer wants: 'Ready to Move' or "
            "'Under Construction'. Phrases such as 'ready to move in' are "
            "mapped automatically."
        ),
    )
    sort: Literal["price_asc", "price_desc"] = Field(
        default="price_asc",
        description="Sort order: 'price_asc' or 'price_desc'.",
    )
    exploratory: Optional[bool] = Field(
        default=None,
        description=(
            "Set true only for temporary or exploratory searches so saved "
            "customer requirements are not overwritten."
        ),
    )
    furnishing: Optional[str] = Field(
        default=None,
        description=(
            "Optional furnishing filter: 'furnished', 'fully_furnished', "
            "'semi_furnished', 'furnished_or_semi', 'unfurnished', or 'bare_shell'."
        ),
    )
    min_bathrooms: Optional[int] = Field(
        default=None,
        ge=0,
        description="Minimum number of bathrooms.",
    )
    min_balconies: Optional[int] = Field(
        default=None,
        ge=0,
        description="Minimum number of balconies.",
    )
    min_carpet_area_sqft: Optional[Decimal] = Field(
        default=None,
        ge=0,
        description="Minimum carpet area in square feet.",
    )
    min_super_area_sqft: Optional[Decimal] = Field(
        default=None,
        ge=0,
        description="Minimum super area in square feet.",
    )
    floor_preference: Optional[str] = Field(
        default=None,
        description="Floor preference: 'ground', 'lower', 'middle', or 'higher'.",
    )
    parking_required: Optional[bool] = Field(
        default=None,
        description="Set true when parking is required.",
    )
    facing: Optional[str] = Field(
        default=None,
        description="Facing direction such as 'east', 'north', 'west', 'south', or 'north_east'.",
    )
    transaction_type: Optional[str] = Field(
        default=None,
        description="Transaction type: 'resale' or 'new_property'.",
    )
    group_duplicates: Optional[bool] = Field(
        default=None,
        description="Set true to collapse equivalent historical records.",
    )

    _decimal = field_validator("min_budget", "max_budget", "min_carpet_area_sqft", "min_super_area_sqft", mode="before")(_ensure_decimal)
    _no_ws_location = field_validator("location", mode="before")(_reject_whitespace)
    _no_ws_availability = field_validator("availability", mode="before")(_normalize_availability)
    _no_ws_property_type = field_validator("property_type", mode="before")(_reject_whitespace)
    _no_ws_configuration = field_validator("configuration", mode="before")(_reject_whitespace)


class SearchPropertiesRequest(BaseModel):
    """Parameters accepted by the search_properties tool.

    The field names are intentionally aligned with the public API used by the
    PropertySearchService. They are a subset of the full service signature
    and therefore keep the contract small and stable.
    """

    model_config = ConfigDict(extra="forbid")

    location: Optional[str] = Field(default=None)
    property_type: Optional[str] = Field(default=None)
    configuration: Optional[str] = Field(default=None)

    # min_budget / max_budget mirror the min_price / max_price arguments
    # of the PropertySearchService.
    min_budget: Optional[Decimal] = Field(
        default=None,
        description="Lower price bound",
    )
    max_budget: Optional[Decimal] = Field(
        default=None,
        description="Upper price bound",
    )
    possession_before: Optional[date] = Field(
        default=None,
        description="Desired possession date",
    )
    availability: Optional[str] = Field(
        default=None,
        description=(
            "Availability status the customer wants: 'Ready to Move' or "
            "'Under Construction'. Phrases such as 'ready to move in' are "
            "mapped automatically."
        ),
    )
    exploratory: Optional[bool] = Field(
        default=None,
        description=(
            "Set true only for temporary or exploratory searches so saved "
            "customer requirements are not overwritten."
        ),
    )
    offset: int = Field(
        default=0,
        ge=0,
        description="Zero-based pagination offset.",
    )
    limit: int = Field(
        default=DEFAULT_DEMO_PAGE_SIZE,
        ge=1,
        le=MAX_DEMO_PAGE_SIZE,
        description="Maximum records per page (default 20).",
    )
    sort: Literal["price_asc", "price_desc"] = Field(
        default="price_asc",
        description="Sort order: 'price_asc' or 'price_desc'.",
    )
    skip_requirement_sync: Optional[bool] = Field(
        default=None,
        description="Internal continuation flag: suppress requirement sync.",
    )
    furnishing: Optional[str] = Field(default=None)
    min_bathrooms: Optional[int] = Field(default=None, ge=0)
    min_balconies: Optional[int] = Field(default=None, ge=0)
    min_carpet_area_sqft: Optional[Decimal] = Field(default=None, ge=0)
    max_carpet_area_sqft: Optional[Decimal] = Field(default=None, ge=0)
    min_super_area_sqft: Optional[Decimal] = Field(default=None, ge=0)
    max_super_area_sqft: Optional[Decimal] = Field(default=None, ge=0)
    floor_preference: Optional[str] = Field(default=None)
    parking_required: Optional[bool] = Field(default=None)
    min_parking_count: Optional[int] = Field(default=None, ge=0)
    facing: Optional[str] = Field(default=None)
    ownership: Optional[str] = Field(default=None)
    transaction_type: Optional[str] = Field(default=None)
    historical_possession_status: Optional[str] = Field(default=None)
    project_name: Optional[str] = Field(default=None)
    group_duplicates: Optional[bool] = Field(default=None)

    # Convert strings to Decimal before validation.
    _decimal = field_validator(
        "min_budget",
        "max_budget",
        mode="before",
    )(_ensure_decimal)

    # Reject whitespace-only strings for textual criteria.
    _no_ws_location = field_validator(
        "location",
        mode="before",
    )(_reject_whitespace)

    _no_ws_availability = field_validator(
        "availability",
        mode="before",
    )(_normalize_availability)

    _no_ws_property_type = field_validator(
        "property_type",
        mode="before",
    )(_reject_whitespace)

    _no_ws_configuration = field_validator(
        "configuration",
        mode="before",
    )(_reject_whitespace)

    @model_validator(mode="after")
    def _budget_non_negative(self) -> "SearchPropertiesRequest":
        if self.min_budget is not None and self.min_budget < 0:
            raise ValueError("min_budget must be non‑negative")
        if self.max_budget is not None and self.max_budget < 0:
            raise ValueError("max_budget must be non‑negative")
        if (
            self.min_budget is not None
            and self.max_budget is not None
            and self.min_budget > self.max_budget
        ):
            raise ValueError("min_budget must not exceed max_budget")
        return self


_BHK_WORDING = re.compile(r"^\s*\d+\s*[-\u2011\u2013\u2014 ]?\s*bhk\s*$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# 1b. SearchLivePropertiesRequest
# ---------------------------------------------------------------------------

class SearchLivePropertiesRequest(BaseModel):
    """Parameters accepted by the search_live_properties tool.

    A live search spends one API credit from a small per-conversation
    allowance, so it needs a location. Only criteria the live service can act
    on are accepted; there is no availability filter.
    """

    model_config = ConfigDict(extra="forbid")

    location: str = Field(
        ...,
        description="Area or city to search, e.g. 'Whitefield, Bangalore'",
    )
    property_type: Optional[str] = Field(
        default=None,
        description="Kind of property: apartment, villa, independent house, plot, ...",
    )
    configuration: Optional[str] = Field(
        default=None,
        description="Bedroom count such as '2 BHK' (not a property type)",
    )
    min_budget: Optional[Decimal] = Field(default=None, description="Lower price bound")
    max_budget: Optional[Decimal] = Field(default=None, description="Upper price bound")
    possession_before: Optional[date] = Field(
        default=None, description="Desired possession date"
    )
    page: int = Field(
        default=1, ge=1, le=2,
        description=(
            "Leave at 1. Use 2 ONLY when the customer asks to see more results "
            "of the search just shown, with the same criteria. Allowed once per "
            "conversation and uses another credit."
        ),
    )
    exploratory: bool = Field(
        default=False,
        description=(
            "Set true ONLY for temporary or exploratory searches when the "
            "customer asks not to change their saved preferences."
        ),
    )

    _decimal = field_validator("min_budget", "max_budget", mode="before")(_ensure_decimal)
    _no_ws_location = field_validator("location", mode="before")(_reject_whitespace)
    _no_ws_property_type = field_validator("property_type", mode="before")(_reject_whitespace)
    _no_ws_configuration = field_validator("configuration", mode="before")(_reject_whitespace)

    @model_validator(mode="after")
    def _bedrooms_belong_in_configuration(self) -> "SearchLivePropertiesRequest":
        """A bedroom count such as "2 BHK" is a configuration, not a type.

        Models sometimes put it in property_type. Left there it would drop
        the bedrooms filter and the local bedroom check, so it is moved.
        """
        if self.property_type and _BHK_WORDING.match(self.property_type):
            if self.configuration is None:
                self.configuration = self.property_type.strip()
            self.property_type = None
        return self

    @model_validator(mode="after")
    def _budget_checks(self) -> "SearchLivePropertiesRequest":
        if self.min_budget is not None and self.min_budget < 0:
            raise ValueError("min_budget must be non-negative")
        if self.max_budget is not None and self.max_budget < 0:
            raise ValueError("max_budget must be non-negative")
        if (
            self.min_budget is not None
            and self.max_budget is not None
            and self.min_budget > self.max_budget
        ):
            raise ValueError("min_budget must not exceed max_budget")
        return self


# ---------------------------------------------------------------------------
# 2. GetPropertyDetailsRequest
# ---------------------------------------------------------------------------

class GetPropertyDetailsRequest(BaseModel):
    """Request schema for get_property_details."""

    model_config = ConfigDict(extra="forbid")

    property_id: int = Field(
        ...,
        ge=1,
        description="Positive identifier of the property",
    )


# ---------------------------------------------------------------------------
# 3. UpdateCustomerRequirementsRequest
# ---------------------------------------------------------------------------

class UpdateCustomerRequirementsRequest(BaseModel):
    """Partial update model for a user's CustomerRequirements.

    All fields are optional and share the same validation rules as the full
    CustomerRequirements schema defined in backend.orchestrator.schemas.
    """

    model_config = ConfigDict(extra="forbid")

    # Re-use the same field names; they are all optional in the base model.
    budget_min: Optional[Decimal] = Field(default=None)
    budget_max: Optional[Decimal] = Field(default=None)
    location: Optional[str] = Field(default=None)
    property_type: Optional[str] = Field(default=None)
    configuration: Optional[str] = Field(default=None)
    possession_before: Optional[date] = Field(default=None)
    availability: Optional[str] = Field(default=None)
    purchase_timeline: Optional[str] = Field(
        default=None,
        description=(
            "How soon the customer expects to buy: immediate, "
            "within_3_months, within_6_months, within_12_months, later, "
            "or exploring."
        ),
    )
    visit_readiness: Optional[str] = Field(
        default=None,
        description=(
            "Whether the customer is willing to visit a property: "
            "ready_to_visit, considering, or not_ready."
        ),
    )
    contact_preference: Optional[str] = Field(
        default=None,
        description=(
            "How the customer prefers to be contacted: phone_call, "
            "whatsapp, sms, or email."
        ),
    )

    _purchase_timeline_norm = field_validator(
        "purchase_timeline", mode="before"
    )(normalize_purchase_timeline)

    _visit_readiness_norm = field_validator(
        "visit_readiness", mode="before"
    )(normalize_visit_readiness)

    _contact_preference_norm = field_validator(
        "contact_preference", mode="before"
    )(normalize_contact_preference)

    # Decimal conversion.
    _budget_min_decimal = field_validator(
        "budget_min",
        mode="before",
    )(_ensure_decimal)

    _budget_max_decimal = field_validator(
        "budget_max",
        mode="before",
    )(_ensure_decimal)

    # Whitespace rejection for string fields.
    _ws_location = field_validator(
        "location",
        mode="before",
    )(_reject_whitespace)

    _ws_property_type = field_validator(
        "property_type",
        mode="before",
    )(_reject_whitespace)

    _ws_configuration = field_validator(
        "configuration",
        mode="before",
    )(_reject_whitespace)

    _ws_availability = field_validator(
        "availability",
        mode="before",
    )(_normalize_availability)

    @model_validator(mode="after")
    def _validate_budget(self) -> "UpdateCustomerRequirementsRequest":
        # Non-negative checks.
        if self.budget_min is not None and self.budget_min < 0:
            raise ValueError("budget_min must be non‑negative")

        if self.budget_max is not None and self.budget_max < 0:
            raise ValueError("budget_max must be non‑negative")

        # Ordering check when both are supplied.
        if (
            self.budget_min is not None
            and self.budget_max is not None
            and self.budget_min > self.budget_max
        ):
            raise ValueError("budget_min cannot exceed budget_max")

        return self


# ---------------------------------------------------------------------------
# 4. CreateCallbackRequest
# ---------------------------------------------------------------------------

class CreateCallbackRequest(BaseModel):
    """Input for the create_callback_request tool."""

    model_config = ConfigDict(extra="forbid")

    preferred_contact: str = Field(
        ...,
        description="Preferred contact method",
    )

    preferred_date: date = Field(
        ...,
        description="Preferred date for callback",
    )

    preferred_time: str = Field(
        ...,
        description="Preferred time for callback (HH:MM, 24-hour format)",
    )

    reason: str = Field(
        ...,
        description="User-provided reason for the callback",
    )

    # Reject whitespace-only values.
    _contact_ws = field_validator(
        "preferred_contact",
        mode="before",
    )(_reject_whitespace)

    _reason_ws = field_validator(
        "reason",
        mode="before",
    )(_reject_whitespace)

    _time_ws = field_validator(
        "preferred_time",
        mode="before",
    )(_reject_whitespace)

    # Validate callback time in strict HH:MM 24-hour format.
    @field_validator("preferred_time")
    @classmethod
    def validate_preferred_time(cls, value: str) -> str:
        if not fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError(
                "preferred_time must use HH:MM format"
            )

        return value


# ---------------------------------------------------------------------------
# 5. RegisterLeadRequest
# ---------------------------------------------------------------------------

class RegisterLeadRequest(BaseModel):
    """Input for the register_lead tool.

    Collects customer contact information so a Lead record can be created
    and linked to the current conversation.  At least one of ``customer_name``,
    ``phone``, or ``email`` must be provided.
    """

    model_config = ConfigDict(extra="forbid")

    customer_name: Optional[str] = Field(
        default=None,
        description="Customer's full name",
    )
    phone: Optional[str] = Field(
        default=None,
        description="Customer's phone number",
    )
    email: Optional[str] = Field(
        default=None,
        description="Customer's email address",
    )
    contact_storage_consent: Optional[bool] = Field(
        default=None,
        description=(
            "Set true ONLY after asking and receiving explicit customer permission "
            "to store their contact details for this inquiry."
        ),
    )

    @field_validator("contact_storage_consent", mode="before")
    @classmethod
    def _validate_strict_storage_consent(cls, value: Optional[bool]) -> Optional[bool]:
        if value is None:
            return None
        if not isinstance(value, bool):
            raise ValueError("contact_storage_consent must be a boolean (true or false)")
        return value

    # Reject whitespace-only values.
    _name_ws = field_validator(
        "customer_name",
        mode="before",
    )(_reject_whitespace)

    _phone_ws = field_validator(
        "phone",
        mode="before",
    )(_reject_whitespace)

    _email_ws = field_validator(
        "email",
        mode="before",
    )(_reject_whitespace)

    @model_validator(mode="after")
    def _at_least_one_contact(self) -> "RegisterLeadRequest":
        if not any([self.customer_name, self.phone, self.email]):
            raise ValueError(
                "At least one of customer_name, phone, or email is required"
            )
        return self


# ---------------------------------------------------------------------------
# 6. RecordConsentRequest
# ---------------------------------------------------------------------------

class RecordConsentRequest(BaseModel):
    """Input for the record_consent tool.

    Records the customer's explicit consent (or refusal) for a specific
    consent type.  The agent must ask for consent clearly before calling
    this tool.
    """

    model_config = ConfigDict(extra="forbid")

    consent_type: str = Field(
        ...,
        description=(
            "Type of consent: 'callback_contact' for callback requests, "
            "'contact_storage' for storing contact info, "
            "'marketing_communications' for marketing opt-in"
        ),
    )
    granted: bool = Field(
        ...,
        description="True if the customer granted consent, False if they refused",
    )

    _consent_type_ws = field_validator(
        "consent_type",
        mode="before",
    )(_reject_whitespace)

    @field_validator("consent_type")
    @classmethod
    def _validate_consent_type(cls, value: str) -> str:
        allowed = {
            "contact_storage",
            "callback_contact",
            "marketing_communications",
        }
        if value not in allowed:
            raise ValueError(
                f"consent_type must be one of: {', '.join(sorted(allowed))}"
            )
        return value


# ---------------------------------------------------------------------------
# 7. NearbyAmenitiesRequest
# ---------------------------------------------------------------------------

class NearbyAmenitiesRequest(BaseModel):
    """Input for the nearby_amenities tool.

    Finds nearby points-of-interest around a locality, project, or
    previously displayed property using Geoapify location intelligence
    (with legacy Mappls fallback when configured).
    """

    model_config = ConfigDict(extra="forbid")

    location: Optional[str] = Field(
        default=None,
        min_length=1,
        description=(
            "Locality, landmark, or address to search around, "
            "e.g. 'Whitefield, Bengaluru'. Optional when project_name, "
            "property_reference, or prior location context is used."
        ),
    )

    project_name: Optional[str] = Field(
        default=None,
        min_length=1,
        description=(
            "Specific residential project or building name, "
            "e.g. 'Prestige Shantiniketan'."
        ),
    )

    city: Optional[str] = Field(
        default=None,
        min_length=1,
        description="City name when known, e.g. 'Bengaluru'.",
    )

    property_reference: Optional[str] = Field(
        default=None,
        min_length=1,
        description=(
            "Reference to a previously shown property, such as 'first', "
            "'second', 'property 3', 'last', 'this property', or a property ID."
        ),
    )

    categories: Optional[list[str]] = Field(
        default=None,
        description=(
            "Amenity categories to search for. "
            "Options: hospital, clinic, pharmacy, school, college, university, "
            "metro, railway, bus_stop, supermarket, mall, park, restaurant, "
            "bank, atm, gym. Defaults to a standard real-estate set if omitted."
        ),
    )

    radius: Optional[int] = Field(
        default=3000,
        ge=100,
        le=50000,
        description=(
            "Search radius in metres (default 3000; supported range 100-10000 m "
            "for location intelligence)."
        ),
    )

    limit: Optional[int] = Field(
        default=5,
        ge=1,
        le=10,
        description="Maximum nearby results to return per category (1-10, default 5).",
    )

    use_context: bool = Field(
        default=True,
        description=(
            "Whether to reuse the conversation's previously resolved location "
            "for follow-up amenity/radius queries when no new location is given."
        ),
    )

    # Reject whitespace-only location/project_name/city/property_reference.
    _ws_location = field_validator(
        "location",
        "project_name",
        "city",
        "property_reference",
        mode="before",
    )(_reject_whitespace)

    @model_validator(mode="after")
    def _ensure_location_source(self) -> "NearbyAmenitiesRequest":
        if (
            self.location is None
            and self.project_name is None
            and self.property_reference is None
            and not self.use_context
        ):
            raise ValueError(
                "Provide location, project_name, or property_reference when use_context is false."
            )
        return self


__all__ = [
    "SearchPropertiesRequest",
    "SearchLivePropertiesRequest",
    "GetPropertyDetailsRequest",
    "UpdateCustomerRequirementsRequest",
    "CreateCallbackRequest",
    "RegisterLeadRequest",
    "RecordConsentRequest",
    "NearbyAmenitiesRequest",
]


# ---------------------------------------------------------------------------
# RecommendPropertiesRequest
# ---------------------------------------------------------------------------

class RecommendPropertiesRequest(BaseModel):
    """Input for the recommend_properties tool.

    Ranks properties against *all* of the customer's saved requirements. No
    search criteria are passed: they come from what has been saved.
    """

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(
        default=5,
        ge=1,
        le=10,
        description="How many top matches to return (1-10, default 5).",
    )



class CalculateRouteRequest(BaseModel):
    """Parameters for conversational route calculation."""

    model_config = ConfigDict(extra="forbid")

    property_reference: Optional[str] = Field(
        default=None,
        description="Ordinal or explicit property reference (e.g. 'first', 'second', 'property 16589').",
    )
    origin_address: Optional[str] = Field(default=None, description="Starting address or landmark.")
    origin_lat: Optional[float] = Field(default=None)
    origin_lon: Optional[float] = Field(default=None)
    travel_mode: Literal["driving", "walking", "cycling"] = Field(default="driving")


class EvaluateCommuteRequest(BaseModel):
    """Parameters for multi-destination commute evaluation."""

    model_config = ConfigDict(extra="forbid")

    destination_name: str = Field(..., min_length=1, description="Commute destination name or address.")
    destination_lat: Optional[float] = Field(default=None)
    destination_lon: Optional[float] = Field(default=None)
    travel_mode: Literal["driving", "walking", "cycling"] = Field(default="driving")
    max_duration_minutes: Optional[float] = Field(default=None, ge=1)
