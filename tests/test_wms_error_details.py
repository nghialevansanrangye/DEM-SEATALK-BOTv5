import unittest
from dem_bot.reconcile_bot import failure_detail
from dem_bot import wms_sessions
from urllib.error import HTTPError


class WmsErrorDetailsTests(unittest.TestCase):
    def test_auth_policy_shared_by_all_callers(self):
        for code in (401, 403, 429, 503):
            error = HTTPError("https://private.invalid", code, "private", {}, None)
            try:
                self.assertEqual(wms_sessions.authentication_expired(error), code == 401)
            finally:
                error.close()
            self.assertEqual(
                wms_sessions.authentication_expired(
                    ValueError(f"WMS từ chối HTTP {code}. Đăng nhập hoặc chọn lại kho trong app.")
                ),
                code == 401,
            )

    def test_session_retcode_not_hidden_or_guessed_as_expiration(self):
        message = "WMS chưa xác nhận phiên đăng nhập cho VNDB. retcode=-224010"
        error = wms_sessions.WmsSessionError(message)
        self.assertIn(message, failure_detail("Phiên WMS", error))
        self.assertFalse(wms_sessions.authentication_expired(error))
        self.assertNotIn(
            "SECRET", failure_detail("Phiên WMS", wms_sessions.WmsSessionError(message + " SECRET"))
        )

    def test_inventory_failures_are_actionable(self):
        for message in (
            "WMS trả sai trang; dừng để tránh thiếu dữ liệu.",
            "WMS trả dữ liệu ngoài khu vực đã chọn.",
            "WMS trả dữ liệu sai kho. Kiểm tra phiên đăng nhập VNDB.",
            "Mất kết nối WMS ở trang 2 sau một lần thử lại. Kiểm tra mạng/VPN rồi bấm cập nhật lại.",
            "WMS báo lỗi retcode=123. Kiểm tra phiên đăng nhập và quyền; dữ liệu hiện tại được giữ.",
        ):
            self.assertIn(message, failure_detail("Tải đầy đủ zone WMS", ValueError(message)))

    def test_remote_text_is_not_exposed(self):
        for message in (
            "secret-token",
            "WMS báo lỗi retcode=secret-token. Kiểm tra phiên đăng nhập và quyền; dữ liệu hiện tại được giữ.",
        ):
            self.assertNotIn(
                "secret-token", failure_detail("Tải đầy đủ zone WMS", ValueError(message))
            )
