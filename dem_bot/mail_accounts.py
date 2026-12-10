"""Account-specific Gmail storage; the active config stays compatible with DEM."""

import hashlib
import json
import os
from pathlib import Path
import tempfile

from .mail_types import MailReportError

PROFILE_FIELDS = ("recipients", "excluded_recipients", "restored_reply_recipients", "gmail_label")
MAX_BYTES = 1024 * 1024


def account_file(directory, sender, kind="token"):
    digest = hashlib.sha256(sender.casefold().encode("utf-8")).hexdigest()
    return Path(directory) / f"gmail-{kind}-{digest}.json"


def _read(path):
    try:
        if path.stat().st_size > MAX_BYTES:
            raise ValueError()
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (OSError, ValueError):
        raise MailReportError("Không đọc được hồ sơ Gmail đã lưu; chưa đổi tài khoản.") from None


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".gmail-profile-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def save_profile(directory, config):
    sender = config["sender"]
    _write(
        account_file(directory, sender, "profile"),
        {
            "sender": sender,
            **{key: config[key] for key in PROFILE_FIELDS if key in config},
        },
    )


def _validate_profile(profile):
    from .mail_report import _email

    for key in ("recipients", "excluded_recipients"):
        values = profile.get(key, [])
        if not isinstance(values, list) or any(not _email(value) for value in values):
            raise MailReportError(
                "Danh sách người nhận trong hồ sơ Gmail không hợp lệ; chưa đổi tài khoản."
            )
    label = profile.get("gmail_label", "WH")
    if (
        not isinstance(label, str)
        or not label.strip()
        or len(label) > 225
        or any(ord(c) < 32 or ord(c) == 127 for c in label)
    ):
        raise MailReportError("Nhãn trong hồ sơ Gmail không hợp lệ; chưa đổi tài khoản.")
    if not isinstance(profile.get("restored_reply_recipients", {}), dict):
        raise MailReportError("Danh sách người nhận khôi phục không hợp lệ; chưa đổi tài khoản.")


def activate(directory, config, tokens):
    """Save verified tokens separately, preserving the previous account on switch.

    Only the final active-config replacement changes the selected account.
    Never assign an unowned legacy token to the new account.
    """
    directory = Path(directory)
    active = directory / "email-report.json"
    if active.is_file():
        previous = _read(active)
        old_sender = previous.get("sender")
        if isinstance(old_sender, str) and old_sender:
            save_profile(directory, previous)
            legacy = directory / "gmail-token.json"
            target = account_file(directory, old_sender)
            if (
                legacy.is_file()
                and not target.exists()
                and old_sender.casefold() not in {sender.casefold() for sender in tokens}
            ):
                _write(target, _read(legacy))
    profile_path = account_file(directory, config["sender"], "profile")
    if profile_path.is_file():
        profile = _read(profile_path)
        if str(profile.get("sender", "")).casefold() != config["sender"].casefold():
            raise MailReportError("Hồ sơ Gmail không khớp tài khoản; chưa đổi tài khoản.")
        _validate_profile(profile)
        config = {**config, **{key: profile[key] for key in PROFILE_FIELDS if key in profile}}
    for sender, token in tokens.items():
        _write(account_file(directory, sender), token)
    save_profile(directory, config)
    _write(active, config)
    return config
