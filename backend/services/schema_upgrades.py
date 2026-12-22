# -*- coding: utf-8 -*-
"""Additive, idempotent schema upgrades for existing SQLite databases.

``create_all`` creates missing tables but never adds columns to existing ones.
This adds the nullable lead-qualification columns (Phase 3) when they are
missing. It only ever runs ``ALTER TABLE ... ADD COLUMN`` - no data is
changed, moved or deleted - and does nothing on a database that is already
up to date or has no ``leads`` table yet.
"""

import logging
from typing import List

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

logger = logging.getLogger(__name__)

LEAD_QUALIFICATION_COLUMNS = {
    "purchase_timeline": "VARCHAR",
    "visit_readiness": "VARCHAR",
    "contact_preference": "VARCHAR",
    "buyer_intent": "VARCHAR",
    "score_breakdown": "JSON",
}


def ensure_lead_qualification_columns(engine: Engine) -> List[str]:
    """Add any missing lead-qualification columns. Returns the names added."""
    inspector = inspect(engine)
    if "leads" not in inspector.get_table_names():
        return []
    existing = {c["name"] for c in inspector.get_columns("leads")}
    missing = [c for c in LEAD_QUALIFICATION_COLUMNS if c not in existing]
    if not missing:
        return []
    with engine.begin() as conn:
        for column in missing:
            conn.execute(
                text(f"ALTER TABLE leads ADD COLUMN {column} {LEAD_QUALIFICATION_COLUMNS[column]}")
            )
    logger.info("Added lead qualification columns: %s", ", ".join(missing))
    return missing


def ensure_live_credit_ledger_table(engine: Engine) -> bool:
    """Create the live-credit ledger table when it is missing.

    Purely additive: it creates ``live_credit_ledger`` if absent and never
    touches any other table or row. Returns True when the table was created.
    """
    from backend.models.live_credit import LiveCreditEntry

    if "live_credit_ledger" in inspect(engine).get_table_names():
        return False
    LiveCreditEntry.__table__.create(bind=engine, checkfirst=True)
    logger.info("Created table live_credit_ledger")
    return True


def ensure_live_property_interest_tables(engine: Engine) -> List[str]:
    """Create lead_live_property_interests and callback_live_property_interests if absent."""
    from backend.models.lead_live_property_interest import (
        CallbackLivePropertyInterest,
        LeadLivePropertyInterest,
    )

    existing = set(inspect(engine).get_table_names())
    created: List[str] = []
    for model in (LeadLivePropertyInterest, CallbackLivePropertyInterest):
        if model.__tablename__ not in existing:
            model.__table__.create(bind=engine, checkfirst=True)
            created.append(model.__tablename__)
            logger.info("Created table %s", model.__tablename__)
    return created


PROPERTY_ENRICHMENT_COLUMNS = {
    "city": "VARCHAR(128)",
    "locality": "VARCHAR(256)",
    "sub_locality": "VARCHAR(256)",
    "road_or_street": "VARCHAR(256)",
    "sector": "VARCHAR(64)",
    "phase": "VARCHAR(64)",
    "block": "VARCHAR(64)",
    "layout": "VARCHAR(256)",
    "pin_code": "VARCHAR(16)",
    "nearby_landmarks": "JSON",
    "project_name_normalized": "VARCHAR(256)",
    "project_name_raw": "VARCHAR(256)",
    "price_conflict_status": "VARCHAR(64)",
    "price_conflict_details": "JSON",
    "enrichment_evidence": "JSON",
}


def ensure_property_enrichments_table(engine: Engine) -> bool:
    """Create the additive property_enrichments table or add missing columns."""
    from backend.models.property_enrichment import PropertyEnrichment

    inspector = inspect(engine)
    if "property_enrichments" not in inspector.get_table_names():
        PropertyEnrichment.__table__.create(bind=engine, checkfirst=True)
        logger.info("Created table property_enrichments")
        return True

    existing = {c["name"] for c in inspector.get_columns("property_enrichments")}
    missing = [c for c in PROPERTY_ENRICHMENT_COLUMNS if c not in existing]
    if missing:
        with engine.begin() as conn:
            for column in missing:
                conn.execute(
                    text(
                        f"ALTER TABLE property_enrichments ADD COLUMN {column} {PROPERTY_ENRICHMENT_COLUMNS[column]}"
                    )
                )
        logger.info("Added property_enrichments columns: %s", ", ".join(missing))
    return False


def ensure_property_grouping_tables(engine: Engine) -> List[str]:
    """Create property_groups and property_group_members tables when missing."""
    from backend.models.property_group import PropertyGroup, PropertyGroupMember

    existing = set(inspect(engine).get_table_names())
    created: List[str] = []
    for model in (PropertyGroup, PropertyGroupMember):
        if model.__tablename__ not in existing:
            model.__table__.create(bind=engine, checkfirst=True)
            created.append(model.__tablename__)
            logger.info("Created table %s", model.__tablename__)
    return created
