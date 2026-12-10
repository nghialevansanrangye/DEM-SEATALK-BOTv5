import unittest

from dem_bot.commands import (
    CommandError,
    CommandRegistry,
    CommandSpec,
    default_registry,
)


class CommandTests(unittest.TestCase):
    def test_qc_accepts_carrier_neutral_tracking_numbers(self):
        registry = default_registry()
        for awb in ("GYMER79G", "123456789", "GHN-123_45", "SPXVN123B"):
            for command, expected in (
                (f"qc xem VNDL {awb}", "ri.qc.preview"),
                (f"qc good {awb} 123_456 1", "ri.qc.good"),
                (f"qc dame {awb} 123_456 1 wh 100 | QC note | Judge note", "ri.qc.damage"),
                (f"qc bỏ {awb} 123_456 good", "ri.qc.remove_entry"),
                (f"qc bỏ {awb}", "ri.qc.remove_order"),
            ):
                with self.subTest(command=command):
                    self.assertEqual(registry.parse(command).command_id, expected)
        for awb in ("BAD;CODE", "BAD|CODE", "A" * 81):
            with self.assertRaises(CommandError):
                registry.parse(f"qc good {awb} 123_456 1")

    def test_optional_carrier_requires_date(self):
        for carrier in ("SPX", "GHN"):
            request = default_registry().parse("cập nhật sheet VNDB 19/11/2026 " + carrier)
            self.assertEqual(
                (request.site, request.done_date, request.return_3pl),
                ("VNDB", "19/11/2026", carrier),
            )
            request = default_registry().parse("cập nhật sheet 19/11/2026 " + carrier.lower())
            self.assertEqual(request.return_3pl, carrier)
        for text in ("cập nhật sheet SPX", "cập nhật sheet 19/11/2026 OTHER"):
            with self.assertRaises(CommandError):
                default_registry().parse(text)

    def test_sheet_update_accepts_user_selected_date(self):
        for day in ("19/11/2026", "20/11/2026", "29/02/2028"):
            request = default_registry().parse("cập nhật sheet " + day)
            self.assertEqual(request.done_date, day)
            self.assertIsNone(request.site)
            request = default_registry().parse("cập nhật sheet VNDB " + day)
            self.assertEqual((request.site, request.done_date), ("VNDB", day))
        for day in ("31/11/2026", "29/02/2026", "19/11/26"):
            with self.assertRaises(CommandError):
                default_registry().parse("cập nhật sheet " + day)

    def setUp(self):
        self.registry = default_registry()

    def test_unicode_case_and_spacing_preserve_stable_command_ids(self):
        request = self.registry.parse("  ĐỐI   CHIẾU   vnDB ")
        self.assertEqual((request.command_id, request.site), ("inventory.reconcile", "VNDB"))
        self.assertEqual(self.registry.parse("kiem tra ton vndl").site, "VNDL")
        self.assertEqual(self.registry.parse("TRỢ GIÚP").command_id, "help")
        self.assertEqual(self.registry.parse("status").command_id, "status")

    def test_combined_reconcile_has_no_single_warehouse_scope(self):
        for text in (
            "check gap",
            "  CHECK   GAP  ",
            "đối chiếu cả hai",
            "ĐỐI CHIẾU 2 KHO",
            "đối chiếu VNDB và VNDL",
        ):
            with self.subTest(text=text):
                request = self.registry.parse(text)
                self.assertEqual(request.command_id, "inventory.reconcile_all")
                self.assertIsNone(request.site)
                self.assertIsNone(request.location)

    def test_location_request_derives_site_from_full_location(self):
        for text in (
            "check loc vndb-dwh-01-01-11-01",
            "kiểm tra vị trí VNDB-DWH-01-01-11-01",
            "tra loc VNDB-DWH-01-01-11-01",
        ):
            request = self.registry.parse(text)
            self.assertEqual(request.command_id, "location.check")
            self.assertEqual(request.site, "VNDB")
            self.assertEqual(request.location, "VNDB-DWH-01-01-11-01")

    def test_unknown_incomplete_or_combined_commands_never_parse(self):
        for text in (
            "đối chiếu",
            "check gap; help",
            "check gap all users",
            "đối chiếu VNDB; gửi mail",
            "check loc DWH",
            "check loc https://example.com",
            "__import__('os').system('whoami')",
            "help && whoami",
        ):
            with self.subTest(text=text), self.assertRaises(CommandError):
                self.registry.parse(text)

    def test_limits_and_location_month_validation(self):
        for text in (None, {}, "", "x" * 513, "help\n", "help\x00", "help\u200b"):
            with self.subTest(text=text), self.assertRaises(CommandError):
                self.registry.parse(text)
        for loc in ("VNDA-DWH-01-01-11-01", "VNDB-DWH-01-01-13-01"):
            with self.assertRaises(CommandError) as caught:
                self.registry.parse("check loc " + loc)
            self.assertEqual(caught.exception.code, "invalid_location")

    def test_registry_is_extendable_but_ambiguous_matches_are_rejected(self):
        registry = CommandRegistry()
        registry.register(CommandSpec("example.one", "One", ("test",), (r"test",)))
        self.assertEqual(registry.parse("test").command_id, "example.one")
        with self.assertRaises(ValueError):
            registry.register(CommandSpec("example.one", "Duplicate", (), (r"test",)))
        registry.register(CommandSpec("example.two", "Two", (), (r"test",)))
        with self.assertRaises(CommandError) as caught:
            registry.parse("test")
        self.assertEqual(caught.exception.code, "ambiguous_command")

    def test_help_descriptions_are_json_friendly_and_expose_valid_examples(self):
        for spec in self.registry.describe():
            self.assertIsInstance(spec["examples"], list)
            for example in spec["examples"]:
                self.assertEqual(self.registry.parse(example).command_id, spec["id"])


if __name__ == "__main__":
    unittest.main()
