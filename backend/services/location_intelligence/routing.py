# -*- coding: utf-8 -*-
"""Reusable routing provider abstraction (OpenRouteService + Geoapify fallback) with caching & telemetry."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import math
import time
from typing import Any, Literal, Optional

import httpx

from backend import config as app_config

logger = logging.getLogger(__name__)

TravelMode = Literal["driving", "walking", "cycling"]

_ORS_PROFILES: dict[str, str] = {
    "driving": "driving-car",
    "walking": "foot-walking",
    "cycling": "cycling-regular",
}

_GEOAPIFY_MODES: dict[str, str] = {
    "driving": "drive",
    "walking": "walk",
    "cycling": "bicycle",
}


def validate_coordinates(lat: Any, lon: Any) -> Optional[tuple[float, float]]:
    """Validate latitude (-90..90) and longitude (-180..180) without swapping."""
    try:
        la = float(lat)
        lo = float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(la) and math.isfinite(lo)):
        return None
    if not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):
        return None
    if la == 0.0 and lo == 0.0:
        return None
    return la, lo


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute straight-line Haversine distance in meters (never labeled as road distance)."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


@dataclass(frozen=True)
class NormalizedRoute:
    origin_lat: float
    origin_lon: float
    dest_lat: float
    dest_lon: float
    travel_mode: TravelMode
    distance_meters: float
    duration_seconds: float
    geometry: list[list[float]]  # [[lat, lon], ...] for Leaflet polyline
    provider: str
    attribution: str
    destination_precision: str = "unknown"
    retrieved_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    is_straight_line_estimate: bool = False
    cached: bool = False
    external_navigation_url: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin": {"latitude": self.origin_lat, "longitude": self.origin_lon},
            "destination": {"latitude": self.dest_lat, "longitude": self.dest_lon},
            "travel_mode": self.travel_mode,
            "distance_meters": round(self.distance_meters, 1),
            "distance_km": round(self.distance_meters / 1000.0, 2),
            "duration_seconds": round(self.duration_seconds, 1),
            "duration_minutes": round(self.duration_seconds / 60.0, 1),
            "geometry": self.geometry,
            "provider": self.provider,
            "attribution": self.attribution,
            "destination_precision": self.destination_precision,
            "retrieved_at": self.retrieved_at,
            "is_straight_line_estimate": self.is_straight_line_estimate,
            "cached": self.cached,
            "external_navigation_url": self.external_navigation_url,
        }


class RoutingProviderError(RuntimeError):
    def __init__(self, message: str, *, status_code: Optional[int] = None, category: str = "routing_error") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.category = category


class OpenRouteServiceProvider:
    """OpenRouteService Directions v2 provider."""

    name = "openrouteservice"

    def __init__(self, *, api_key: Optional[str] = None, base_url: Optional[str] = None, timeout_seconds: float = 10.0) -> None:
        self.api_key = (api_key if api_key is not None else getattr(app_config, "OPENROUTESERVICE_API_KEY", "")).strip()
        self.base_url = (base_url or getattr(app_config, "OPENROUTESERVICE_BASE_URL", "https://api.openrouteservice.org")).rstrip("/")
        self.timeout_seconds = timeout_seconds

    async def route(
        self,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
        mode: TravelMode = "driving",
        destination_precision: str = "unknown",
    ) -> NormalizedRoute:
        if not self.api_key:
            raise RoutingProviderError("OPENROUTESERVICE_API_KEY is not configured.", category="missing_credentials")
        profile = _ORS_PROFILES.get(mode, "driving-car")
        url = f"{self.base_url}/v2/directions/{profile}/geojson"
        payload = {"coordinates": [[origin_lon, origin_lat], [dest_lon, dest_lat]]}
        headers = {"Authorization": self.api_key, "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code == 429:
            raise RoutingProviderError("OpenRouteService rate limit exceeded.", status_code=429, category="rate_limit")
        if resp.status_code >= 400:
            raise RoutingProviderError(f"OpenRouteService HTTP {resp.status_code}", status_code=resp.status_code, category="provider_error")
        data = resp.json()
        features = data.get("features") or []
        if not features:
            raise RoutingProviderError("OpenRouteService returned no route features.", category="no_route")
        feat = features[0]
        summary = ((feat.get("properties") or {}).get("summary")) or {}
        coords = ((feat.get("geometry") or {}).get("coordinates")) or []
        # ORS GeoJSON coordinates are [lon, lat]; convert to [lat, lon] for Leaflet.
        geom_latlon = [[float(c[1]), float(c[0])] for c in coords if isinstance(c, (list, tuple)) and len(c) >= 2]
        nav_url = (
            f"https://www.openstreetmap.org/directions?engine=fossgis_osrm_car"
            f"&route={origin_lat}%2C{origin_lon}%3B{dest_lat}%2C{dest_lon}"
        )
        return NormalizedRoute(
            origin_lat=origin_lat,
            origin_lon=origin_lon,
            dest_lat=dest_lat,
            dest_lon=dest_lon,
            travel_mode=mode,
            distance_meters=float(summary.get("distance") or 0.0),
            duration_seconds=float(summary.get("duration") or 0.0),
            geometry=geom_latlon,
            provider="openrouteservice",
            attribution="Routing by OpenRouteService (© OpenStreetMap contributors)",
            destination_precision=destination_precision,
            external_navigation_url=nav_url,
        )


class GeoapifyRoutingProvider:
    """Geoapify Routing v1 provider."""

    name = "geoapify"

    def __init__(self, *, api_key: Optional[str] = None, timeout_seconds: float = 10.0) -> None:
        self.api_key = (api_key if api_key is not None else getattr(app_config, "GEOAPIFY_API_KEY", "")).strip()
        self.timeout_seconds = timeout_seconds

    async def route(
        self,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
        mode: TravelMode = "driving",
        destination_precision: str = "unknown",
    ) -> NormalizedRoute:
        if not self.api_key:
            raise RoutingProviderError("GEOAPIFY_API_KEY is not configured.", category="missing_credentials")
        gmode = _GEOAPIFY_MODES.get(mode, "drive")
        url = "https://api.geoapify.com/v1/routing"
        params = {
            "waypoints": f"{origin_lat},{origin_lon}|{dest_lat},{dest_lon}",
            "mode": gmode,
            "apiKey": self.api_key,
        }
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.get(url, params=params)
        if resp.status_code == 429:
            raise RoutingProviderError("Geoapify routing rate limit exceeded.", status_code=429, category="rate_limit")
        if resp.status_code >= 400:
            raise RoutingProviderError(f"Geoapify routing HTTP {resp.status_code}", status_code=resp.status_code, category="provider_error")
        data = resp.json()
        features = data.get("features") or []
        if not features:
            raise RoutingProviderError("Geoapify returned no route features.", category="no_route")
        feat = features[0]
        props = feat.get("properties") or {}
        raw_geom = feat.get("geometry") or {}
        coords = raw_geom.get("coordinates") or []
        if raw_geom.get("type") == "MultiLineString" and coords:
            flat_coords = [pt for line in coords for pt in line]
        else:
            flat_coords = coords
        geom_latlon = [[float(c[1]), float(c[0])] for c in flat_coords if isinstance(c, (list, tuple)) and len(c) >= 2]
        nav_url = (
            f"https://www.openstreetmap.org/directions?engine=fossgis_osrm_car"
            f"&route={origin_lat}%2C{origin_lon}%3B{dest_lat}%2C{dest_lon}"
        )
        return NormalizedRoute(
            origin_lat=origin_lat,
            origin_lon=origin_lon,
            dest_lat=dest_lat,
            dest_lon=dest_lon,
            travel_mode=mode,
            distance_meters=float(props.get("distance") or 0.0),
            duration_seconds=float(props.get("time") or 0.0),
            geometry=geom_latlon,
            provider="geoapify",
            attribution="Routing by Geoapify (© OpenStreetMap contributors)",
            destination_precision=destination_precision,
            external_navigation_url=nav_url,
        )


class RoutingService:
    """Cached, budget-guarded routing service with ORS primary + Geoapify fallback."""

    def __init__(
        self,
        *,
        primary: Optional[Any] = None,
        fallback: Optional[Any] = None,
        cache_ttl_seconds: float = 1800.0,
        max_cache_entries: int = 256,
        max_requests_per_conversation: Optional[int] = None,
    ) -> None:
        self.primary = primary or OpenRouteServiceProvider()
        self.fallback = fallback or GeoapifyRoutingProvider()
        self.cache_ttl_seconds = cache_ttl_seconds
        self.max_cache_entries = max_cache_entries
        self.max_requests_per_conversation = (
            max_requests_per_conversation
            if max_requests_per_conversation is not None
            else getattr(app_config, "ROUTING_MAX_REQUESTS_PER_CONVERSATION", 15)
        )
        self._cache: OrderedDict[tuple[Any, ...], tuple[float, NormalizedRoute]] = OrderedDict()
        self._conv_counts: dict[str, int] = {}
        self.telemetry: list[dict[str, Any]] = []

    def _cache_key(self, olat: float, olon: float, dlat: float, dlon: float, mode: TravelMode) -> tuple[Any, ...]:
        return (round(olat, 5), round(olon, 5), round(dlat, 5), round(dlon, 5), mode)

    async def get_route(
        self,
        origin_lat: float,
        origin_lon: float,
        dest_lat: float,
        dest_lon: float,
        *,
        mode: TravelMode = "driving",
        destination_precision: str = "unknown",
        conversation_key: str = "default",
    ) -> NormalizedRoute:
        orig = validate_coordinates(origin_lat, origin_lon)
        dest = validate_coordinates(dest_lat, dest_lon)
        if orig is None or dest is None:
            raise RoutingProviderError("Invalid origin or destination coordinates.", category="invalid_coordinates")

        key = self._cache_key(orig[0], orig[1], dest[0], dest[1], mode)
        now = time.monotonic()
        if key in self._cache:
            ts, cached_route = self._cache[key]
            if now - ts < self.cache_ttl_seconds:
                self._cache.move_to_end(key)
                self.telemetry.append({"provider": cached_route.provider, "cached": True, "latency_ms": 0.0})
                return NormalizedRoute(
                    **{**cached_route.__dict__, "cached": True}
                )
            del self._cache[key]

        used = self._conv_counts.get(conversation_key, 0)
        if used >= self.max_requests_per_conversation:
            raise RoutingProviderError(
                f"Routing request budget ({self.max_requests_per_conversation}) exhausted for this conversation.",
                category="budget_exhausted",
            )

        self._conv_counts[conversation_key] = used + 1
        t0 = time.perf_counter()
        try:
            route = await self.primary.route(orig[0], orig[1], dest[0], dest[1], mode=mode, destination_precision=destination_precision)
            self.telemetry.append({"provider": route.provider, "cached": False, "fallback_used": False, "latency_ms": round((time.perf_counter() - t0) * 1000, 1)})
        except Exception as primary_exc:
            if self.fallback is None:
                raise
            logger.info("Primary routing failed (%s); trying fallback.", primary_exc)
            route = await self.fallback.route(orig[0], orig[1], dest[0], dest[1], mode=mode, destination_precision=destination_precision)
            self.telemetry.append({"provider": route.provider, "cached": False, "fallback_used": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 1)})

        self._cache[key] = (now, route)
        if len(self._cache) > self.max_cache_entries:
            self._cache.popitem(last=False)
        return route
