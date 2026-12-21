# -*- coding: utf-8 -*-
"""Asynchronous Geoapify Forward Geocoding v1 and Places v2 provider."""

from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from .categories import normalize_amenity_category
from .models import (
    GeocodedLocation,
    LocationAuthError,
    LocationNetworkError,
    LocationPrecision,
    LocationRateLimitError,
    LocationResponseError,
    LocationTimeoutError,
    NearbyPlace,
    redact_secrets,
    validate_coordinates,
    validate_distance,
)

logger = logging.getLogger(__name__)


class _CredentialRedactionFilter(logging.Filter):
    """Ensure httpx/httpcore logs never emit apiKey or access_token query params."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(a) if isinstance(a, str) else a for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (redact_secrets(v) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
        return True


def _install_httpx_redaction() -> None:
    for name in ("httpx", "httpcore"):
        lg = logging.getLogger(name)
        if not any(isinstance(f, _CredentialRedactionFilter) for f in lg.filters):
            lg.addFilter(_CredentialRedactionFilter())


_install_httpx_redaction()

GEOCODE_ENDPOINT = "https://api.geoapify.com/v1/geocode/search"
PLACES_ENDPOINT = "https://api.geoapify.com/v2/places"

DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_RADIUS_METERS = 3000
MIN_RADIUS_METERS = 100
MAX_RADIUS_METERS = 10000
DEFAULT_GEOCODE_LIMIT = 5
DEFAULT_PLACES_LIMIT = 10


class GeoapifyProvider:
    """Async HTTP client for Geoapify Forward Geocoding v1 and Places v2."""

    provider_name = "geoapify"

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_radius_meters: int = MAX_RADIUS_METERS,
        client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("api_key is required for GeoapifyProvider")
        self._api_key = api_key.strip()
        self._timeout = float(timeout)
        self._max_radius_meters = max(MIN_RADIUS_METERS, int(max_radius_meters))
        if client is not None:
            self._client = client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(timeout=self._timeout)
            self._owns_client = True

    async def __aenter__(self) -> "GeoapifyProvider":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _safe_err(self, text: Any) -> str:
        return redact_secrets(str(text or ""), self._api_key)

    async def _get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        """Execute a GET request against a fixed trusted Geoapify endpoint."""
        try:
            response = await self._client.get(url, params=params, timeout=self._timeout)
        except httpx.TimeoutException as exc:
            logger.warning("Geoapify request timed out (%s)", url)
            raise LocationTimeoutError("Geoapify request timed out.") from exc
        except httpx.RequestError as exc:
            logger.warning("Geoapify network failure (%s): %s", url, type(exc).__name__)
            raise LocationNetworkError(
                f"Geoapify network failure: {self._safe_err(type(exc).__name__)}"
            ) from exc

        status = response.status_code
        if status in (401, 403):
            raise LocationAuthError("Geoapify authentication failed.")
        if status == 429:
            raise LocationRateLimitError("Geoapify rate limit exceeded.")
        if status == 400:
            raise LocationResponseError("Geoapify rejected request parameters (HTTP 400).", status_code=400)
        if status >= 500:
            raise LocationResponseError(f"Geoapify server error (HTTP {status}).", status_code=status)
        if status >= 400:
            raise LocationResponseError(f"Geoapify HTTP error {status}.", status_code=status)

        try:
            payload = response.json()
        except Exception as exc:
            raise LocationResponseError("Geoapify returned malformed JSON.", status_code=status) from exc

        if not isinstance(payload, dict):
            raise LocationResponseError("Geoapify returned unexpected JSON structure.", status_code=status)
        return payload

    async def geocode(
        self,
        text: str,
        *,
        country_code: str = "in",
        limit: int = DEFAULT_GEOCODE_LIMIT,
    ) -> list[GeocodedLocation]:
        """Forward-geocode a location, street, project, or address."""
        clean_text = (text or "").strip()
        if not clean_text:
            raise ValueError("Geocoding query text must not be empty.")
        safe_limit = max(1, min(int(limit), 20))
        clean_cc = (country_code or "in").strip().lower()

        params: dict[str, Any] = {
            "text": clean_text,
            "filter": f"countrycode:{clean_cc}",
            "format": "json",
            "limit": safe_limit,
            "apiKey": self._api_key,
        }
        payload = await self._get_json(GEOCODE_ENDPOINT, params)
        raw_results = payload.get("results")
        if raw_results is None:
            return []
        if not isinstance(raw_results, list):
            raise LocationResponseError("Geoapify geocoding 'results' must be a list.")

        candidates: list[GeocodedLocation] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            lat, lon = validate_coordinates(item.get("lat"), item.get("lon"))
            rank = item.get("rank") if isinstance(item.get("rank"), dict) else {}
            raw_conf = rank.get("confidence")
            conf: Optional[float] = None
            if raw_conf is not None and not isinstance(raw_conf, bool):
                try:
                    conf_f = float(raw_conf)
                    if conf_f == conf_f:  # finite check
                        conf = conf_f
                except (TypeError, ValueError):
                    conf = None

            candidates.append(
                GeocodedLocation(
                    formatted_address=_opt_str(item.get("formatted")),
                    latitude=lat,
                    longitude=lon,
                    name=_opt_str(item.get("name")),
                    city=_opt_str(item.get("city")),
                    state=_opt_str(item.get("state")),
                    country=_opt_str(item.get("country")),
                    postcode=_opt_str(item.get("postcode")),
                    locality=_opt_str(item.get("suburb") or item.get("district")),
                    result_type=_opt_str(item.get("result_type")),
                    match_type=_opt_str(rank.get("match_type")),
                    confidence=conf,
                    provider=self.provider_name,
                    provider_place_id=_opt_str(item.get("place_id")),
                    precision=LocationPrecision.UNKNOWN,
                )
            )
        return candidates

    async def nearby_places(
        self,
        latitude: float,
        longitude: float,
        *,
        category: str,
        radius_meters: int = DEFAULT_RADIUS_METERS,
        limit: int = DEFAULT_PLACES_LIMIT,
    ) -> list[NearbyPlace]:
        """Search nearby places around (latitude, longitude) using Geoapify Places v2.

        Note: Geoapify circle filter and proximity bias expect longitude before latitude.
        """
        lat, lon = validate_coordinates(latitude, longitude)
        if lat is None or lon is None:
            raise ValueError("Valid finite latitude and longitude are required.")

        spec = normalize_amenity_category(category)
        clamped_radius = max(MIN_RADIUS_METERS, min(int(radius_meters), self._max_radius_meters))
        safe_limit = max(1, min(int(limit), 50))

        params: dict[str, Any] = {
            "categories": spec.geoapify_category,
            "filter": f"circle:{lon},{lat},{clamped_radius}",
            "bias": f"proximity:{lon},{lat}",
            "limit": safe_limit,
            "apiKey": self._api_key,
        }
        payload = await self._get_json(PLACES_ENDPOINT, params)
        features = payload.get("features")
        if features is None:
            return []
        if not isinstance(features, list):
            raise LocationResponseError("Geoapify places 'features' must be a list.")

        places: list[NearbyPlace] = []
        for feat in features:
            if not isinstance(feat, dict):
                continue
            props = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
            geom = feat.get("geometry") if isinstance(feat.get("geometry"), dict) else {}
            coords = geom.get("coordinates")

            p_lat: Optional[float] = None
            p_lon: Optional[float] = None
            if isinstance(coords, (list, tuple)) and len(coords) >= 2:
                # GeoJSON order is [longitude, latitude]
                p_lat, p_lon = validate_coordinates(coords[1], coords[0])
            if p_lat is None or p_lon is None:
                p_lat, p_lon = validate_coordinates(props.get("lat"), props.get("lon"))

            dist = validate_distance(props.get("distance"))
            places.append(
                NearbyPlace(
                    name=_opt_str(props.get("name") or props.get("address_line1")),
                    category=spec.canonical,
                    address=_opt_str(props.get("formatted") or props.get("address_line2")),
                    latitude=p_lat,
                    longitude=p_lon,
                    distance_meters=dist,
                    provider=self.provider_name,
                    provider_place_id=_opt_str(props.get("place_id")),
                )
            )
        return places


def _opt_str(val: Any) -> Optional[str]:
    if not isinstance(val, str):
        return None
    s = val.strip()
    return s if s else None
