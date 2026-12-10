import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from dem_bot import restart
from dem_bot.commands import default_registry


class RestartTests(unittest.TestCase):
    def tearDown(self):
        restart.register(None)

    def test_commands_distinguish_sheet_and_bot(self):
        registry = default_registry()
        self.assertEqual(registry.parse("cập nhật bot").command_id, "bot.restart")
        self.assertEqual(registry.parse("cập nhật sheet").command_id, "report.export")

    def test_unregistered_desktop_rejected(self):
        restart.register(None)
        self.assertFalse(restart.prepare()["ok"])

    def test_commit_once_and_relaunch_after_workers_finish(self):
        callback = Mock()
        restart.register(callback)
        runtime = SimpleNamespace(receiver=Mock(), worker=Mock())
        with patch.object(restart.os, "execv") as execute:
            restart.relaunch(runtime)
            execute.assert_not_called()
            restart.commit()
            restart.commit()
            callback.assert_called_once()
            restart.relaunch(runtime)
            runtime.receiver.thread.join.assert_called_once()
            runtime.worker.thread.join.assert_called_once()
            execute.assert_called_once()
