"""Arriving protocol validation on DEM's existing owner/warehouse session scopes."""

from contextlib import contextmanager
import re

from . import wms_sessions


class ArrivalError(ValueError):
    """Safe domain message; never contains HTTP headers, cookies or raw response text."""


class ArrivalRejected(ArrivalError):
    pass


def response_data(response):
    if not isinstance(response, dict) or type(response.get("retcode")) is not int:
        raise ArrivalError("Phản hồi Arriving WMS không hợp lệ.")
    if response["retcode"] != 0:
        raise ArrivalRejected("WMS từ chối Arriving, mã " + str(response["retcode"]) + ".")
    return response.get("data")


def asn_for_site(value, site):
    return (
        isinstance(value, str)
        and re.fullmatch(r"RI" + site + r"[A-Z0-9-]{3,60}", value) is not None
    )


def record(data, code, site):
    if not isinstance(data, dict):
        raise ArrivalError("WMS chưa trả dữ liệu đơn Arriving.")
    items = data.get("list", [data])
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ArrivalError("WMS chưa trả đúng một ASN; cần kiểm tra trên WMS.")
    item = items[0]
    for obj in (data, item):
        for key in ("sheet_id", "tracking_no", "tracking_number"):
            if obj.get(key) and str(obj[key]).strip().upper() != code:
                raise ArrivalError("WMS trả dữ liệu khác vận đơn đang tra.")
        for key in ("wh_code", "warehouse_code"):
            if obj.get(key) and obj[key] != site:
                raise ArrivalError("WMS trả dữ liệu khác kho đang tra.")
    candidates = {
        item[k] for k in ("asn_id", "inbound_id", "asn") if isinstance(item.get(k), str) and item[k]
    }
    if len(candidates) != 1:
        raise ArrivalError("WMS chưa xác định duy nhất ASN.")
    asn = candidates.pop()
    for key in ("asn_id", "inbound_id", "asn"):
        if data.get(key) and data[key] != asn:
            raise ArrivalError("ASN trong phản hồi WMS không nhất quán.")
    if not asn_for_site(asn, site) or (code.startswith("RIVND") and code != asn):
        raise ArrivalError("ASN không khớp đơn hoặc kho đang tra.")
    return item, asn


class ArrivalConnection:
    def __init__(self, api):
        self.api = api

    def scan(self, code, site):
        data = response_data(self.api.arriving_request("scan", {"sheet_id": code, "wh_code": site}))
        item, asn = record(data, code, site)
        channel = item.get("return_channel_id")
        if type(channel) not in (str, int) or not re.fullmatch(r"[0-9]{1,12}", str(channel)):
            raise ArrivalError("WMS thiếu kênh trả hàng; chưa gửi Arrive.")
        return {"asn": asn, "channel": channel}

    def confirmed(self, code, site, asn=""):
        # A matching QC task provides evidence of admission to the next stage.
        # Never infer success from free-form errors or an undocumented status number.
        response = self.api.ri_qc_request(
            "riqc", "scan_sheet_id", params={"sheet_id": code, "pageno": 1, "count": 10}
        )
        try:
            data = response_data(response)
            item, actual = record(data, code, site)
        except (ValueError, TypeError):
            return ""
        if asn and actual != asn:
            return ""
        task = item.get("task_id") or item.get("qc_task_id")
        if not task:
            # scan_sheet_id may return only the ASN. QC itself obtains its task
            # from search_asn, so a missing task on the scan is not non-arrival.
            try:
                detail = response_data(self.api.ri_qc_request(
                    'riqc', 'search_asn', params={'asn': actual}
                ))
            except ArrivalRejected:
                return ""
            if not isinstance(detail, dict):
                return ""
            if any(detail.get(field) and detail[field] != actual for field in ('asn', 'inbound_id')):
                return ""
            task = detail.get('task_id')
            if not isinstance(task, str) or not task.startswith('QC' + site):
                return ""
        if (
            not isinstance(task, (str, int))
            or isinstance(task, bool)
            or str(task).strip() in ("", "0", "-1")
        ):
            return ""
        return actual if not asn or actual == asn else ""

    def accept(self, asn, channel, quality):
        payload = dict(
            dock_no_list=[],
            arrival_remark="",
            license_plate_num_list=[],
            transporter_name_list=[],
            is_group=0,
            arriving_handover_form=0,
            return_channel_id=channel,
            asn_list=[
                dict(
                    asn_id=asn,
                    arrival_action=1,
                    suggest_follow_up=None,
                    follow_up=None,
                    parcel_quality=1 if quality == "Damage" else 0,
                    is_support_fast_process=0,
                    qc_decision_type=None,
                )
            ],
        )
        response_data(self.api.arriving_request("accept", payload))


class ArrivingGateway:
    def __init__(self, owner):
        self.owner = owner

    def account(self):
        states = wms_sessions.status(self.owner)
        accounts = {
            v.get("account")
            for v in states.values()
            if (v.get("connected") or v.get("can_switch")) and v.get("account")
        }
        if len(accounts) != 1:
            raise ArrivalError("Đăng nhập WMS để mở danh sách Arriving của tài khoản.")
        return str(accounts.pop())

    @contextmanager
    def scope(self, site, account):
        token = wms_sessions.request_owner.set(self.owner)
        try:
            with wms_sessions.warehouse_scope(site):
                api = wms_sessions.desktop_opener(site)
                if str(getattr(api, "account", "")) != account:
                    raise ArrivalError("Tài khoản WMS đã thay đổi; dừng lượt Arriving.")
                if not callable(getattr(api, "arriving_request", None)):
                    raise ArrivalError("Kết nối hiện tại chưa hỗ trợ Arriving.")
                yield ArrivalConnection(api)
        finally:
            wms_sessions.request_owner.reset(token)
