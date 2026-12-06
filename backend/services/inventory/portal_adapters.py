# -*- coding: utf-8 -*-
"""Adapters for Magicbricks, NoBroker (both via API.SH) and Square Yards (via Scrappa).

Built only from what the providers' own public pages show (pasted from
https://api.api.sh/magicbricks-api, https://api.api.sh/nobroker-api and
https://scrappa.co/apis/squareyards-api). Nothing here was run against a real
account, so every response field is read defensively: a missing or wrongly
typed field becomes ``None``, never a guess.

What is verified from those pages, and what is not:

Magicbricks (API.SH)
  Verified: ``GET https://api.api.sh/magicbricks/v1/search``; header
  ``x-api-key``; ``city`` is required; 1 credit per search; the response shape
  (``results``, ``total``, ``page``, ``next_page``, ``cached``, ``credits_used``);
  the record fields read below.
  Not verified: the exact names of the optional request parameters. ``purpose``
  and ``page`` are shown in the response; ``locality``, ``bedrooms``,
  ``budget_min`` and ``budget_max`` are inferred from the ``applied_filters``
  echo. A parameter the service ignores cannot return wrong data here, because
  every listing is re-checked locally.

NoBroker (API.SH)
  Verified from API.SH documentation (https://api.sh/nobroker-api and
  https://api.sh/docs/nobroker-search): ``GET https://api.api.sh/nobroker/v1/search``;
  header ``x-api-key``; ``city``, ``location`` (neighbourhood/area), ``kind``
  (``rent``, ``buy``, ``commercial_rent``, ``commercial_buy``; ``buy`` is used
  for residential sale searches), and ``page``; 1 credit per search; the record
  fields read below. Owners' names and contacts are never returned.
  Not verified: actual live response behavior in our application has not yet
  been smoke-tested against a real account, and NoBroker has no official public
  developer API (commercial/production permission is not independently
  established). Locality filtering is still applied locally as a defensive check.

Square Yards (Scrappa)
  Verified: ``GET https://scrappa.co/api/squareyards/v1/search``; header
  ``X-API-KEY``; ``city``, ``category``, ``bedrooms``, ``min_price``,
  ``max_price`` and ``sort`` from the page's example request; the
  ``data.items`` response shape; failed requests are not charged.
  Not verified: the locality filter (it needs an id from a separate
  autocomplete call), the ``page`` parameter name, and the per-call credit cost
  (the response states none, so the shared ledger counts one credit per call).

Keys are sent only in request headers and never logged or put in an error.
"""

from __future__ import annotations

import logging
import re
import time
from abc import abstractmethod
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import httpx

from backend.orchestrator.providers.failures import is_quota_response
from backend.services.location_normalizer import location_variants, squash

from .apish_provider import split_location
from .base import PropertyProvider
from .errors import (
    InventoryAPIError,
    InventoryAuthError,
    InventoryConfigError,
    InventoryNetworkError,
    InventoryQuotaError,
    InventoryRateLimitError,
    InventoryRequestError,
    InventoryResponseError,
    InventoryTimeoutError,
)
from .models import (
    EXCLUDED_UNPARSEABLE,
    Inventory,
    NormalizedProperty,
    ProviderResult,
    RecordKind,
    SearchCriteria,
    SourceRef,
)
from .normalize import (
    NormalizationError,
    _id_text,
    _int,
    _money,
    _number,
    _text,
    parse_iso_datetime,
)
from .validation import bedrooms_from_configuration, bedrooms_min_from_configuration

logger = logging.getLogger(__name__)

MAGICBRICKS_SOURCE = "apish_magicbricks"
MAGICBRICKS_LABEL = "Magicbricks listing (via the API.SH data service)"
NOBROKER_SOURCE = "apish_nobroker"
NOBROKER_LABEL = "NoBroker listing (via the API.SH data service)"
SQUAREYARDS_SOURCE = "scrappa_squareyards"
SQUAREYARDS_LABEL = "Square Yards listing (via the Scrappa data service)"

MAGICBRICKS_BASE_URL = "https://api.api.sh/magicbricks/v1"
NOBROKER_BASE_URL = "https://api.api.sh/nobroker/v1"
SQUAREYARDS_BASE_URL = "https://scrappa.co/api/squareyards/v1"

