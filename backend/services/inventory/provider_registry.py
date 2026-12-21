# -*- coding: utf-8 -*-
"""The live providers RealtyVoice can use, and their compliance status.

99acres, Magicbricks, NoBroker (through API.SH) and Square Yards (through
Scrappa) have adapters built from the providers' own pages. Housing.com has
only a disabled stub, which never returns data. A successful API response is not proof that
the original portal permits commercial use, so the compliance status below is
a register of what has actually been established, not of what works.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, List, Mapping, Optional

from .base import PropertyProvider
from .errors import InventoryConfigError
from .models import Inventory, ProviderResult, SearchCriteria

logger = logging.getLogger(__name__)


class ComplianceStatus(str, Enum):
    NOT_REVIEWED = "NOT_REVIEWED"
    DOCUMENTATION_VERIFIED = "DOCUMENTATION_VERIFIED"
    COMMERCIAL_PERMISSION_PENDING = "COMMERCIAL_PERMISSION_PENDING"
    APPROVED_FOR_LIMITED_USE = "APPROVED_FOR_LIMITED_USE"
    APPROVED_FOR_PRODUCTION = "APPROVED_FOR_PRODUCTION"
    BLOCKED = "BLOCKED"


@dataclass(frozen=True)
class ProviderSpec:
    key: str                 # stable id, e.g. "99acres"
    portal: str              # the property portal named to the customer
    provider: str            # the data provider that relays it
    config_flag: str         # name of the enable flag in backend.config
    compliance: ComplianceStatus
    adapter_verified: bool   # an adapter built from verified documentation exists
    notes: str = ""


PROVIDER_SPECS: Mapping[str, ProviderSpec] = {
    "99acres": ProviderSpec(
        "99acres", "99acres", "API.SH", "PROVIDER_99ACRES_ENABLED",
        ComplianceStatus.COMMERCIAL_PERMISSION_PENDING, True,
        "API.SH documentation verified (endpoint, credits, errors, cache). "
        "API.SH terms reported to allow storing and showing factual fields; "
        "99acres' own permission and written API.SH confirmation are pending.",
    ),
    "magicbricks": ProviderSpec(
        "magicbricks", "Magicbricks", "API.SH", "PROVIDER_MAGICBRICKS_ENABLED",
        ComplianceStatus.DOCUMENTATION_VERIFIED, True,
        "Built from the API.SH Magicbricks page (endpoint, key header, response "
        "fields, 1 credit per search). Optional request parameter names are inferred "
        "from the response echo; results are re-checked locally. Never run against "
        "a live account. API.SH states Magicbricks has no official data API; "
        "Magicbricks' own permission is not established.",
    ),
    "housing": ProviderSpec(
        "housing", "Housing.com", "Scrappa", "PROVIDER_HOUSING_ENABLED",
        ComplianceStatus.DOCUMENTATION_VERIFIED, True,
        "HousingComProvider built from verified Scrappa Housing.com API documentation: "
        "GET /api/housing-com/search with X-API-KEY; required parameters service (buy/rent) "
        "and city; optional location, price_min, price_max, bedrooms (1rk,1-5,5+), "
        "property_type (apartment, independent_house, independent_floor, studio, duplex, "
        "penthouse, villa), furnishing (rent only), page; response envelope data.listings[] "
        "with nested price, area, location objects; pagination via data.page, data.has_more, "
        "data.total_count; 1 credit per search; HTTP 404/422/503 are non-billable. "
        "Housing.com's own commercial permission is not established; Scrappa API access "
        "does not imply Housing.com authorization. Offline adapter tests pass; live validation "
        "pending in Phase 6F.",
    ),
    "nobroker": ProviderSpec(
        "nobroker", "NoBroker", "API.SH", "PROVIDER_NOBROKER_ENABLED",
        ComplianceStatus.DOCUMENTATION_VERIFIED, True,
        "Request parameters (city, location, kind=buy, page) are verified from "
        "the API.SH NoBroker documentation. Owner contacts are never returned. "
        "Not yet smoke-tested against a live account; NoBroker has no official "
        "public developer API, and commercial/production permission is not "
        "independently established.",
    ),
    "squareyards": ProviderSpec(
        "squareyards", "Square Yards", "Scrappa", "PROVIDER_SQUAREYARDS_ENABLED",
        ComplianceStatus.DOCUMENTATION_VERIFIED, True,
        "Built from the Scrappa Square Yards page (city, category, bedrooms, "
        "min_price, max_price from its example request). Needs SCRAPPA_API_KEY. "
        "The locality filter needs an id from a separate call, so the search is "
        "city-wide and the place is filtered locally; the per-call credit cost "
        "is not stated. Scrappa says it is not affiliated with Square Yards. "
        "Never run against a live account.",
    ),
}


class StubProvider(PropertyProvider):
    """A disabled adapter. It never calls anything and never returns listings."""

    inventory = Inventory.LIVE

    def __init__(self, spec: ProviderSpec) -> None:
        self.spec = spec
        self.source_name = f"stub_{spec.key}"

    async def search(self, criteria: SearchCriteria) -> ProviderResult:
        raise InventoryConfigError(
            f"the {self.spec.portal} adapter is not available: its provider "
            "documentation and terms have not been verified"
        )


def enabled_keys() -> List[str]:
    """Provider keys switched on in configuration, in registry order."""
    from backend import config

    return [
        key for key, spec in PROVIDER_SPECS.items()
        if getattr(config, spec.config_flag, False)
    ]


def build_providers(
    factories: Optional[Mapping[str, Callable[[], PropertyProvider]]] = None,
) -> Dict[str, PropertyProvider]:
    """One provider per enabled key: the real adapter when one exists, else a stub.

    ``factories`` maps a key to a callable that builds its verified adapter.
    """
    factories = factories or {}
    providers: Dict[str, PropertyProvider] = {}
    for key in enabled_keys():
        spec = PROVIDER_SPECS[key]
        if spec.adapter_verified and key in factories:
            providers[key] = factories[key]()
        else:
            providers[key] = StubProvider(spec)
        if spec.compliance is not ComplianceStatus.APPROVED_FOR_PRODUCTION:
            logger.warning(
                "provider %s is enabled with compliance status %s",
                key, spec.compliance.value,
            )
    return providers


def register_summary() -> List[dict]:
    """The compliance register as plain data (no secrets)."""
    from backend import config

    return [
        {
            "provider_key": spec.key,
            "portal": spec.portal,
            "provider": spec.provider,
            "enabled": bool(getattr(config, spec.config_flag, False)),
            "adapter_verified": spec.adapter_verified,
            "compliance_status": spec.compliance.value,
            "notes": spec.notes,
        }
        for spec in PROVIDER_SPECS.values()
    ]
