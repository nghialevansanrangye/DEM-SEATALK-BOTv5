"""Application OAuth identity, never user credentials or tokens."""

from pathlib import Path


def bundled_client():
    return Path(__file__).resolve().parents[1] / "assets" / "google-desktop-client.json"


def client_path(value=""):
    explicit = str(value or "").strip().strip('"')
    return Path(explicit) if explicit else bundled_client()
