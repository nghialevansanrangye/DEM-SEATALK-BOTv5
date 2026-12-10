"""Workspace adapter for the shared, validated WMS inventory reader."""

from dem_bot.wms import PATH, NoRedirect, SnapshotChanged
from dem_bot import wms as inventory

from . import wms_sessions

__all__ = ["PATH", "NoRedirect", "SnapshotChanged", "fetch"]


def fetch(site, url, max_rows, max_bytes, opener=None, include_locations=False, force=False):
    return inventory.fetch(
        site,
        url,
        max_rows,
        max_bytes,
        opener,
        include_locations=include_locations,
        force=force,
        sessions=wms_sessions,
    )
