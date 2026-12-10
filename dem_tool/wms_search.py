"""Workspace entry points; all inventory search rules live in dem_bot."""

from dem_bot import wms_search as inventory_search
from dem_bot.wms_search import (
    MAX_SCOPES,
    MONTH_RULE,
    location_rows,
    matches_scope,
    month_from_location,
    normalize_scopes,
    query_url,
)

from . import wms, wms_sessions

__all__ = [
    "MAX_SCOPES",
    "MONTH_RULE",
    "location_rows",
    "matches_scope",
    "month_from_location",
    "normalize_scopes",
    "query_url",
    "configured_endpoint",
    "search",
]


def configured_endpoint(site):
    return inventory_search.configured_endpoint(site, sessions=wms_sessions)


def search(
    site, scopes, max_rows, max_bytes, opener=None, force=False, sku_upc_code="", page_size=None
):
    return inventory_search.search(
        site,
        scopes,
        max_rows,
        max_bytes,
        opener,
        force,
        sku_upc_code,
        page_size,
        sessions=wms_sessions,
        fetcher=wms.fetch,
    )
