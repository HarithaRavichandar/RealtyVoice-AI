# -*- coding: utf-8 -*-
"""Process-scoped LocationIntelligenceService lifecycle and dependency helper."""

from __future__ import annotations

from typing import Optional

from .service import LocationIntelligenceService

_service: Optional[LocationIntelligenceService] = None


def get_location_service() -> LocationIntelligenceService:
    """Return the shared process-level LocationIntelligenceService instance."""
    global _service
    if _service is None:
        _service = LocationIntelligenceService()
    return _service


def reset_location_service() -> None:
    """Reset the shared instance (used in isolated tests)."""
    global _service
    _service = None


async def close_location_service() -> None:
    """Close any owned HTTP clients during application shutdown."""
    global _service
    svc = _service
    _service = None
    if svc is not None and svc._geoapify is not None:
        await svc._geoapify.close()
