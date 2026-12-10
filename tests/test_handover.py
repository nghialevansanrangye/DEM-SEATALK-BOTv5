import io
import unittest
import zipfile
from datetime import date
from unittest.mock import patch, MagicMock

from dem_bot import handover
from dem_bot.commands import default_registry, CommandError
from dem_bot.mail_report import MailReportError


class HandoverTests(unittest.TestCase):
    def test_wh_header_on_p15_and_empty_header_fail_safely(self):
        metadata = {
            "sheets": [
                {
                    "properties": {
                        "sheetId": handover.GID,
                        "title": "PGNH_SPX",
                        "gridProperties": {"rowCount": 100},
                    }
                }
            ]
        }
        for rows in ([[], ["Total WHs (Thực nhận)"], ["SPXVN0123B"]], [[], [], ["SPXVN0123B"]]):
            with (
                patch.object(handover, "open_session", return_value=MagicMock()),
                patch.object(
                    handover,
                    "_get",
                    side_effect=[metadata, {"values": [["=TODAY()"]]}, {"values": rows}],
                ),
            ):
                if rows[1]:
                    self.assertEqual(
                        handover.read_received("unused", date(2026, 11, 21)), ["SPXVN0123B"]
                    )
                else:
                    with self.assertRaises(MailReportError):
                        handover.read_received("unused", date(2026, 11, 21))

    def test_subject_requires_site_carrier_and_exact_date(self):
        title = "Hàng WH - Đơn hàng trả Shopee kho Đà Nẵng_SPX Express 20/11/2026"
        day = date(2026, 11, 20)
        self.assertTrue(handover.matches_subject(title, day))
        self.assertFalse(handover.matches_subject(title.replace("SPX Express", "GHN"), day))
        self.assertFalse(handover.matches_subject(title, date(2026, 11, 19)))
        self.assertFalse(handover.matches_subject(title.replace("Đà Nẵng", "Hà Nội"), day))
        self.assertTrue(handover.original_handover(title, day))
        self.assertFalse(handover.original_handover("Re: " + title, day))
        self.assertFalse(handover.original_handover("Fwd: " + title, day))

    def test_variable_columns_and_duplicate_rows(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as z:
            z.writestr("placeholder", "")
        for index in (1, 10):
            rows = [
                [""] * index + ["SPX Tracking"],
                [""] * index + ["SPXVN0123B"],
                [""] * index + ["SPXVN0123B"],
                [""] * index + ["GHN12345"],
                [""] * index + ["261119PN4K8ME2"],
                [""] * index + ["12345"],
            ]
            with (
                patch.object(handover, "xlsx_sheet_names", return_value=[("Data", "x")]),
                patch.object(handover, "read_xlsx", return_value={"rows": rows}),
            ):
                self.assertEqual(handover.extract_codes(output.getvalue()), {"SPXVN0123B"})
        with (
            patch.object(handover, "xlsx_sheet_names", return_value=[("Data", "x")]),
            patch.object(handover, "read_xlsx", return_value={"rows": [["SPXVN01B", "SPXVN02B"]]}),
        ):
            with self.assertRaises(MailReportError):
                handover.extract_codes(output.getvalue())

    def test_command_is_separate_from_send(self):
        self.assertEqual(default_registry().parse("đối soát SPX").command_id, "handover.compare")

    def test_optional_day_is_day_month_year(self):
        registry = default_registry()
        self.assertIsNone(registry.parse("đối soát SPX").done_date)
        request = registry.parse("đối soát SPX 19/11/2026")
        self.assertEqual(request.command_id, "handover.compare")
        self.assertEqual(request.done_date, "19/11/2026")
        for text in ("đối soát SPX 31/02/2026", "đối soát SPX 11/19/2026"):
            with self.assertRaises(CommandError):
                registry.parse(text)

    def test_wh_excludes_non_spx_codes_before_comparison(self):
        responses = [
            {
                "sheets": [
                    {
                        "properties": {
                            "sheetId": handover.GID,
                            "title": "PGNH_SPX",
                            "gridProperties": {"rowCount": 100},
                        }
                    }
                ]
            },
            {"values": [[46346]]},
            {
                "values": [
                    ["Total WHs (Thực nhận)"],
                    ["Tổng"],
                    ["SPXVN0123B"],
                    ["GHN12345"],
                    ["261119PN4K8ME2"],
                    ["12345"],
                    [],
                    [" spxvn0123b "],
                ]
            },
        ]
        with (
            patch.object(handover, "open_session", return_value=MagicMock()),
            patch.object(handover, "_get", side_effect=responses),
        ):
            self.assertEqual(handover.read_received("unused", date(2026, 11, 20)), ["SPXVN0123B"])

    def test_today_formula_does_not_block_historical_mail_but_warns(self):
        responses = [
            {
                "sheets": [
                    {
                        "properties": {
                            "sheetId": handover.GID,
                            "title": "PGNH_SPX",
                            "gridProperties": {"rowCount": 100},
                        }
                    }
                ]
            },
            {"values": [["=TODAY()"]]},
            {"values": [["Total WHs (Thực nhận)"], [], ["SPXVN0123B"]]},
        ]
        notes = []
        with (
            patch.object(handover, "open_session", return_value=MagicMock()),
            patch.object(handover, "_get", side_effect=responses),
        ):
            self.assertEqual(
                handover.read_received("unused", date(2026, 11, 19), notes), ["SPXVN0123B"]
            )
        self.assertIn("19/11/2026", notes[0])

    def test_explicit_wrong_wh_date_still_blocks(self):
        responses = [
            {
                "sheets": [
                    {
                        "properties": {
                            "sheetId": handover.GID,
                            "title": "PGNH_SPX",
                            "gridProperties": {"rowCount": 100},
                        }
                    }
                ]
            },
            {"values": [[46346]]},
        ]
        with (
            patch.object(handover, "open_session", return_value=MagicMock()),
            patch.object(handover, "_get", side_effect=responses),
            self.assertRaises(MailReportError),
        ):
            handover.read_received("unused", date(2026, 11, 19))

    @unittest.skipUnless(handover.TEMPLATE.is_file(), "Local customer template unavailable")
    def test_template_comparison_and_preservation(self):
        content = handover.TEMPLATE.read_bytes()
        result = handover.fill_template(
            content,
            ["SPXVN01B", "SPXVN02B", "SPXVN02B"],
            ["SPXVN02B", "SPXVN03B"],
            date(2026, 11, 20),
        )
        rows = handover.read_xlsx(result, "Sheet1")["rows"]
        self.assertTrue(
            any(r[:7] == ["1", "SPXVN01B", "1", "SPXVN02B", "1", "thiếu", "đã nhận"] for r in rows)
        )
        self.assertTrue(
            any(r[:7] == ["2", "SPXVN02B", "1", "SPXVN03B", "1", "đã nhận", "dư"] for r in rows)
        )
        with (
            zipfile.ZipFile(io.BytesIO(content)) as original,
            zipfile.ZipFile(io.BytesIO(result)) as updated,
        ):
            changed = dict(handover.xlsx_sheet_names(original))["Sheet1"]
            for name in original.namelist():
                if name not in (
                    changed,
                    "xl/calcChain.xml",
                    "xl/workbook.xml",
                    "xl/_rels/workbook.xml.rels",
                    "[Content_Types].xml",
                ):
                    self.assertEqual(original.read(name), updated.read(name), name)
            self.assertNotIn("xl/calcChain.xml", updated.namelist())
            original_root = original.read(changed).split(b"<sheetData")[0]
            self.assertTrue(updated.read(changed).startswith(original_root))
            root = handover.ET.fromstring(updated.read(changed))
            cells = {c.get("r"): c for c in root.iter(handover.M + "c")}
            for ref, expected in [("C15", "2"), ("E15", "2"), ("F15", "1"), ("G15", "1")]:
                self.assertEqual(cells[ref].find(handover.M + "v").text, expected)
            self.assertIsNone(cells["B18"].find(handover.M + "is"))


if __name__ == "__main__":
    unittest.main()
