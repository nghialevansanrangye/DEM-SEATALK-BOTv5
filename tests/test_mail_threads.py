"""Read-only mailbox selection and scoped cached lookup regressions."""

from contextlib import closing
from datetime import date
import sqlite3
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from dem_bot import mail_report, mail_threads
from dem_bot.commands import default_registry, CommandError
from dem_bot.desktop import DesktopController
from dem_bot.local_ui import API_METHODS
import test_mail_accounts


class MailThreadTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_mail_accounts.MailAccountTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.db = self.fixture.db
        self.root = self.fixture.root

    def offers(self, session=None):
        with patch.object(
            mail_report, "_authorized_session", return_value=session or self.fixture.session()
        ):
            return mail_threads.list_choices(self.db, self.root, "desktop", "09/12/2026")

    def test_choice_is_read_only_and_selected_thread_skips_listing_and_label(self):
        session = self.fixture.session()
        session.labels = []
        result = self.offers(session)
        choice = result["data"]["choices"][0]["choice"]
        self.assertEqual(session.posts, [])
        self.assertTrue(any("q" in kwargs.get("params", {}) for _, kwargs in session.gets))
        mail_threads.select_choice(self.db, self.root, "desktop", choice)
        config = {
            **self.fixture.config,
            "preferred_threads": mail_threads.preferences(self.db, "owner@example.com"),
        }
        session.gets.clear()
        with patch.object(mail_report, "_authorized_session", return_value=session):
            preview = mail_report._prepare_mail_preview(self.root, config, date(2026, 12, 9))
        self.assertEqual(preview["thread_id"], "current")
        self.assertFalse(any(url.endswith(("/threads", "/labels")) for url, _ in session.gets))

    def test_choice_rejects_wrong_owner_expiry_and_other_account(self):
        choice = self.offers()["data"]["choices"][0]["choice"]
        with self.assertRaises(mail_report.MailReportError):
            mail_threads.select_choice(self.db, self.root, "other-owner", choice)
        self.fixture.activate("other@example.com")
        with self.assertRaises(mail_report.MailReportError):
            mail_threads.select_choice(self.db, self.root, "desktop", choice)
        self.fixture.activate("owner@example.com")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("UPDATE email_thread_offers SET expires=0")
        with self.assertRaises(mail_report.MailReportError):
            mail_threads.select_choice(self.db, self.root, "desktop", choice)

    def test_switch_during_discovery_does_not_publish_offers(self):
        config = self.fixture.config
        with patch.object(
            mail_report,
            "_configuration",
            side_effect=[config, {**config, "sender": "other@example.com"}],
        ):
            with self.assertRaisesRegex(mail_report.MailReportError, "đã đổi"):
                self.offers()

    def test_ambiguous_threads_are_offered_not_automatically_selected(self):
        result = self.offers(self.fixture.session(("one", "two")))
        self.assertEqual(len(result["data"]["choices"]), 2)
        self.assertEqual(mail_threads.preferences(self.db, "owner@example.com"), {})

    def test_ready_cache_is_scoped_to_account_and_explicit_choice_overrides(self):
        self.offers()
        with closing(sqlite3.connect(self.db)) as cx, cx:
            mail_report._initialize(cx)
            cx.execute(
                "INSERT INTO email_month_threads VALUES(?,?,?,?,?,?,?)",
                ("owner@example.com", "2026-12", "cached", "", "", "ready", 1),
            )
            cx.execute(
                "INSERT INTO email_month_threads VALUES(?,?,?,?,?,?,?)",
                ("other@example.com", "2026-11", "foreign", "", "", "ready", 1),
            )
        self.assertEqual(
            mail_threads.preferences(self.db, "owner@example.com"),
            {"2026-12": {"thread_id": "cached", "explicit": False}},
        )
        choice = self.offers()["data"]["choices"][0]["choice"]
        mail_threads.select_choice(self.db, self.root, "desktop", choice)
        self.assertEqual(
            mail_threads.preferences(self.db, "owner@example.com")["2026-12"],
            {"thread_id": "current", "explicit": True},
        )

    def test_invalid_date_and_choice_do_not_access_gmail(self):
        with patch.object(mail_report, "_authorized_session") as session:
            with self.assertRaises(mail_report.MailReportError):
                mail_threads.list_choices(self.db, self.root, "desktop", "31/02/2026")
            with self.assertRaises(mail_report.MailReportError):
                mail_threads.select_choice(self.db, self.root, "desktop", "bad")
            session.assert_not_called()

    def test_command_and_desktop_routes_share_account_selection(self):
        registry = default_registry()
        request = registry.parse("tìm luồng mail 09/12/2026")
        self.assertEqual((request.command_id, request.done_date), ("email.threads", "09/12/2026"))
        self.assertEqual(
            registry.parse("chọn luồng mail abcdef1234567890").args["choice"], "abcdef1234567890"
        )
        with self.assertRaises(CommandError):
            registry.parse("tìm luồng mail 31/02/2026")
        controller = object.__new__(DesktopController)
        controller.runtime = SimpleNamespace(db=self.db, data_dir=self.root, owner="desktop")
        controller.closed = False
        self.assertIn("mail_threads", API_METHODS)
        with patch.object(mail_report, "_authorized_session", return_value=self.fixture.session()):
            result = controller.mail_threads("list", {"day": "09/12/2026"})
        choice = result["data"]["choices"][0]["choice"]
        self.assertTrue(controller.mail_threads("select", {"choice": choice})["ok"])
        self.assertFalse(controller.mail_threads("list", {"day": []})["ok"])
        self.assertFalse(controller.mail_threads("other", {})["ok"])


if __name__ == "__main__":
    unittest.main()
