"""Multi-tab sources are complete, warehouse-scoped, bounded and secret-safe."""

from contextlib import contextmanager
import io
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dem_bot import sheet_source as source
from xlsx_fixture import sheet_xml


class Response:
    def __init__(self, payload, status=200):
        self.body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            error = RuntimeError("secret remote URL/token/body must never be shown")
            error.response = self
            raise error

    def iter_content(self, size):
        for start in range(0, len(self.body), 11):
            yield self.body[start : start + 11]


class GridBoundaryTests(unittest.TestCase):
    def test_full_grid_does_not_read_past_last_row(self):
        session = Session(
            [
                Response(
                    {"valueRanges": [{"values": [["sku"]]}, {"values": [["VNDL-DBC-01-01-12-01"]]}]}
                ),
                Response({"valueRanges": [{"values": [[3]]}]}),
            ]
        )
        result = source._monthly_inventory_values(
            session,
            "base",
            "'Onhand VNDL'",
            source._Budget(10000),
            "Onhand VNDL",
            ["sku-range", "location-range"],
            "H",
            2,
            12,
            row_count=2,
        )
        self.assertEqual(result["values"][1][-1], 3)
        self.assertEqual(len(session.calls), 2)

    def test_remaining_grid_still_checks_quantity_without_identifiers(self):
        session = Session(
            [
                Response(
                    {"valueRanges": [{"values": [["sku"]]}, {"values": [["VNDL-DBC-01-01-12-01"]]}]}
                ),
                Response({"valueRanges": [{"values": [[5]]}]}),
            ]
        )
        with self.assertRaisesRegex(source.SheetSourceError, "thiếu SKU/Location"):
            source._monthly_inventory_values(
                session,
                "base",
                "'Onhand VNDL'",
                source._Budget(10000),
                "Onhand VNDL",
                ["sku-range", "location-range"],
                "H",
                2,
                12,
                row_count=3,
            )


class Session:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return next(self.responses)


def metadata(titles):
    return Response(
        {
            "sheets": [
                {"properties": {"title": title, "sheetId": i, "hidden": i == 2}}
                for i, title in enumerate(titles)
            ]
        }
    )


def workbook(tabs):
    stream = io.BytesIO()
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relationships = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    root = ET.Element("{" + main + "}workbook")
    sheets = ET.SubElement(root, "{" + main + "}sheets")
    rels = ET.Element(
        "Relationships", xmlns="http://schemas.openxmlformats.org/package/2006/relationships"
    )
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for i, (title, rows) in enumerate(tabs, 1):
            ET.SubElement(
                sheets,
                "{" + main + "}sheet",
                {"name": title, "sheetId": str(i), "{" + relationships + "}id": "rId" + str(i)},
            )
            ET.SubElement(
                rels,
                "Relationship",
                {
                    "Id": "rId" + str(i),
                    "Target": "worksheets/sheet" + str(i) + ".xml",
                    "Type": relationships + "/worksheet",
                },
            )
            archive.writestr(
                "xl/worksheets/sheet" + str(i) + ".xml",
                sheet_xml(rows[0] if rows else [], rows[1:]),
            )
        archive.writestr("xl/workbook.xml", ET.tostring(root, encoding="utf-8"))
        archive.writestr("xl/_rels/workbook.xml.rels", ET.tostring(rels, encoding="utf-8"))
    return stream.getvalue()


