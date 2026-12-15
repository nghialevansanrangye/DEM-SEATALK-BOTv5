import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from dem_bot import ai_settings
from dem_bot.commands import default_registry
from dem_bot.conversation import Conversation, account_scope


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        ai_settings.save(self.root, {"enabled": True, "model": "test:local"})
        self.model = Mock(return_value={"command": "", "question": "Bạn cần kho nào?"})
        self.now = 10
        self.chat = Conversation(self.root, self.model, lambda: self.now)
        self.registry = default_registry()
        self.key = ("account", "actor", "group", "thread")

    def route(self, text, key=None):
        return self.chat.route(key or self.key, text, self.registry)

    def test_exact_commands_bypass_ai(self):
        self.assertEqual(self.route("sheet VNDL 7 day"), "sheet VNDL 7 day")
        self.model.assert_not_called()

    def test_followup_receives_only_own_history(self):
        self.route("Bạn giúp mình với")
        self.route("Kho L nhé")
        messages = self.model.call_args.args[1]
        self.assertTrue(any(m["content"] == "Bạn giúp mình với" for m in messages))
        self.route("Chào bạn", ("other", "actor", "group", "thread"))
        self.assertEqual(len(self.model.call_args.args[1]), 2)

    def test_proposal_requires_exact_confirmation_once(self):
        self.model.return_value = {"command": "sheet VNDL 12/12/2026", "question": ""}
        self.assertEqual(self.route("Lấy dữ liệu kho L ngày 12/12/2026 nhé")["code"], "ai_review")
        self.assertEqual(self.route("đúng"), "sheet VNDL 12/12/2026")
        self.assertFalse(self.route("đúng")["ok"])

    def test_switch_warehouse_followup_preserves_date_without_another_ai_call(self):
        self.model.return_value = {"command": "sheet VNDL 12/12/2026", "question": ""}
        self.route("Lấy dữ liệu kho L ngày 12/12/2026 nhé")
        self.model.reset_mock()
        reply = self.route("Kho B cũng vậy")
        self.assertEqual(reply["proposed_command"], "sheet VNDB 12/12/2026")
        self.model.assert_not_called()
        self.assertEqual(self.route("đúng"), "sheet VNDB 12/12/2026")

    def test_other_actor_thread_or_account_cannot_confirm(self):
        self.model.return_value = {"command": "trợ giúp", "question": ""}
        self.route("Giúp mình với")
        for key in (("other", "actor", "group", "thread"), ("account", "other", "group", "thread"),
                    ("account", "actor", "group", "other")):
            self.assertFalse(self.route("đúng", key)["ok"])
        self.assertEqual(self.route("đúng"), "trợ giúp")

    def test_expiration_cancel_clear_and_new_command_invalidate(self):
        self.model.return_value = {"command": "trợ giúp", "question": ""}
        for action in ("time", "hủy", "dừng", "clear", "trạng thái"):
            self.route("Giúp mình với")
            if action == "time":
                self.now += 301
            elif action == "clear":
                self.chat.clear()
            else:
                self.route(action)
            self.assertFalse(self.route("đúng")["ok"])

    def test_model_cannot_propose_send_rack_or_delete(self):
        for command in ("xác nhận gửi mail", "xác nhận gửi mail SPX", "rack VNDL RIB001", "qc xóa"):
            self.model.return_value = {"command": command, "question": ""}
            self.assertFalse(self.route("Giúp mình với")["ok"])
            self.assertFalse(self.route("đúng")["ok"])

    def test_model_cannot_invent_dates_or_switch_warehouse(self):
        for command in ("sheet VNDL 10/12/2026", "sheet VNDB 12/12/2026"):
            self.model.return_value = {"command": command, "question": ""}
            self.assertFalse(self.route("Lấy dữ liệu kho L ngày 12/12/2026 nhé")["ok"])

    def test_malformed_model_output_and_user_input_are_rejected(self):
        for answer in (None, {}, {"command": [], "question": ""},
                       {"command": "help", "question": "question"},
                       {"command": "", "question": ""},
                       {"command": "", "question": "x" * 1501}):
            self.model.return_value = answer
            self.assertFalse(self.route("Giúp mình với")["ok"])
        for text in (None, "", "x" * 513):
            self.assertFalse(self.route(text)["ok"])

    def test_settings_corrupt_fail_closed_and_active_channel_cleanup(self):
        self.route("Xin chào")
        self.assertTrue(self.chat.active_channel("actor", "group", "thread"))
        self.chat.clear_actor_group("actor", "group")
        self.assertFalse(self.chat.active_channel("actor", "group", "thread"))
        (self.root / "ai-settings.json").write_text("invalid")
        self.assertFalse(self.chat.enabled())
        with self.assertRaises(ValueError):
            ai_settings.read(self.root)

    def test_clear_during_inference_discards_response(self):
        def respond(*_):
            self.chat.clear()
            return {"command": "trợ giúp", "question": ""}
        self.model.side_effect = respond
        self.assertFalse(self.route("Giúp mình với")["ok"])

    def test_exact_command_during_inference_runs_and_discards_old_response(self):
        routed = []
        def respond(*_):
            routed.append(self.route("trợ giúp"))
            return {"command": "trạng thái", "question": ""}
        self.model.side_effect = respond
        self.assertFalse(self.route("Giúp mình với")["ok"])
        self.assertEqual(routed, ["trợ giúp"])
        self.assertFalse(self.route("đúng")["ok"])

    def test_history_is_bounded_and_expires(self):
        for _ in range(10):
            self.route("Xin chào")
        self.assertLessEqual(len(self.model.call_args.args[1]), 12)
        self.now += 1801
        self.route("Xin chào")
        self.assertEqual(len(self.model.call_args.args[1]), 2)

    def test_error_does_not_leak_details_or_fallback(self):
        self.model.side_effect = RuntimeError("secret")
        result = self.route("Xin chào")
        self.assertEqual(result["code"], "ai_unavailable")
        self.assertNotIn("secret", result["message"])
        self.assertEqual(self.route("trợ giúp"), "trợ giúp")

    def test_configuration_roundtrip_and_disable(self):
        ai_settings.save(self.root, {"enabled": False, "model": "local"})
        self.assertEqual(self.route("Xin chào"), "Xin chào")
        self.model.assert_not_called()
        for values in ({"enabled": "true", "model": "local"}, {"enabled": True, "model": "x:cloud"}):
            with self.assertRaises(ValueError):
                ai_settings.save(self.root, values)

    @patch("dem_bot.wms_sessions.status")
    def test_account_scope_changes_on_account_and_config_only(self, status):
        status.return_value = {"VNDL": {"account": "a", "connected": False}}
        original = account_scope(self.root, "owner")
        status.return_value["VNDL"]["connected"] = True
        self.assertEqual(original, account_scope(self.root, "owner"))
        status.return_value["VNDL"]["account"] = "b"
        self.assertNotEqual(original, account_scope(self.root, "owner"))
