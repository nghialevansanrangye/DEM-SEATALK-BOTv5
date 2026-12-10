import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from dem_bot import onhand_report as oh
from dem_bot.direct_wms import DirectWms, BASE
from tests.test_sheet_source import workbook


def file_content(site="VNDL"):
    return workbook(
        [
            (
                "Onhand",
                [
                    ["WHS", "SKU ID", "Location", "On-hand Qty"],
                    [site, "123_456", site + "-DBC-01-01-12-01", 2],
                    [site, "123_456", site + "-DBC-01-01-12-01", 3],
                    [site, "OLD", site + "-DBC-01-01-11-01", 99],
                    [site, "OTHER", site + "-NRP-01-01-12-01", 99],
                ],
            )
        ]
    )


class OnhandTests(unittest.TestCase):
    def test_invalid_returned_task_id_remains_unresolved_on_resume(self):
        for returned_id in ("not-an-id", 12, "RC1"):
            transport = Mock(site="VNDL")
            transport.create_onhand_export.return_value = {
                "retcode": 0,
                "data": {"task_id": returned_id},
            }
            with (
                self.subTest(task_id=returned_id),
                tempfile.TemporaryDirectory() as folder,
                patch.object(oh, "tasks", return_value={"RC1": {}}) as listing,
            ):
                for _ in range(2):
                    with self.assertRaisesRegex(oh.OnhandError, "mã tác vụ"):
                        oh.fetch(folder, "VNDL", 12, {"DBC"}, 50, transport=transport)
                listing.assert_called_once()
                transport.create_onhand_export.assert_called_once()
                transport.onhand_report.assert_not_called()

    def test_list_preserves_session_expiration_without_remote_message(self):
        from dem_bot.wms_sessions import authentication_expired

        transport = Mock()
        transport.onhand_report.return_value = {
            "retcode": -224011,
            "message": "private-cookie",
            "data": {},
        }
        with self.assertRaises(oh.OnhandError) as caught:
            oh.tasks(transport, 1, 2)
        self.assertTrue(authentication_expired(caught.exception))
        self.assertNotIn("private-cookie", str(caught.exception))

    def test_cancelled_run_never_creates_export(self):
        transport = Mock(site="VNDL")
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(oh.OnhandError):
            oh.fetch(folder, "VNDL", 12, {"DBC"}, 50, transport=transport, cancelled=lambda: True)
        transport.create_onhand_export.assert_not_called()

    def test_competing_new_exports_do_not_choose_arbitrary_file(self):
        transport = Mock(site="VNDL")
        transport.create_onhand_export.return_value = {"retcode": 0, "data": {}}
        entries = {
            f"RC{i}": dict(
                task_id=f"RC{i}",
                export_module=3,
                task_type=86,
                export_file_name=f"RC{i}_VNDL_ON-HAND_INVENTORY_MAP.xlsx",
                task_status=2,
                processed_percentage=100,
            )
            for i in (1, 2)
        }
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(oh, "tasks", side_effect=[{}, entries]),
        ):
            with self.assertRaises(oh.OnhandError):
                oh.fetch(folder, "VNDL", 12, {"DBC"}, 50, transport=transport)
        transport.onhand_report.assert_not_called()

    def test_download_is_bound_to_onhand_path_and_warehouse(self):
        url = (
            "https://wms.ssc.shopee.vn/oss_downloads/shopee-wms-s3-live/"
            "inventory_map/onhand/20261201/RC123_VNDL_ON-HAND_INVENTORY_MAP.xlsx"
        )
        self.assertEqual(oh.download_url(url, "VNDL"), url)
        for bad in (
            url.replace("VNDL", "VNDB"),
            url.replace("wms.ssc.shopee.vn", "evil.invalid"),
            url.replace("/onhand/", "/../"),
            url + "#fragment",
        ):
            with self.assertRaises(oh.OnhandError):
                oh.download_url(bad, "VNDL")

    def test_month_zone_and_batch_quantities(self):
        rows = oh.inventory(file_content(), "VNDL", 12, {"DBC"}, 50)
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(r["quantity"] for r in rows), 5)
        with self.assertRaises(oh.OnhandError):
            oh.inventory(file_content("VNDB"), "VNDL", 12, {"DBC"}, 50)

    def test_exact_create_payload_independent_of_ri(self):
        c = DirectWms("test", lambda: {})
        try:
            c._ready = True
            with patch.object(c, "_json", return_value={"retcode": 0, "data": {}}) as call:
                c.create_onhand_export()
            method, url, body = call.call_args.args
            self.assertEqual(
                (method, url), ("POST", BASE + "/api/v2/apps/basic/reportcenter/create_export_task")
            )
            self.assertEqual(body["task_type"], 86)
            self.assertEqual(body["export_module"], 3)
            self.assertEqual(
                json.loads(body["extra_data"]),
                dict(timeRange=1, module=3, taskType=86, include_batch="Y", export_angle=1),
            )
        finally:
            c.close()

    def test_empty_create_response_selects_new_matching_file_only(self):
        transport = Mock(site="VNDL")
        transport.create_onhand_export.return_value = {"retcode": 0, "data": {}}
        transport.onhand_report.return_value = file_content()
        old = dict(
            task_id="RC1",
            export_module=3,
            task_type=86,
            export_file_name="RC1_VNDL_ON-HAND_INVENTORY_MAP.xlsx",
        )
        new = dict(
            old,
            task_id="RC2",
            export_file_name="RC2_VNDL_ON-HAND_INVENTORY_MAP.xlsx",
            task_status=2,
            processed_percentage=100,
            download_link="https://wms.ssc.shopee.vn/rms_uss_downloads/api/file",
        )
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(
                oh,
                "tasks",
                side_effect=[{"RC1": old}, {"RC1": old, "RC2": new}, {"RC1": old, "RC2": new}],
            ),
        ):
            rows = oh.fetch(
                folder, "VNDL", 12, {"DBC"}, 50, transport=transport, sleep=lambda _: None
            )
            self.assertEqual(len(rows), 2)
            self.assertFalse((Path(folder) / "gap-onhand/pending-VNDL.json").exists())
            self.assertFalse((Path(folder) / "gap-onhand" / new["export_file_name"]).exists())
            self.assertFalse((Path(folder) / "ri-reports").exists())
        transport.create_onhand_export.assert_called_once()
        transport.ri_report.assert_not_called()

    def test_lost_create_response_does_not_repeat_post(self):
        transport = Mock(site="VNDL")
        transport.create_onhand_export.side_effect = TimeoutError()
        with tempfile.TemporaryDirectory() as folder, patch.object(oh, "tasks", return_value={}):
            with self.assertRaises(oh.OnhandError):
                oh.fetch(folder, "VNDL", 12, {"DBC"}, 50, transport=transport)
            with self.assertRaises(oh.OnhandError):
                oh.fetch(folder, "VNDL", 12, {"DBC"}, 50, transport=transport, timeout=0)
        transport.create_onhand_export.assert_called_once()

    def test_old_wrong_warehouse_and_ri_files_are_not_downloaded(self):
        transport = Mock(site="VNDL")
        transport.create_onhand_export.return_value = {"retcode": 0, "data": {}}
        entries = {
            "RC1": dict(
                task_id="RC1",
                export_module=3,
                task_type=86,
                export_file_name="RC1_VNDB_ON-HAND_INVENTORY_MAP.xlsx",
            ),
            "RC2": dict(
                task_id="RC2",
                export_module=11,
                task_type=201,
                export_file_name="RC2_VNDL_RI_ORDER_REPORT.xlsx",
            ),
        }
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(oh, "tasks", side_effect=[{}, entries]),
        ):
            with self.assertRaises(oh.OnhandError):
                oh.fetch(
                    folder,
                    "VNDL",
                    12,
                    {"DBC"},
                    50,
                    transport=transport,
                    monotonic=Mock(side_effect=[0, 0, 2]),
                    timeout=1,
                    sleep=lambda _: None,
                )
        transport.onhand_report.assert_not_called()
