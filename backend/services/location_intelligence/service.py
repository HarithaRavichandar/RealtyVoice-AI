# -*- coding: utf-8 -*-
"""Provider-independent location intelligence service with caching, singleflight, and budgets."""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Optional, TypeVar

from backend import config
from backend.orchestrator.providers.mappls_provider import MappslsProvider

from .address_normalizer import normalize_indian_location_query
from .categories import normalize_amenity_category
from .geoapify_provider import GeoapifyProvider
from .models import (
    DistanceType,
    GeocodedLocation,
    LocationBudgetExceededError,
    LocationDisabledError,
    LocationIntelligenceError,
    LocationPrecision,
    LocationResolution,
    NearbyPlace,
    NearbyResult,
    ResolutionStatus,
    validate_coordinates,
    validate_distance,
)
from .precision import select_best_candidate

T = TypeVar("T")


class BoundedTTLCache:
    """In-memory bounded LRU cache with per-entry TTL expiration."""

    def __init__(self, *, max_entries: int = 512, ttl_seconds: int = 900) -> None:
        self._max_entries = max(1, int(max_entries))
        self._ttl_seconds = max(0, int(ttl_seconds))
        self._entries: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()

    def get(self, key: tuple[Any, ...]) -> Optional[Any]:
        if self._ttl_seconds == 0:
            return None
        row = self._entries.get(key)
        if row is None:
            return None
        expires_at, value = row
        if time.monotonic() >= expires_at:
            self._entries.pop(key, None)
            return None
        self._entries.move_to_end(key)
        return value

    def set(self, key: tuple[Any, ...], value: Any) -> None:
        if self._ttl_seconds == 0:
            return
        expires_at = time.monotonic() + self._ttl_seconds
        self._entries[key] = (expires_at, value)
        self._entries.move_to_end(key)
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)


    def find_matching_places(
        self,
        *,
        provider: str,
        lat_key: float,
        lon_key: float,
        category: str,
        requested_radius: int,
        requested_limit: int,
        precision_value: str,
    ) -> Optional[NearbyResult]:
        """Reuse a cached larger-radius result only when completeness and limits hold."""
        if self._ttl_seconds == 0:
            return None
        now = time.monotonic()
        for key, (expires_at, val) in list(self._entries.items()):
            if now >= expires_at:
                self._entries.pop(key, None)
                continue
            if not (isinstance(key, tuple) and len(key) == 8 and key[1] == "places"):
                continue
            c_prov, _p, c_lat, c_lon, c_cat, c_rad, c_lim, c_prec = key
            if (
                c_prov != provider
                or c_lat != lat_key
                or c_lon != lon_key
                or c_cat != category
                or c_prec != precision_value
                or c_rad < requested_radius
            ):
                continue
            if not isinstance(val, NearbyResult) or val.error:
                continue
            places = list(val.places)
            # Case 1: un-truncated larger-radius result (fewer places than limit)
            is_complete_untruncated = len(places) < int(c_lim)
            # Case 2: sorted places reached beyond requested_radius with enough items
            filtered = [
                p for p in places
                if p.distance_meters is not None and p.distance_meters <= float(requested_radius)
            ]
            last_dist = places[-1].distance_meters if places else None
            beyond_requested = last_dist is not None and last_dist > float(requested_radius) and len(filtered) >= requested_limit
            if is_complete_untruncated or beyond_requested:
                return NearbyResult(
                    places=tuple(filtered[:requested_limit]),
                    category=val.category,
                    origin=val.origin,
                    origin_precision=val.origin_precision,
                    distance_type=val.distance_type,
                    provider=val.provider,
                    radius_meters=requested_radius,
                    cached=True,
                )
        return None