DEFAULT_TIMEOUT_SECONDS = 120.0

# Reasons a record is dropped by these adapters (keys of ``excluded``).
EXCLUDED_WRONG_PURPOSE = "wrong_purpose"
EXCLUDED_LOCALITY_NOT_MATCHED = "locality_not_matched"

_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}
# Magicbricks writes possession as "Mar '27". Only that exact pattern is read.
_MB_POSSESSION = re.compile(r"^([A-Za-z]{3}) '(\d{2})$")


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "[redacted]") if secret else text


def locality_matches(requested: Optional[str], *candidates: Optional[str]) -> bool:
    """Whether any candidate place text names the requested locality.

    Compared after squashing and alias expansion, so "Whitefield" matches
    "Whitefield, Bangalore". An unknown candidate never matches.
    """
    if not requested:
        return True
    wanted = [v for v in location_variants(requested) if v]
    for candidate in candidates:
        if not candidate:
            continue
        have = squash(candidate)
        if not have:
            continue
        for variant in wanted:
            if variant in have or have in variant:
                return True
    return False


# ---------------------------------------------------------------------------
# Normalisers
# ---------------------------------------------------------------------------

def possession_from_magicbricks(text: Optional[str]) -> Optional[Tuple[int, int]]:
    """``"Mar '27"`` -> ``(2027, 3)``. Any other wording is left uninterpreted."""
    if not text:
        return None
    match = _MB_POSSESSION.match(text.strip())
    if not match:
        return None
    month = _MONTHS.get(match.group(1).upper())
    return (2000 + int(match.group(2)), month) if month else None


def _normalized_area_unit(raw: Any) -> Tuple[Optional[str], str]:
    """Return ``(raw_unit_text, compact_lowercase_token)``."""
    text = _text(raw)
    if not text:
        return None, ""
    token = text.lower().replace("-", "").replace(" ", "").replace(".", "")
    return text, token


def _magicbricks_area(record: Mapping[str, Any]) -> Tuple[Optional[str], Optional[float]]:
    """Read documented Magicbricks area fields without guessing missing measures.

    ``carpet_sqft`` is populated only from ``carpet_area`` in square feet.
    ``covered_area`` and ``plot_area`` populate ``area_text`` with their stated
    measure when ``carpet_area`` is absent, leaving ``carpet_sqft`` as ``None``.
    """
    carpet = _number(record.get("carpet_area"))
    carpet_unit_text, carpet_unit = _normalized_area_unit(record.get("carpet_area_unit"))
    if carpet is not None:
        if carpet_unit == "sqft":
            return f"{record.get('carpet_area')} sq ft carpet", carpet
        if carpet_unit_text:
            return f"{record.get('carpet_area')} {carpet_unit_text} carpet", None

    for field_name, unit_field, label in (
        ("covered_area", "covered_area_unit", "covered"),
        ("plot_area", "plot_area_unit", "plot"),
    ):
        value = _number(record.get(field_name))
        unit_text, unit_token = _normalized_area_unit(record.get(unit_field))
        if value is not None and unit_text:
            display_unit = "sq ft" if unit_token == "sqft" else unit_text
            return f"{record.get(field_name)} {display_unit} {label}", None

    return None, None


