# -*- coding: utf-8 -*-
"""Commute intelligence: multi-destination evaluation, ranking, and explainable metrics."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from .routing import RoutingService, TravelMode, validate_coordinates


@dataclass(frozen=True)
class CommuteDestination:
    name: str
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    address: Optional[str] = None
    travel_mode: TravelMode = "driving"
    max_duration_minutes: Optional[float] = None
    weight: float = 1.0


@dataclass(frozen=True)
class DestinationCommuteResult:
    destination_name: str
    travel_mode: TravelMode
    distance_km: Optional[float]
    duration_minutes: Optional[float]
    meets_limit: Optional[bool]
    is_unknown: bool
    reason: Optional[str] = None


@dataclass(frozen=True)
class PropertyCommuteSummary:
    property_id: Any
    per_destination: list[DestinationCommuteResult]
    total_duration_minutes: Optional[float]
    weighted_duration_minutes: Optional[float]
    max_duration_minutes: Optional[float]
    all_meet_limits: Optional[bool]
    unknown_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "property_id": self.property_id,
            "per_destination": [
                {
                    "destination_name": d.destination_name,
                    "travel_mode": d.travel_mode,
                    "distance_km": d.distance_km,
                    "duration_minutes": d.duration_minutes,
                    "meets_limit": d.meets_limit,
                    "is_unknown": d.is_unknown,
                    "reason": d.reason,
                }
                for d in self.per_destination
            ],
            "total_duration_minutes": self.total_duration_minutes,
            "weighted_duration_minutes": self.weighted_duration_minutes,
            "max_duration_minutes": self.max_duration_minutes,
            "all_meet_limits": self.all_meet_limits,
            "unknown_count": self.unknown_count,
        }


async def evaluate_property_commutes(
    properties: Sequence[dict[str, Any]],
    destinations: Sequence[CommuteDestination],
    routing_service: RoutingService,
    *,
    conversation_key: str = "default",
) -> list[PropertyCommuteSummary]:
    """Evaluate commute metrics for properties without relaxing hard property criteria or treating unknown as 0."""
    summaries: list[PropertyCommuteSummary] = []
    for prop in properties:
        pid = prop.get("property_id") or prop.get("listing_id")
        p_coords = validate_coordinates(prop.get("latitude"), prop.get("longitude"))
        per_dest: list[DestinationCommuteResult] = []
        known_durations: list[float] = []
        weighted_sum = 0.0
        unknown_count = 0

        for dest in destinations:
            d_coords = validate_coordinates(dest.latitude, dest.longitude)
            if p_coords is None or d_coords is None:
                unknown_count += 1
                per_dest.append(
                    DestinationCommuteResult(
                        destination_name=dest.name,
                        travel_mode=dest.travel_mode,
                        distance_km=None,
                        duration_minutes=None,
                        meets_limit=None,
                        is_unknown=True,
                        reason="missing_coordinates",
                    )
                )
                continue

            try:
                route = await routing_service.get_route(
                    p_coords[0],
                    p_coords[1],
                    d_coords[0],
                    d_coords[1],
                    mode=dest.travel_mode,
                    destination_precision=str(prop.get("location_precision") or "unknown"),
                    conversation_key=conversation_key,
                )
                dur_min = round(route.duration_seconds / 60.0, 1)
                dist_km = round(route.distance_meters / 1000.0, 2)
                meets = (
                    dur_min <= dest.max_duration_minutes
                    if dest.max_duration_minutes is not None
                    else None
                )
                known_durations.append(dur_min)
                weighted_sum += dur_min * float(dest.weight or 1.0)
                per_dest.append(
                    DestinationCommuteResult(
                        destination_name=dest.name,
                        travel_mode=dest.travel_mode,
                        distance_km=dist_km,
                        duration_minutes=dur_min,
                        meets_limit=meets,
                        is_unknown=False,
                    )
                )
            except Exception as exc:
                unknown_count += 1
                per_dest.append(
                    DestinationCommuteResult(
                        destination_name=dest.name,
                        travel_mode=dest.travel_mode,
                        distance_km=None,
                        duration_minutes=None,
                        meets_limit=None,
                        is_unknown=True,
                        reason=str(exc),
                    )
                )

        total_dur = round(sum(known_durations), 1) if known_durations and unknown_count == 0 else None
        weighted_dur = round(weighted_sum, 1) if known_durations and unknown_count == 0 else None
        max_dur = round(max(known_durations), 1) if known_durations else None
        limit_checks = [d.meets_limit for d in per_dest if d.meets_limit is not None]
        all_meet = (all(limit_checks) and unknown_count == 0) if limit_checks else None

        summaries.append(
            PropertyCommuteSummary(
                property_id=pid,
                per_destination=per_dest,
                total_duration_minutes=total_dur,
                weighted_duration_minutes=weighted_dur,
                max_duration_minutes=max_dur,
                all_meet_limits=all_meet,
                unknown_count=unknown_count,
            )
        )
    return summaries
