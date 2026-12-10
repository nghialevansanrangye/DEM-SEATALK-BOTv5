import io
import unittest
import zipfile
from unittest.mock import patch

from dem_bot import ri_archive, ri_filter, ri_report
from test_ri_report import Transport, FakeClock, task, workbook


def bundle(entries):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in entries:
            archive.writestr(name, content)
    return output.getvalue()


class ArchiveTests(unittest.TestCase):
    def test_zip_export_downloads(self):
        clock = FakeClock()
        row = task(export_file_name="RC2_VNDL_RI_ORDER_REPORT.zip")
        content = bundle([("part.xlsx", workbook())])
        transport = Transport([[], [row], [row]], content=content)
        name, actual = ri_report.export_one(
            transport,
            "VNDL",
            clock=clock.now,
            monotonic=clock.now,
            sleep=clock.sleep,
            export_days=90,
        )
        self.assertTrue(name.endswith(".zip"))
        self.assertEqual(actual, content)

    def test_reject_unsafe_or_non_workbook_bundle(self):
        for name, value in [
            ("../part.xlsx", workbook()),
            ("part.csv", b"x"),
            ("part.xlsx", b"not excel"),
        ]:
            with self.subTest(name=name), self.assertRaises((ValueError, zipfile.BadZipFile)):
                ri_archive.validate(bundle([(name, value)]))

    def test_bundle_filters_and_combines_before_writing(self):
        content = bundle([("part1.xlsx", workbook()), ("part0.xlsx", workbook())])
        headers = ["SKU Quality", "Location", "Box ID"]

        def read(content, **kwargs):
            consume = kwargs["row_consumer"]
            consume(headers, False)
            for _ in range(1002):
                consume(["Normal", "", "RIB1"], False)
            consume(["Damage", "", "RIB1"], False)
            return {"available_sheets": ["Sheet"], "date_1904": False}

        with patch.object(ri_filter, "read_xlsx", side_effect=read):
            result = ri_filter.read_filtered(content, "VNDL")
        self.assertEqual(result.source_count, 2006)
        self.assertEqual(len(result.rows), 2)
        self.assertEqual(result.damage_count, 2)

    def test_bundle_mismatched_headers_fails(self):
        content = bundle([("part0.xlsx", workbook()), ("part1.xlsx", workbook())])
        count = 0

        def read(content, **kwargs):
            nonlocal count
            count += 1
            kwargs["row_consumer"](
                ["SKU Quality", "Location", "Box ID"] + (["Extra"] if count == 2 else []), False
            )
            return {"available_sheets": ["Sheet"], "date_1904": False}

        with (
            patch.object(ri_filter, "read_xlsx", side_effect=read),
            self.assertRaises(ri_filter.RiFilterError),
        ):
            ri_filter.read_filtered(content, "VNDL")