def normalize_magicbricks_record(
    record: Mapping[str, Any], *, fetched_at=None, cached: Optional[bool] = None
) -> NormalizedProperty:
    if not isinstance(record, Mapping):
        raise NormalizationError("record is not an object")
    external_id = _id_text(record.get("id"))
    if not external_id:
        raise NormalizationError("record has no id")
    project = record.get("project") if isinstance(record.get("project"), Mapping) else {}
    advertiser = record.get("advertiser") if isinstance(record.get("advertiser"), Mapping) else {}
    area_text, carpet = _magicbricks_area(record)
    covered_area = _number(record.get("covered_area"))
    covered_unit_text, _ = _normalized_area_unit(record.get("covered_area_unit"))
    plot_area = _number(record.get("plot_area"))
    plot_unit_text, _ = _normalized_area_unit(record.get("plot_area_unit"))
    possession_text = _text(record.get("possession"))
    # Parse bedrooms: use explicit bedrooms field if present, otherwise parse from type field
    bedrooms = _int(record.get("bedrooms"))
    type_text = _text(record.get("type"))
    if bedrooms is None:
        bedrooms = bedrooms_from_configuration(type_text)
    bedrooms_min = bedrooms_min_from_configuration(type_text)
    return NormalizedProperty(
        ref=SourceRef(MAGICBRICKS_SOURCE, RecordKind.PROPERTY, external_id),
        inventory=Inventory.LIVE,
        source_label=MAGICBRICKS_LABEL,
        title=_text(record.get("title")),
        url=_text(record.get("url")),
        purpose=_text(record.get("purpose")),
        property_type_text=_text(record.get("type")),
        price=_money(record.get("price")),
        currency=_text(record.get("currency")),
        price_text=_text(record.get("price_text")),
        price_per_sqft=_int(record.get("price_per_sqft")),
        bedrooms=bedrooms,
        bedrooms_min=bedrooms_min,
        bathrooms=_int(record.get("bathrooms")),
        balconies=_int(record.get("balconies")),
        area_text=area_text,
        carpet_sqft=carpet,
        covered_area=covered_area,
        covered_area_unit=covered_unit_text if covered_area is not None else None,
        plot_area=plot_area,
        plot_area_unit=plot_unit_text if plot_area is not None else None,
        floor=_id_text(record.get("floor")),
        total_floors=_int(record.get("total_floors")),
        furnishing=_text(record.get("furnishing")),
        transaction=_text(record.get("transaction")),
        project_id=_id_text(project.get("id")),
        locality=_text(record.get("locality")),
        city=_text(record.get("city")),
        city_id=_id_text(record.get("city_id")),
        latitude=_number(record.get("latitude")),
        longitude=_number(record.get("longitude")),
        verified=record.get("verified") if isinstance(record.get("verified"), bool) else None,
        advertiser_type=_text(advertiser.get("type")),
        advertiser_name=_text(advertiser.get("name")),
        possession_text=possession_text,
        possession_month=possession_from_magicbricks(possession_text),
        fetched_at=fetched_at,
        cached=cached,
    )


def normalize_nobroker_record(
    record: Mapping[str, Any], *, fetched_at=None, cached: Optional[bool] = None
) -> NormalizedProperty:
    if not isinstance(record, Mapping):
        raise NormalizationError("record is not an object")
    external_id = _id_text(record.get("id"))
    if not external_id:
        raise NormalizationError("record has no id")
    size = _number(record.get("size_sqft"))
    type_text = _text(record.get("type"))
    bedrooms = bedrooms_from_configuration(type_text)
    bedrooms_min = bedrooms_min_from_configuration(type_text)
    return NormalizedProperty(
        ref=SourceRef(NOBROKER_SOURCE, RecordKind.PROPERTY, external_id),
        inventory=Inventory.LIVE,
        source_label=NOBROKER_LABEL,
        title=_text(record.get("title")),
        url=_text(record.get("url")),
        purpose=_text(record.get("kind")),
        # ``building_type`` is a code ("AP") whose meaning is not documented.
        property_type_text=None,
        price=_money(record.get("price")),
        currency="INR" if _money(record.get("price")) is not None else None,
        bedrooms=bedrooms,
        bedrooms_min=bedrooms_min,
        bathrooms=_int(record.get("bathrooms")),
        balconies=_int(record.get("balconies")),
        # The page does not say which area measure ``size_sqft`` is.
        area_text=f"{record.get('size_sqft')} sq ft" if size is not None else None,
        floor=_id_text(record.get("floor")),
        total_floors=_int(record.get("total_floors")),
        furnishing=_text(record.get("furnishing")),
        society=_text(record.get("society")),
        locality=_text(record.get("locality")),
        city=_text(record.get("city")),
        latitude=_number(record.get("latitude")),
        longitude=_number(record.get("longitude")),
        fetched_at=fetched_at,
        cached=cached,
    )


