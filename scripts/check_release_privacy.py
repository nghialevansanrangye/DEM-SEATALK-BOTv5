"""Fail a release build if private files or populated report templates are bundled."""

from pathlib import Path
import argparse
import re
import json
import zipfile
import xml.etree.ElementTree as ET


def audit(directory):
    directory = Path(directory)
    if not directory.is_dir() or not any(directory.iterdir()):
        return ["Release directory is missing or empty."]
    failures = []
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(directory)
        parts = {part.lower() for part in relative.parts}
        name = path.name.lower()
        if name == "team-report-defaults.json":
            try:
                defaults = json.loads(path.read_text(encoding="utf-8"))
                allowed = {
                    "spreadsheet_id",
                    "sheet_gid",
                    "vndb_column",
                    "vndl_column",
                    "gmail_label",
                    "recipients",
                    "excluded_recipients",
                    "subject",
                }
                if not isinstance(defaults, dict) or set(defaults) - allowed:
                    raise ValueError("Unexpected report fields")
            except (ValueError, TypeError, OSError):
                failures.append(str(relative) + ": invalid shared report defaults")
        if name == "google-desktop-client.json":
            try:
                client = json.loads(path.read_text(encoding="utf-8"))
                allowed = {
                    "client_id",
                    "project_id",
                    "auth_uri",
                    "token_uri",
                    "auth_provider_x509_cert_url",
                    "client_secret",
                    "redirect_uris",
                }
                if (
                    set(client) != {"installed"}
                    or not isinstance(client["installed"], dict)
                    or set(client["installed"]) - allowed
                ):
                    raise ValueError("Unexpected OAuth fields")
            except (ValueError, TypeError, OSError):
                failures.append(str(relative) + ": invalid shared application OAuth configuration")
        if (
            "data" in parts
            or "wms-browser-profile" in parts
            or any(part.startswith((".wms-logged-out-", ".wms-login-")) for part in parts)
            or "private-backups" in parts
            or name == ".env"
            or path.suffix.lower() in {".sqlite3", ".db", ".log", ".jsonl", ".dpapi"}
            or name
            in {
                "bot.json",
                "source-settings.json",
                "email-report.json",
                "seatalk.json",
                "seatalk-incoming.json",
                "chrome-bridge.json",
            }
            or ("token" in name and path.suffix.lower() == ".json")
            or (name.startswith("gmail-profile-") and path.suffix.lower() == ".json")
        ):
            failures.append(str(relative) + ": private data file")
        if path.suffix.lower() == ".xlsx":
            with zipfile.ZipFile(path) as archive:
                for item in archive.namelist():
                    if not item.endswith(".xml"):
                        continue
                    content = archive.read(item)
                    if re.search(rb"SPXVN\d{10,}", content):
                        failures.append(str(relative) + ": populated tracking data")
                    if item == "docProps/core.xml":
                        root = ET.fromstring(content)
                        if any(
                            child.text and child.tag.split("}")[-1] in {"creator", "lastModifiedBy"}
                            for child in root
                        ):
                            failures.append(str(relative) + ": personal author metadata")
    return failures


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=root / "dist" / "DEM Workspace")
    failures = audit(parser.parse_args().directory)
    if failures:
        raise SystemExit("\n".join(failures))
    print(
        "Release privacy checks passed. Shared team Sheet destinations are intentionally included."
    )
