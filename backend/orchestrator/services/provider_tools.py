
"""Convert registered backend tools into provider-independent definitions."""

from backend.orchestrator.providers.base import ToolDefinition
from ..tools.schemas import SearchPropertiesModelInput
from .tool_registry import TOOL_REGISTRY


TOOL_DESCRIPTIONS = {
    "search_properties": (
        "Search the SAMPLE property dataset ONLY when the customer explicitly "
        "asks for sample data or in demo mode (by location, property_type, "
        "configuration, budget range, possession_before, availability, and "
        "enrichment-backed filters: furnishing, min_bathrooms, min_balconies, "
        "min_carpet_area_sqft, min_super_area_sqft, floor_preference, "
        "parking_required, facing, transaction_type, group_duplicates). "
        "Explicit non-exploratory criteria are saved automatically; set "
        "exploratory=true for temporary checks."
    ),
    "search_live_properties": (
        "The default tool for every property search across configured portals, "
        "even if they do not say 'live' (location required; put BHK in "
        "configuration and kind in property_type). Uses per-conversation "
        "credits; call once per request, never for general questions, and "
        "label each listing with its source."
    ),
    "get_property_details": (
        "Get full details of one demo dataset property by property_id "
        "(does not work for live listings)."
    ),
    "update_customer_requirements": (
        "Save explicitly stated customer requirements (location, budget_min, "
        "budget_max, property_type, configuration, possession_before, "
        "availability) and qualification fields (purchase_timeline, "
        "visit_readiness, contact_preference). Call this immediately whenever "
        "the customer states or updates any personal preference, even if only "
        "partial criteria (such as location or property_type) are given before "
        "asking follow-up questions. Pass null to clear a withdrawn field."
    ),
    "create_callback_request": (
        "Schedule a callback (preferred_contact, date, time, reason) after a "
        "lead is registered and callback_contact consent is granted."
    ),
    "register_lead": (
        "Register or update a lead with customer contact details (name, "
        "phone, or email; at least one required). Requires explicit customer "
        "permission to store contact details (pass contact_storage_consent=true "
        "only after the customer explicitly agrees, or record contact_storage "
        "consent first)."
    ),
    "record_consent": (
        "Record explicit customer consent or refusal ('contact_storage', "
        "'callback_contact', or 'marketing_communications') after asking permission."
    ),
    "recommend_properties": (
        "Rank demo dataset properties against all saved requirements with "
        "0-100 match scores and criterion explanations."
    ),
    "nearby_amenities": (
        "Find nearby hospitals, schools, metro stations, parks, supermarkets, "
        "pharmacies, banks, or other neighbourhood amenities around a locality, "
        "landmark, residential project (project_name), previously displayed "
        "property (property_reference such as 'first', 'second', 'property 3', "
        "'last', 'this property'), or the prior conversation location context. "
        "Use this ONLY for standalone nearby-place questions—never for "
        "proximity-constrained property searches (e.g. '2 BHK near metro') or "
        "internal building amenities (e.g. swimming pool, clubhouse)."
    ),
    "calculate_route": (
        "Calculate a driving, walking, or cycling route and travel time between "
        "an origin and a displayed/selected property."
    ),
    "evaluate_commute": (
        "Evaluate commute duration and distance from displayed properties to a "
        "workplace, school, or other destination."
    ),
}


def get_provider_tool_definitions() -> list[ToolDefinition]:
    """Build provider tool definitions from the static tool registry."""

    definitions = []

    for name, tool_info in TOOL_REGISTRY.items():
        schema_cls = (
            SearchPropertiesModelInput
            if name == "search_properties"
            else tool_info.input_schema
        )
        definitions.append(
            ToolDefinition(
                name=name,
                description=TOOL_DESCRIPTIONS[name],
                parameters=schema_cls.model_json_schema(),
            )
        )

    return definitions


__all__ = [
    "TOOL_DESCRIPTIONS",
    "get_provider_tool_definitions",
]