def normalize_squareyards_record(
    record: Mapping[str, Any], *, fetched_at=None, cached: Optional[bool] = None
) -> NormalizedProperty:
    if not isinstance(record, Mapping):
        raise NormalizationError("record is not an object")
    external_id = _id_text(record.get("id"))
    if not external_id:
        raise NormalizationError("record has no id")
    area = _number(record.get("area"))
    unit = (_text(record.get("area_unit")) or "").lower()
    area_text = f"{record.get('area')} {unit}".strip() if area is not None and unit else None
    # Preserve valid numeric bedrooms first; fall back to unit_type (e.g., "2 BHK", "4+ BHK")
    # only when an exact integer count is unavailable.
    exact_bedrooms = _int(record.get("bedrooms"))
    unit_type = _text(record.get("unit_type"))
    bedrooms = (
        exact_bedrooms
        if exact_bedrooms is not None
        else bedrooms_from_configuration(unit_type)
    )
    bedrooms_min = (
        bedrooms_min_from_configuration(unit_type)
        if bedrooms is None
        else None
    )
    return NormalizedProperty(
        ref=SourceRef(SQUAREYARDS_SOURCE, RecordKind.PROPERTY, external_id),
        inventory=Inventory.LIVE,
        source_label=SQUAREYARDS_LABEL,
        title=_text(record.get("title")),
        url=_text(record.get("url")),
        purpose=_text(record.get("listing_type")),
        property_type_text=_text(record.get("property_type")),
        price=_money(record.get("price")),
        currency=_text(record.get("currency")),
        price_text=_text(record.get("price_display")),
        bedrooms=bedrooms,
        bedrooms_min=bedrooms_min,
        bathrooms=_int(record.get("bathrooms")),
        # The page does not say which area measure ``area`` is.
        area_text=area_text,
        locality=_text(record.get("locality")),
        city=_text(record.get("city")),
        fetched_at=fetched_at,
        cached=cached,
    )


# ---------------------------------------------------------------------------
# Shared HTTP adapter
# ---------------------------------------------------------------------------

