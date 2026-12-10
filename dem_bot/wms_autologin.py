"""Opt-in WMS credentials bound to a local data directory and verified account."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re

SERVICE = "DEM.WMS.AutoLogin"
LOGIN_ORIGIN = "https://wms.business.accounts.shopee.com"


class AutoLoginError(ValueError):
    pass


@dataclass(repr=False, frozen=True)
class Credentials:
    account: str
    username: str
    password: str


def _vault():
    # Explicit backend: never fall back to a plaintext keyring.
    from keyring.backends.Windows import WinVaultKeyring

    return WinVaultKeyring()


def _key(data_dir):
    return hashlib.sha256(str(Path(data_dir).resolve()).casefold().encode()).hexdigest()


def save(data_dir, account, username, password):
    if (
        not isinstance(account, str)
        or not account.isdigit()
        or not isinstance(username, str)
        or re.fullmatch(r"[A-Za-z0-9_.@+\-]{1,254}", username) is None
        or not isinstance(password, str)
        or not 1 <= len(password) <= 512
        or any(c in password for c in "\r\n\x00")
    ):
        raise AutoLoginError("Tài khoản hoặc mật khẩu tự đăng nhập không hợp lệ.")
    try:
        _vault().set_password(
            SERVICE,
            _key(data_dir),
            json.dumps(
                {
                    "account": account,
                    "username": username,
                    "password": password,
                }
            ),
        )
    except Exception:
        raise AutoLoginError(
            "Không lưu được thông tin vào Credential Manager của Windows."
        ) from None


def load(data_dir, account=None):
    if os.name != "nt":
        return None
    try:
        raw = _vault().get_password(SERVICE, _key(data_dir))
        if not raw:
            return None
        values = json.loads(raw)
        result = Credentials(**values)
        if account is not None and result.account != account:
            return None
        return result
    except Exception:
        raise AutoLoginError("Không đọc được thông tin tự đăng nhập WMS đã lưu.") from None


def remove(data_dir):
    if os.name != "nt":
        return
    try:
        vault = _vault()
        if vault.get_password(SERVICE, _key(data_dir)) is not None:
            vault.delete_password(SERVICE, _key(data_dir))
    except Exception:
        raise AutoLoginError("Không xóa được thông tin tự đăng nhập WMS đã lưu.") from None


def form_script(credentials):
    """Observed WMS SSO form; refuse to enter credentials on any other origin."""
    return """(async () => {
      if (location.origin !== %s || location.pathname !== '/authenticate/login') return false;
      const user=document.getElementById('warehouse-management-system-authKey');
      const pass=document.getElementById('warehouse-management-system-password');
      const form=pass && pass.closest('form');
      const button=form && form.querySelector('button[type="submit"]');
      if (!user || !pass || !button || pass.type!=='password' ||
          !user.getClientRects().length || !pass.getClientRects().length) return false;
      const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;
      for (const [input,value] of [[user,%s],[pass,%s]]) {
        setter.call(input,value);
        input.dispatchEvent(new Event('input',{bubbles:true}));
        input.dispatchEvent(new Event('change',{bubbles:true}));
      }
      await new Promise(resolve=>setTimeout(resolve,100));
      if(button.disabled) return null;
      button.click(); return true;
    })()""" % (
        json.dumps(LOGIN_ORIGIN),
        json.dumps(credentials.username),
        json.dumps(credentials.password),
    )