class SheetSourceTests(unittest.TestCase):
    def test_month_filter_uses_location_month_and_excludes_previous_month(self):
        rows = [
            ["Sku", "Location_id", "WMS Qty"],
            ["old", "VNDL-DBC-01-01-11-01", "bad-old-qty"],
            ["new", "VNDL-DBC-01-01-12-01", "2"],
            ["next", "VNDL-DBC-01-01-1-01", "3"],
        ]
        self.assertEqual(source._month_rows(rows, 12), [rows[0], rows[2]])
        self.assertEqual(source._month_rows(rows, 1), [rows[0], rows[3]])

    def test_unknown_month_is_kept_for_validation(self):
        rows = [["Sku", "Location_id", "WMS Qty"], ["123", "invalid", "1"]]
        self.assertEqual(source._month_rows(rows, 12), rows)

    def test_compact_reads_only_inventory_columns_and_keeps_all_rows(self):
        session = Session(
            [
                Response({"values": [["Name", "Sku", "Actual Qty", "WMS Qty", "Location_id"]]}),
                Response(
                    {
                        "valueRanges": [
                            {"values": [["123_456", "789_123"]]},
                            {"values": [["VNDL-DBC-01-01-12-01", "VNDL-DRT-01-01-12-01"]]},
                            {"values": [["4", "2"]]},
                        ]
                    }
                ),
            ]
        )
        result = source._inventory_values(
            session, "https://example.invalid", "'VNDL'", source._Budget(10000), "VNDL"
        )
        self.assertEqual(
            result["values"][1:],
            [["123_456", "VNDL-DBC-01-01-12-01", "4"], ["789_123", "VNDL-DRT-01-01-12-01", "2"]],
        )
        self.assertEqual(
            session.calls[1][1]["params"]["ranges"], ["'VNDL'!B2:B", "'VNDL'!E2:E", "'VNDL'!D2:D"]
        )

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.token = self.directory / "google-sheet-token.json"
        self.token.write_text("{}")

    @contextmanager
    def google(self, responses):
        session = Session(responses)
        credentials = SimpleNamespace(to_json=Mock(return_value="{}"))
        factory = Mock(return_value=credentials)
        modules = {
            name: ModuleType(name)
            for name in (
                "google",
                "google.oauth2",
                "google.oauth2.credentials",
                "google.auth",
                "google.auth.transport",
                "google.auth.transport.requests",
            )
        }
        modules["google.oauth2.credentials"].Credentials = SimpleNamespace(
            from_authorized_user_file=factory
        )
        modules["google.auth.transport.requests"].AuthorizedSession = lambda ignored: session
        with patch.dict(sys.modules, modules):
            yield session, credentials, factory

    def read_private(self, budget=100000):
        return source.read_sheets({"private_sheet": True}, self.directory, budget, "VNDB")

    def test_setup_large_grid_only_reads_one_cell_per_inventory_tab(self):
        titles = ["VNDB's Inventory", "VNDB Damage After", "VNDB Mapping", "VNDL Inventory"]
        reply = Response(
            {
                "sheets": [
                    {
                        "properties": {
                            "title": title,
                            "sheetId": i,
                            "hidden": True,
                            "gridProperties": {"rowCount": 1000000, "columnCount": 100},
                        }
                    }
                    for i, title in enumerate(titles)
                ]
            }
        )
        with (
            self.google([reply, Response({"values": [["header"]]}), Response({})]) as (
                session,
                credentials,
                _,
            ),
            patch.dict("os.environ", {"DEM_MAX_ROWS": "1"}),
        ):
            result = source.verify_sheet_access(
                {"private_sheet": True}, self.directory, 4096, "VNDB"
            )
        self.assertIsNone(result)  # A probe must not masquerade as inventory.
        self.assertEqual(
            [unquote(call[0]).split("/values/")[-1] for call in session.calls[1:]],
            ["'VNDB''s Inventory'!A1", "'VNDB Damage After'!A1"],
        )
        credentials.to_json.assert_called_once()

    def test_setup_checks_both_sites_and_commits_refreshed_candidate(self):
        from scripts.setup_sheet import configure

        configured_id = "custom_inventory_workbook_1234567890"
        (self.directory / "source-settings.json").write_text(
            json.dumps({"inventory_sheet_id": configured_id}), encoding="utf-8"
        )
        replies = [metadata(["VNDL Inventory", "VNDB Inventory"]), Response({})] * 2
        with self.google(replies) as (session, credentials, _):
            credentials.to_json.return_value = '{"account":"refreshed"}'
            configure(self.directory, True, ["VNDL", "VNDB"], candidate_token={"account": "new"})
        self.assertTrue(all(configured_id in call[0] for call in session.calls))
        self.assertEqual(
            [unquote(session.calls[i][0]).split("/values/")[-1] for i in (1, 3)],
            ["'VNDL Inventory'!A1", "'VNDB Inventory'!A1"],
        )
        self.assertEqual(json.loads(self.token.read_text()), {"account": "refreshed"})

    def test_setup_second_site_denied_preserves_saved_account_and_configuration(self):
        from scripts.setup_sheet import configure

        self.token.write_text('{"account":"old"}')
        config = self.directory / "bot.json"
        config.write_text('{"enabled":false}')
        replies = [
            metadata(["VNDL Inventory", "VNDB Inventory"]),
            Response({}),
            metadata(["VNDL Inventory", "VNDB Inventory"]),
            Response({"secret": "body"}, 403),
        ]
        with self.google(replies), self.assertRaises(source.SheetSourceError) as caught:
            configure(self.directory, True, ["VNDL", "VNDB"], candidate_token={"account": "new"})
        self.assertEqual(caught.exception.setup_site, "VNDB")
        self.assertEqual(caught.exception.code, 403)
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(json.loads(self.token.read_text()), {"account": "old"})
        self.assertEqual(json.loads(config.read_text()), {"enabled": False})

    def test_setup_missing_warehouse_or_oversized_response_does_not_save_token(self):
        cases = [
            [metadata(["VNDL Inventory"])],
            [metadata(["VNDB Inventory"]), Response({"values": [["x" * 5000]]})],
            [metadata(["VNDB Inventory"]), Response({"values": [["a", "b"]]})],
        ]
        for replies in cases:
            with self.subTest(replies=len(replies)), self.google(replies) as (_, credentials, _):
                with self.assertRaises(source.SheetSourceError):
                    source.verify_sheet_access(
                        {"private_sheet": True}, self.directory, 4096, "VNDB"
                    )
                credentials.to_json.assert_not_called()

    def test_all_inventory_tabs_include_hidden_and_skip_configuration_and_other_warehouses(self):
        titles = [
            "VNDB - Dame BF",
            "SURPLUS - VNDB Damage After",
            "SURPLUS - VNDB Missing After",
            "VNDB - Cell list.26",
            "VNDB Mapping",
            "VNDB-CẤU HÌNH",
            "VNDL - Dame BF",
            "XVNDB Damage",
            "VNDBX Damage",
        ]
        replies = [metadata(titles)] + [
            Response(
                {
                    "values": [
                        ["Sku", "Location_id", "WMS Qty"],
                        [str(i), "VNDB-DWH-01-01-11-01", "1"],
                    ]
                }
            )
            for i in range(2)
        ]
        with self.google(replies) as (session, credentials, factory):
            snapshot = self.read_private()
        self.assertEqual([tab.title for tab in snapshot.tabs], titles[:2])
        self.assertEqual(snapshot.tabs[1].rows[1][0], "1")
        self.assertEqual(snapshot.skipped, tuple(titles[2:6]))
        self.assertEqual(len(session.calls), 3)
        self.assertTrue(all(call[1]["stream"] for call in session.calls))
        self.assertEqual(factory.call_args.kwargs["scopes"], source.SCOPES)
        self.assertEqual(credentials.to_json.call_count, 1)
        from dem_bot.reconcile_bot import parse_sheets, compare

        expected, zones, sources = parse_sheets(snapshot, "VNDB")
        self.assertEqual(len(sources), 2)
        self.assertEqual(sum(expected.values()), 2)
        rows = [
            {"sku": str(i), "location": "VNDB-DWH-01-01-11-01", "quantity": 1} for i in range(4)
        ]
        result = compare(expected, zones, rows, "VNDB", month=11)
        self.assertEqual([row[-1] for row in result].count("match"), 2)
        self.assertEqual([row[-1] for row in result].count("wms-only"), 2)

    def test_quotes_in_titles_use_escaped_a1_not_a_single_gid(self):
        title = "VNDB's Damage After"
        with self.google([metadata([title]), Response({"values": []})]) as (session, _, _):
            snapshot = self.read_private()
        self.assertEqual(snapshot.tabs[0].title, title)
        self.assertTrue(unquote(session.calls[1][0]).endswith("/values/'VNDB''s Damage After'"))
        self.assertNotIn("gid=", session.calls[1][0])

    def test_imbc_tab_ids_are_not_fetched_even_after_renaming(self):
        for sheet_id in (610641015, 1477393123):
            with self.subTest(sheet_id=sheet_id):
                reply = Response(
                    {
                        "sheets": [
                            {"properties": {"title": "VNDB Inventory", "sheetId": 1}},
                            {"properties": {"title": "VNDB Renamed", "sheetId": sheet_id}},
                            {"properties": {"title": "VNDB IMBC", "sheetId": 2}},
                        ]
                    }
                )
                with self.google([reply, Response({"values": []})]) as (session, _, _):
                    snapshot = self.read_private()
                self.assertEqual([tab.title for tab in snapshot.tabs], ["VNDB Inventory"])
                self.assertEqual(snapshot.skipped, ("VNDB Renamed", "VNDB IMBC"))
                self.assertEqual(len(session.calls), 2)

    def test_public_workbook_skips_imbc_before_parsing_its_rows(self):
        for site in ("VNDB", "VNDL"):
            with self.subTest(site=site):
                title = site + " - imbc"
                body = workbook(
                    [
                        (site + " Inventory", [["Sku", "Location_id", "WMS Qty"]]),
                        (title, [["invalid inventory layout"]]),
                    ]
                )
                with patch.object(source, "urlopen", return_value=io.BytesIO(body)):
                    snapshot = source.read_sheets({}, self.directory, 100000, site)
                self.assertEqual([tab.title for tab in snapshot.tabs], [site + " Inventory"])
                self.assertEqual(snapshot.skipped, (title,))

    def test_empty_values_still_record_the_inventory_tab(self):
        with self.google(
            [
                metadata(["VNDB - Dame BF", "VNDB Damage After"]),
                Response({}),
                Response({"values": []}),
            ]
        ):
            snapshot = self.read_private()
        self.assertEqual([tab.rows for tab in snapshot.tabs], [[], []])

    def test_second_tab_http_failure_aborts_snapshot_with_safe_tab_diagnostic(self):
        titles = ["VNDB - Dame BF", "VNDB Damage After"]
        with self.google(
            [
                metadata(titles),
                Response({"values": [["valid"]]}),
                Response({"token": "secret"}, 403),
            ]
        ) as (_, credentials, _):
            with self.assertRaises(source.SheetSourceError) as caught:
                self.read_private()
        self.assertEqual(caught.exception.title, titles[1])
        self.assertEqual(caught.exception.code, 403)
        self.assertNotIn("secret", str(caught.exception))
        credentials.to_json.assert_not_called()

    def test_total_budget_is_shared_by_metadata_token_and_all_tabs(self):
        replies = [
            metadata(["VNDB First", "VNDB Second"]),
            Response({"values": [["A"]] * 5}),
            Response({"values": [["B"]] * 5}),
        ]
        limit = self.token.stat().st_size + sum(len(reply.body) for reply in replies) - 1
        self.assertTrue(all(len(reply.body) < limit for reply in replies))
        with self.google(replies) as (session, credentials, _):
            with self.assertRaises(source.SheetSourceError) as caught:
                self.read_private(limit)
        self.assertEqual(caught.exception.title, "VNDB Second")
        self.assertEqual(len(session.calls), 3)
        credentials.to_json.assert_not_called()

    def test_oversized_token_is_rejected_before_credentials_are_parsed(self):
        self.token.write_text("x" * 100)
        with self.google([]) as (_, _, factory):
            with self.assertRaises(source.SheetSourceError):
                self.read_private(99)
        factory.assert_not_called()

    def test_invalid_tab_shape_and_total_row_limit_fail_visibly(self):
        with self.google([metadata(["VNDB First"]), Response({"values": "invalid"})]):
            with self.assertRaises(source.SheetSourceError) as caught:
                self.read_private()
        self.assertEqual(caught.exception.title, "VNDB First")
        with (
            patch.dict("os.environ", {"DEM_MAX_ROWS": "1"}),
            self.google(
                [
                    metadata(["VNDB First", "VNDB Second"]),
                    Response({"values": [["a"], ["b"]]}),
                    Response({"values": [["c"], ["d"]]}),
                ]
            ),
        ):
            with self.assertRaises(source.SheetSourceError) as caught:
                self.read_private()
        self.assertEqual(caught.exception.title, "VNDB Second")

    def test_duplicate_candidate_titles_and_no_inventory_tabs_are_not_silent_success(self):
        for titles in [["VNDB - Dame BF", "vndb - dame bf"], ["VNDB Cell List", "VNDL Dame BF"]]:
            with self.subTest(titles=titles), self.google([metadata(titles)]):
                with self.assertRaises(source.SheetSourceError):
                    self.read_private()

    def test_public_workbook_reads_every_matching_inventory_tab(self):
        rows = [["Sku", "Location_id", "WMS Qty"], ["001", "VNDB-DWH-01-01-11-01", "2"]]
        body = workbook(
            [
                ("VNDB - Dame BF", rows),
                ("SURPLUS - VNDB Damage After", rows),
                ("VNDB - Cell list.26", [["configuration"]]),
                ("VNDL - Dame BF", rows),
            ]
        )
        with patch.object(source, "urlopen", return_value=io.BytesIO(body)) as opener:
            snapshot = source.read_sheets({"private_sheet": False}, self.directory, 100000, "VNDB")
        self.assertEqual(
            [tab.title for tab in snapshot.tabs], ["VNDB - Dame BF", "SURPLUS - VNDB Damage After"]
        )
        self.assertEqual(snapshot.tabs[0].rows, rows)
        self.assertEqual(snapshot.skipped, ("VNDB - Cell list.26",))
        self.assertTrue(opener.call_args.args[0].endswith("export?format=xlsx"))

    def test_public_html_or_oversized_workbook_is_not_accepted_as_partial_data(self):
        with patch.object(source, "urlopen", return_value=io.BytesIO(b"<html>sign in</html>")):
            with self.assertRaises(source.SheetSourceError):
                source.read_sheets({}, self.directory, 10000, "VNDB")
        body = workbook([("VNDB - Dame BF", [["Sku"]])])
        with (
            patch.object(source, "urlopen", return_value=io.BytesIO(body)),
            patch.object(source, "MAX_UNCOMPRESSED_BYTES", 10),
        ):
            with self.assertRaises(source.SheetSourceError):
                source.read_sheets({}, self.directory, 100000, "VNDB")

    def test_invalid_warehouse_never_contacts_google(self):
        with patch.object(source, "urlopen") as opener:
            with self.assertRaises(source.SheetSourceError):
                source.read_sheets({}, self.directory, 10000, "UNKNOWN")
        opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