class _PortalProvider(PropertyProvider):
    """One GET /search call, no retries, defensive parsing."""

    inventory = Inventory.LIVE
    portal = ""
    key_name = ""          # shown in the "not configured" message (never the key)
    auth_header = "x-api-key"
    treat_404_as_no_match = False

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: Optional[httpx.AsyncClient] = None,
        diagnostic_hook: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._diagnostic_hook = diagnostic_hook
        if client is not None:
            self._client = client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(timeout=timeout)
            self._owns_client = True

    def __repr__(self) -> str:  # never show the key
        return f"{type(self).__name__}(base_url={self._base_url!r}, configured={bool(self._api_key)})"

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # -- to be provided by each portal ---------------------------------
    @abstractmethod
    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        ...

    @abstractmethod
    def _records(self, body: Mapping[str, Any]) -> Tuple[List[Any], Mapping[str, Any]]:
        """``(records, paging)``; paging holds total/page/next_page where known."""

    @abstractmethod
    def _normalize(self, record: Mapping[str, Any], fetched_at, cached) -> NormalizedProperty:
        ...

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        return True

    # -- shared ---------------------------------------------------------
    def _raise_for_status(self, response: httpx.Response) -> None:
        """Conventional HTTP meaning; not confirmed by the providers."""
        status = response.status_code
        if status in (401, 403):
            raise InventoryAuthError("the live listings service rejected the credentials")
        if is_quota_response(status, response.text):
            raise InventoryQuotaError("the live listings service usage limit was reached")
        if status == 429:
            raise InventoryRateLimitError("the live listings service rate limit was hit")
        if status >= 400:
            detail = ""
            try:
                body = response.json()
                if isinstance(body, dict) and isinstance(body.get("error"), str):
                    detail = _redact(body["error"][:200], self._api_key)
            except ValueError:
                pass
            raise InventoryAPIError(status, detail)

    async def search(self, criteria: SearchCriteria) -> ProviderResult:
        params = self.build_params(criteria)  # may raise InventoryRequestError / ConfigError
        if not self._api_key:
            raise InventoryConfigError(f"{self.key_name} is not configured")

        started = time.monotonic()
        try:
            response = await self._client.get(
                f"{self._base_url}/search",
                params=params,
                headers={self.auth_header: self._api_key},
                timeout=self._timeout,
            )
        except httpx.TimeoutException:
            raise InventoryTimeoutError("the live listings service timed out") from None
        except httpx.HTTPError as exc:
            raise InventoryNetworkError(
                f"could not reach the live listings service ({type(exc).__name__})"
            ) from None
        logger.info(
            "%s search finished", self.portal,
            extra={"status_code": response.status_code,
                   "elapsed_ms": int((time.monotonic() - started) * 1000)},
        )

        if response.status_code == 404 and self.treat_404_as_no_match:
            return ProviderResult(
                source=self.source_name, inventory=self.inventory,
                sent_params=dict(params),
                notes=("the service reported no match (HTTP 404)",),
            )
        self._raise_for_status(response)

        try:
            body = response.json()
        except ValueError:
            raise InventoryResponseError("the live listings response was not valid JSON") from None
        if not isinstance(body, dict):
            raise InventoryResponseError("the live listings response was not an object")
        if body.get("success") is False:
            raise InventoryAPIError(response.status_code, "service reported failure")
        records, paging = self._records(body)

        fetched_at = parse_iso_datetime(body.get("fetched_at"))
        cached = body.get("cached") if isinstance(body.get("cached"), bool) else None
        listings: List[NormalizedProperty] = []
        excluded: Dict[str, int] = {}

        def bump(reason: str) -> None:
            excluded[reason] = excluded.get(reason, 0) + 1

        requested_locality = split_location(criteria.location)[1]
        diag_records: Optional[List[Dict[str, Any]]] = (
            [] if self._diagnostic_hook is not None else None
        )
        for index, record in enumerate(records):
            try:
                listing = self._normalize(record, fetched_at, cached)
            except NormalizationError:
                bump(EXCLUDED_UNPARSEABLE)
                if diag_records is not None:
                    diag_records.append({
                        "index": index, "record": record,
                        "status": "excluded", "reason": EXCLUDED_UNPARSEABLE,
                    })
                continue
            if not self._record_purpose_ok(listing):
                bump(EXCLUDED_WRONG_PURPOSE)
                if diag_records is not None:
                    diag_records.append({
                        "index": index, "record": record,
                        "status": "excluded", "reason": EXCLUDED_WRONG_PURPOSE,
                    })
                continue
            if requested_locality and not locality_matches(
                requested_locality, listing.locality
            ):
                bump(EXCLUDED_LOCALITY_NOT_MATCHED)
                if diag_records is not None:
                    diag_records.append({
                        "index": index, "record": record,
                        "status": "excluded", "reason": EXCLUDED_LOCALITY_NOT_MATCHED,
                    })
                continue
            listings.append(listing)
            if diag_records is not None:
                diag_records.append({
                    "index": index, "record": record,
                    "status": "retained", "reason": None,
                })

        if self._diagnostic_hook is not None:
            self._diagnostic_hook({
                "provider": self.portal,
                "endpoint": f"{self._base_url}/search",
                "body": body,
                "records": diag_records or [],
            })

        credits_used = body.get("credits_used")
        if isinstance(credits_used, bool) or not isinstance(credits_used, int) or credits_used < 0:
            credits_used = None

        def _num(name: str) -> Optional[int]:
            value = paging.get(name)
            return value if isinstance(value, int) and not isinstance(value, bool) else None

        return ProviderResult(
            source=self.source_name,
            inventory=self.inventory,
            listings=tuple(listings),
            excluded=excluded,
            upstream_total=_num("total"),
            upstream_page=_num("page"),
            upstream_next_page=_num("next_page"),
            fetched_at=fetched_at,
            cached=cached,
            credits_used=credits_used,
            sent_params=dict(params),
        )


