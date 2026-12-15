"""Security boundaries around natural language, SeaTalk and existing commands."""

from datetime import date
import unittest
from unittest.mock import Mock

from dem_bot.commands import CommandError, default_registry
from dem_bot.natural_commands import ReviewRequired, resolve
from dem_bot.seatalk_inbox import _parse_command


class NaturalCommandsTests(unittest.TestCase):
    def setUp(self):
        self.registry = default_registry()
        self.day = date(2026, 12, 11)

    def test_exact_command_keeps_original_meaning_and_skips_ai(self):
        ai = Mock()
        text, request = resolve("gửi mail", self.registry, ai, self.day)
        self.assertEqual((text, request.command_id), ("gửi mail", "email.prepare"))
        ai.assert_not_called()

    def test_incomplete_rack_explains_missing_basket_without_ai(self):
        ai = Mock()
        for phrase in ("rack", "rack VNDL", "rack kho B", "rack giúp tôi"):
            with self.subTest(phrase=phrase), self.assertRaises(CommandError) as caught:
                resolve(phrase, self.registry, ai, self.day)
            self.assertEqual(caught.exception.code, "clarification_required")
            self.assertIn("rack VNDL RIB00302", str(caught.exception))
        ai.assert_not_called()
        with self.assertRaises(CommandError) as caught:
            resolve(_parse_command("@DEM Bot rack", True), self.registry, ai, self.day)
        self.assertEqual(caught.exception.code, "clarification_required")
        self.assertIsNone(_parse_command("rack", True))

    def test_complete_rack_keeps_existing_handler(self):
        ai = Mock()
        text, request = resolve("rack VNDB RIB00302", self.registry, ai, self.day)
        self.assertEqual(text, "rack VNDB RIB00302")
        self.assertEqual((request.command_id, request.site), ("ri.rack", "VNDB"))
        ai.assert_not_called()

    def test_natural_spx_prepares_comparison_without_sending(self):
        ai = Mock()
        text, request = resolve("gửi mail SPX hôm qua", self.registry, ai, self.day)
        self.assertEqual(text, "doi soat spx 10/12/2026")
        self.assertEqual((request.command_id, request.done_date), ("handover.compare", "10/12/2026"))
        ai.assert_not_called()

    def test_natural_sheet_preserves_warehouse_and_day(self):
        text, request = resolve("đổ sheet kho L hôm qua", self.registry, Mock(), self.day)
        self.assertEqual(text, "cap nhat sheet vndl 10/12/2026")
        self.assertEqual((request.command_id, request.site, request.done_date),
                         ("report.export", "VNDL", "10/12/2026"))
        _, request = resolve("cập nhật sheet B hôm qua", self.registry, Mock(), self.day)
        self.assertEqual((request.site, request.done_date), ("VNDB", "10/12/2026"))

    def test_ai_cannot_confirm_mail_or_change_spx_to_wh(self):
        for command in ("xác nhận gửi mail", "gửi mail"):
            with self.subTest(command=command), self.assertRaises(CommandError):
                resolve("hãy gửi báo cáo SPX cho tôi", self.registry,
                        lambda *_: {"command": command, "question": ""}, self.day)

    def test_ai_rejects_missing_numbers_and_extra_filters(self):
        candidates = (
            ("hãy tìm báo cáo SPX ngày 10/12/2026", "đối soát SPX 09/12/2026"),
            ("lấy sheet kho L ngày 10/12/2026 nhé", "sheet VNDL 10/12/2026 Done=10/12/2026"),
        )
        for phrase, command in candidates:
            with self.subTest(phrase=phrase), self.assertRaises(CommandError):
                resolve(phrase, self.registry,
                        lambda *_: {"command": command, "question": ""}, self.day)

    def test_ai_cannot_change_location_zone(self):
        with self.assertRaises(CommandError):
            resolve("kiểm tra tồn tại VNDL-DWH-01-01-11-01 nhé", self.registry,
                    lambda *_: {"command": "check loc VNDL-DMT-01-01-11-01", "question": ""},
                    self.day)

    def test_ai_can_prepare_wh_but_never_send_directly(self):
        text, request = resolve("làm phiếu mail WH giúp tôi", self.registry,
                                lambda *_: {"command": "gửi mail", "question": ""}, self.day)
        self.assertEqual((text, request.command_id), ("gửi mail", "email.prepare"))

    def test_ai_requires_review_for_sheet_write(self):
        with self.assertRaises(ReviewRequired) as caught:
            resolve("lấy dữ liệu sheet kho L ngày 10/12/2026 nhé", self.registry,
                    lambda *_: {"command": "sheet VNDL 10/12/2026", "question": ""}, self.day)
        self.assertEqual(caught.exception.code, "review_required")
        self.assertIn("sheet VNDL 10/12/2026", str(caught.exception))

    def test_group_mention_accepts_natural_request_but_not_chatter(self):
        self.assertEqual(_parse_command("@Check gap dem đổ sheet kho L hôm qua", True),
                         "đổ sheet kho L hôm qua")
        self.assertIsNone(_parse_command("mình thấy mail hôm qua rồi", True))
        self.assertIsNone(_parse_command("nói chuyện về mail hôm qua", False))


if __name__ == "__main__":
    unittest.main()
