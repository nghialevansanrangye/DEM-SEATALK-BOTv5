"""Shared report defaults with independently authorized Gmail senders."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def defaults_path():
    return ROOT / "assets" / "team-report-defaults.json"


def configure(directory):
    from scripts.setup_mail_report import authorize_gmail_identity, configure as save

    defaults = json.loads(defaults_path().read_text(encoding="utf-8"))
    token, sender = authorize_gmail_identity(directory)
    if sender.rsplit("@", 1)[-1].casefold() != "shopee.com":
        raise ValueError("Shopee account required")
    url = f"https://docs.google.com/spreadsheets/d/{defaults['spreadsheet_id']}/edit#gid={defaults['sheet_gid']}"
    config = save(
        directory,
        url,
        ROOT / "templates" / "BBBG_template.xlsx",
        sender,
        defaults["recipients"],
        defaults["subject"],
        authorize=lambda *_: token,
        report_defaults=defaults,
    )
    return config