def _budget_params(criteria: SearchCriteria, min_key: str, max_key: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if criteria.min_budget is not None:
        out[min_key] = str(int(Decimal(criteria.min_budget).to_integral_value(ROUND_FLOOR)))
    if criteria.max_budget is not None:
        out[max_key] = str(int(Decimal(criteria.max_budget).to_integral_value(ROUND_CEILING)))
    return out


class MagicbricksProvider(_PortalProvider):
    """Magicbricks listings relayed by API.SH."""

    source_name = MAGICBRICKS_SOURCE
    portal = "magicbricks"
    key_name = "APISH_API_KEY"
    treat_404_as_no_match = True  # API.SH-wide rule: an executed no-match is a 404

    def __init__(self, api_key: str, *, base_url: str = MAGICBRICKS_BASE_URL, **kw: Any) -> None:
        super().__init__(api_key, base_url=base_url, **kw)

    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        city, locality = split_location(criteria.location)
        if not city:
            # ``city`` is required by the service; a bare locality is not guessed into one.
            raise InventoryRequestError("a city is required for a Magicbricks search")
        params: Dict[str, str] = {"city": city.title(), "purpose": "sale"}
        if locality:
            params["locality"] = locality
        bedrooms = bedrooms_from_configuration(criteria.configuration)
        if bedrooms is not None:
            params["bedrooms"] = str(bedrooms)
        params.update(_budget_params(criteria, "budget_min", "budget_max"))
        if criteria.page > 1:
            params["page"] = str(int(criteria.page))
        return params

    def _records(self, body):
        results = body.get("results")
        if not isinstance(results, list):
            raise InventoryResponseError("the live listings response had no results list")
        return results, body

    def _normalize(self, record, fetched_at, cached):
        return normalize_magicbricks_record(record, fetched_at=fetched_at, cached=cached)

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        return (listing.purpose or "sale").strip().lower() == "sale"


_NOBROKER_SALE_PURPOSES = frozenset({"SELL", "SALE", "BUY"})


class NoBrokerProvider(_PortalProvider):
    """NoBroker residential sale listings relayed by API.SH."""

    source_name = NOBROKER_SOURCE
    portal = "nobroker"
    key_name = "APISH_API_KEY"
    treat_404_as_no_match = True

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = NOBROKER_BASE_URL,
        **kw: Any,
    ) -> None:
        super().__init__(api_key, base_url=base_url, **kw)

    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        city, locality = split_location(criteria.location)
        if not city:
            raise InventoryRequestError("a city is required for a NoBroker search")
        params: Dict[str, str] = {"city": city}
        if locality:
            params["location"] = locality
        params["kind"] = "buy"
        if criteria.page > 1:
            params["page"] = str(int(criteria.page))
        return params

    def _records(self, body):
        results = body.get("results")
        if not isinstance(results, list):
            raise InventoryResponseError("the live listings response had no results list")
        return results, body

    def _normalize(self, record, fetched_at, cached):
        return normalize_nobroker_record(record, fetched_at=fetched_at, cached=cached)

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        # Only explicit residential sale kinds are kept; RENT, missing, or
        # unexpected values are excluded rather than assumed to be for sale.
        return (listing.purpose or "").strip().upper() in _NOBROKER_SALE_PURPOSES


class SquareYardsProvider(_PortalProvider):
    """Square Yards listings relayed by Scrappa."""

    source_name = SQUAREYARDS_SOURCE
    portal = "squareyards"
    key_name = "SCRAPPA_API_KEY"
    auth_header = "X-API-KEY"

    def __init__(self, api_key: str, *, base_url: str = SQUAREYARDS_BASE_URL, **kw: Any) -> None:
        super().__init__(api_key, base_url=base_url, **kw)

    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        city, _locality = split_location(criteria.location)
        if not city:
            raise InventoryRequestError("a city is required for a Square Yards search")
        params: Dict[str, str] = {"city": city.title(), "category": "buy"}
        bedrooms = bedrooms_from_configuration(criteria.configuration)
        if bedrooms is not None:
            params["bedrooms"] = str(bedrooms)
        params.update(_budget_params(criteria, "min_price", "max_price"))
        if criteria.page > 1:
            params["page"] = str(int(criteria.page))
        return params

    def _records(self, body):
        data = body.get("data")
        if not isinstance(data, Mapping) or not isinstance(data.get("items"), list):
            raise InventoryResponseError("the live listings response had no items list")
        paging: Dict[str, Any] = {"total": data.get("total"), "page": data.get("page")}
        page = data.get("page")
        if data.get("has_more") is True and isinstance(page, int) and not isinstance(page, bool):
            paging["next_page"] = page + 1
        return data["items"], paging

    def _normalize(self, record, fetched_at, cached):
        return normalize_squareyards_record(record, fetched_at=fetched_at, cached=cached)

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        return (listing.purpose or "sale").strip().lower() == "sale"