class LocationRequestBudget:
    """Concurrency-safe conversation-level external location HTTP request counter."""

    def __init__(self, max_requests_per_conversation: int = 5) -> None:
        self._limit = max(0, int(max_requests_per_conversation))
        self._counts: dict[str, int] = {}
        self._lock = asyncio.Lock()

    async def reserve(self, conversation_id: Optional[str]) -> None:
        if not conversation_id:
            return
        async with self._lock:
            used = self._counts.get(conversation_id, 0)
            if used >= self._limit:
                raise LocationBudgetExceededError(
                    f"Location request limit ({self._limit}) reached for this conversation."
                )
            self._counts[conversation_id] = used + 1

    async def release(self, conversation_id: Optional[str]) -> None:
        if not conversation_id:
            return
        async with self._lock:
            used = self._counts.get(conversation_id, 0)
            if used > 0:
                self._counts[conversation_id] = used - 1

    def used_for(self, conversation_id: Optional[str]) -> int:
        if not conversation_id:
            return 0
        return self._counts.get(conversation_id, 0)


class LocationIntelligenceService:
    """Provider-independent location resolution and nearby facilities service."""

    def __init__(
        self,
        *,
        enabled: Optional[bool] = None,
        geoapify_enabled: Optional[bool] = None,
        geoapify_api_key: Optional[str] = None,
        primary_provider: Optional[str] = None,
        fallback_provider: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        default_radius_meters: Optional[int] = None,
        max_radius_meters: Optional[int] = None,
        cache_enabled: Optional[bool] = None,
        cache_ttl_seconds: Optional[int] = None,
        cache_max_entries: Optional[int] = None,
        max_requests_per_conversation: Optional[int] = None,
        geoapify_provider: Optional[GeoapifyProvider] = None,
        mappls_provider: Optional[MappslsProvider] = None,
    ) -> None:
        self._enabled = config.LOCATION_INTELLIGENCE_ENABLED if enabled is None else bool(enabled)
        self._geoapify_enabled = (
            config.GEOAPIFY_ENABLED if geoapify_enabled is None else bool(geoapify_enabled)
        )
        self._geoapify_key = (
            config.GEOAPIFY_API_KEY if geoapify_api_key is None else geoapify_api_key.strip()
        )
        self._primary_name = (
            (primary_provider or config.LOCATION_PRIMARY_PROVIDER).strip().lower()
        )
        self._fallback_name = (
            (fallback_provider or config.LOCATION_FALLBACK_PROVIDER).strip().lower()
        )
        self._timeout = float(
            config.LOCATION_REQUEST_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        )
        self._default_radius = int(
            config.LOCATION_DEFAULT_RADIUS_METERS
            if default_radius_meters is None
            else default_radius_meters
        )
        self._max_radius = int(
            config.LOCATION_MAX_RADIUS_METERS if max_radius_meters is None else max_radius_meters
        )
        self._cache_enabled = (
            config.LOCATION_CACHE_ENABLED if cache_enabled is None else bool(cache_enabled)
        )
        self._cache = BoundedTTLCache(
            max_entries=int(
                config.LOCATION_CACHE_MAX_ENTRIES
                if cache_max_entries is None
                else cache_max_entries
            ),
            ttl_seconds=int(
                config.LOCATION_CACHE_TTL_SECONDS
                if cache_ttl_seconds is None
                else cache_ttl_seconds
            ),
        )
        self._budget = LocationRequestBudget(
            int(
                config.LOCATION_MAX_REQUESTS_PER_CONVERSATION
                if max_requests_per_conversation is None
                else max_requests_per_conversation
            )
        )
        self._geoapify = geoapify_provider
        self._mappls = mappls_provider
        self._inflight: dict[tuple[Any, ...], asyncio.Future[Any]] = {}

    @property
    def budget(self) -> LocationRequestBudget:
        return self._budget

    def _active_provider_name(self) -> Optional[str]:
        if not self._enabled:
            return None
        if self._primary_name == "geoapify":
            if self._geoapify is not None or (self._geoapify_enabled and self._geoapify_key):
                return "geoapify"
        if self._primary_name == "mappls" and self._mappls is not None:
            return "mappls"
        if self._fallback_name == "mappls" and self._mappls is not None:
            return "mappls"
        return None

    def _get_geoapify(self) -> GeoapifyProvider:
        if self._geoapify is not None:
            return self._geoapify
        if not self._geoapify_enabled or not self._geoapify_key:
            raise LocationDisabledError("Geoapify location provider is disabled or unconfigured.")
        self._geoapify = GeoapifyProvider(
            self._geoapify_key,
            timeout=self._timeout,
            max_radius_meters=self._max_radius,
        )
        return self._geoapify

    async def _coalesced_cached(
        self,
        cache_key: tuple[Any, ...],
        conversation_id: Optional[str],
        coro_factory: Callable[[], Awaitable[T]],
    ) -> tuple[T, bool]:
        if self._cache_enabled:
            hit = self._cache.get(cache_key)
            if hit is not None:
                return hit, True

        existing = self._inflight.get(cache_key)
        if existing is not None:
            val = await asyncio.shield(existing)
            return val, True

        await self._budget.reserve(conversation_id)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[T] = loop.create_future()
        fut.add_done_callback(lambda f: f.exception() if not f.cancelled() and f.done() else None)
        self._inflight[cache_key] = fut
        try:
            result = await coro_factory()
            if self._cache_enabled:
                self._cache.set(cache_key, result)
            if not fut.done():
                fut.set_result(result)
            return result, False
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            self._inflight.pop(cache_key, None)

    async def resolve_location(
        self,
        query: str,
        *,
        expected_city: Optional[str] = None,
        expected_project_name: Optional[str] = None,
        country_code: str = "in",
        limit: int = 5,
        conversation_id: Optional[str] = None,
    ) -> LocationResolution:
        """Resolve a city, locality, street, or address with precision validation."""
        clean_query = " ".join((query or "").split())
        if not clean_query:
            raise ValueError("Location query must not be empty.")

        norm = normalize_indian_location_query(
            clean_query,
            expected_city=expected_city,
            expected_project_name=expected_project_name,
        )
        effective_query = norm.normalized_query or clean_query
        effective_city = expected_city or norm.city

        provider_name = self._active_provider_name()
        if provider_name is None:
            return LocationResolution(
                status=ResolutionStatus.DISABLED,
                query=effective_query,
                precision=LocationPrecision.UNKNOWN,
                provider="none",
                reason="Location intelligence is disabled or no provider is configured.",
            )

        norm_city = (effective_city or "").strip().lower()
        norm_proj = (expected_project_name or "").strip().lower()
        cache_key = (
            provider_name,
            "geocode",
            "project" if norm_proj else "location",
            effective_query.lower(),
            (country_code or "in").strip().lower(),
            norm_city,
            norm_proj,
            int(limit),
        )

        async def _run() -> LocationResolution:
            if provider_name == "geoapify":
                cands = await self._get_geoapify().geocode(
                    effective_query, country_code=country_code, limit=limit
                )
            else:
                assert self._mappls is not None
                raw = await self._mappls.geocode(effective_query)
                cands = []
                if raw is not None:
                    lat, lon = validate_coordinates(raw.latitude, raw.longitude)
                    cands.append(
                        GeocodedLocation(
                            formatted_address=raw.formatted_address or None,
                            latitude=lat,
                            longitude=lon,
                            city=raw.city or None,
                            state=raw.state or None,
                            postcode=raw.pincode or None,
                            locality=raw.locality or None,
                            result_type="suburb" if raw.locality else "city",
                            match_type="full_match",
                            provider="mappls",
                            provider_place_id=raw.eloc or None,
                        )
                    )
            return select_best_candidate(
                cands,
                query=effective_query,
                expected_city=effective_city,
                expected_project_name=expected_project_name,
                provider=provider_name,
            )

        res, cached = await self._coalesced_cached(cache_key, conversation_id, _run)
        if cached:
            return LocationResolution(
                status=res.status,
                query=res.query,
                selected=res.selected,
                candidates=res.candidates,
                precision=res.precision,
                provider=res.provider,
                cached=True,
                reason=res.reason,
            )
        return res

    async def resolve_project_address(
        self,
        project_name: str,
        *,
        locality: Optional[str] = None,
        city: Optional[str] = None,
        country_code: str = "in",
        limit: int = 5,
        conversation_id: Optional[str] = None,
    ) -> LocationResolution:
        """Resolve a named residential project with identity and city validation."""
        parts = [p.strip() for p in (project_name, locality, city) if p and p.strip()]
        if not parts:
            raise ValueError("project_name is required.")
        norm = normalize_indian_location_query(
            ", ".join(parts),
            expected_city=city,
            expected_locality=locality,
            expected_project_name=project_name,
        )
        return await self.resolve_location(
            norm.normalized_query or ", ".join(parts),
            expected_city=norm.city or city,
            expected_project_name=project_name,
            country_code=country_code,
            limit=limit,
            conversation_id=conversation_id,
        )

    async def nearby_facilities(
        self,
        origin: GeocodedLocation,
        *,
        category: str,
        radius_meters: Optional[int] = None,
        limit: int = 10,
        conversation_id: Optional[str] = None,
    ) -> NearbyResult:
        """Retrieve nearby facilities retaining origin reference, precision, and distance type."""
        lat, lon = validate_coordinates(origin.latitude, origin.longitude)
        if lat is None or lon is None:
            raise ValueError("Origin must have valid finite coordinates.")

        spec = normalize_amenity_category(category)
        effective_radius = max(
            100,
            min(
                int(self._default_radius if radius_meters is None else radius_meters),
                self._max_radius,
            ),
        )
        safe_limit = max(1, min(int(limit), 50))

        provider_name = self._active_provider_name()
        if provider_name is None:
            return NearbyResult(
                places=(),
                category=spec.canonical,
                origin=origin,
                origin_precision=origin.precision,
                distance_type=DistanceType.STRAIGHT_LINE_PROXIMITY,
                provider="none",
                radius_meters=effective_radius,
                error="Location intelligence is disabled or no provider is configured.",
            )

        lat_key = round(lat, 6)
        lon_key = round(lon, 6)
        if self._cache_enabled:
            reused = self._cache.find_matching_places(
                provider=provider_name,
                lat_key=lat_key,
                lon_key=lon_key,
                category=spec.canonical,
                requested_radius=effective_radius,
                requested_limit=safe_limit,
                precision_value=origin.precision.value,
            )
            if reused is not None:
                return reused

        cache_key = (
            provider_name,
            "places",
            lat_key,
            lon_key,
            spec.canonical,
            effective_radius,
            safe_limit,
            origin.precision.value,
        )

        async def _run() -> NearbyResult:
            if provider_name == "geoapify":
                places = await self._get_geoapify().nearby_places(
                    lat,
                    lon,
                    category=spec.canonical,
                    radius_meters=effective_radius,
                    limit=safe_limit,
                )
            else:
                assert self._mappls is not None
                raw_res = await self._mappls.nearby_amenities(
                    lat,
                    lon,
                    keyword=spec.canonical.rstrip("s"),
                    radius=effective_radius,
                    limit=safe_limit,
                )
                places = [
                    NearbyPlace(
                        name=p.name or None,
                        category=spec.canonical,
                        address=p.address or None,
                        latitude=validate_coordinates(p.latitude, p.longitude)[0],
                        longitude=validate_coordinates(p.latitude, p.longitude)[1],
                        distance_meters=validate_distance(p.distance),
                        provider="mappls",
                        provider_place_id=p.eloc or None,
                    )
                    for p in raw_res.places
                ]
            return NearbyResult(
                places=tuple(places),
                category=spec.canonical,
                origin=origin,
                origin_precision=origin.precision,
                distance_type=DistanceType.STRAIGHT_LINE_PROXIMITY,
                provider=provider_name,
                radius_meters=effective_radius,
                cached=False,
            )

        res, cached = await self._coalesced_cached(cache_key, conversation_id, _run)
        if cached:
            return NearbyResult(
                places=res.places,
                category=res.category,
                origin=origin,
                origin_precision=origin.precision,
                distance_type=res.distance_type,
                provider=res.provider,
                radius_meters=res.radius_meters,
                cached=True,
                error=res.error,
            )
        return res
