"""Server-issued account and warehouse permissions, shared by login transports."""

from .config import SITES

LOGIN_INFO_PATH = "/api/v2/apps/system/user/get_login_info"


def allowed_sites(info, account):
    """Validate the account before interpreting its warehouse grants."""
    if not isinstance(info, dict) or str(info.get("user_id", "")) != account:
        raise ValueError("Tài khoản WMS chưa đồng nhất. Đăng nhập lại bằng một tài khoản.")
    if info.get("whs_all") is True:
        return set(SITES)
    warehouses = info.get("whs_id_country")
    if not isinstance(warehouses, list):
        raise ValueError("WMS chưa xác nhận danh sách kho của tài khoản.")
    return {row.get("whs_id") for row in warehouses if isinstance(row, dict)} & set(SITES)
