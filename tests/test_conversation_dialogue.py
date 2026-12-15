"""Conversation consent and clarification tests, with no external effects."""

import sqlite3
from contextlib import closing
from unittest.mock import patch

from tests.test_conversation import ConversationTests
from dem_bot.conversation_view import approval, mail_stamp


class DialogueTests(ConversationTests):
    def test_natural_approval_is_bounded_and_one_shot(self):
        for phrase in ('ok', 'oke', 'đồng ý', 'làm đi', 'ok làm đi', 'gửi đi'):
            self.model.return_value = {'command': 'sheet VNDL 12/12/2026', 'question': ''}
            reply = self.route('Lấy dữ liệu kho L 12/12/2026 giúp mình')
            self.assertNotIn('sheet VNDL', reply['message'])
            self.assertEqual(self.route(phrase), 'sheet VNDL 12/12/2026')
            self.assertFalse(self.route(phrase)['ok'])
        for phrase in ('ok nhưng đổi kho', 'không đồng ý', 'chưa gửi', 'dung', '...', 'ok?'):
            self.assertFalse(approval(phrase))

    def test_failed_interpretation_retains_explanation_context(self):
        self.model.return_value = {'command': 'invalid', 'question': ''}
        result = self.route('Mấy box hồi sáng đó')
        self.assertNotIn('lệnh mẫu', result['message'])
        self.model.return_value = {'command': '', 'question': 'Bạn muốn ngày nào?'}
        self.route('Ý tôi là cập nhật sheet kho L')
        self.assertTrue(any(m['content'] == 'Mấy box hồi sáng đó' for m in self.model.call_args.args[1]))

    def test_mail_prepare_runs_without_asking_for_command(self):
        self.assertEqual(self.registry.parse(self.route('gửi mail WH')).command_id, 'email.prepare')
        self.model.assert_not_called()

    def test_prepared_mail_approval_bound_to_draft(self):
        db = self.root / 'bot.sqlite3'
        with closing(sqlite3.connect(db)) as cx, cx:
            cx.execute('CREATE TABLE pending_email_reports (owner,report_path,created_at,sender,recipients,subject,mail_preview,state)')
            cx.execute("INSERT INTO pending_email_reports VALUES ('owner','a.xlsx',1,'sender','recipient','subject','preview','pending')")
        self.assertIsNotNone(mail_stamp(self.root))
        result = {'ok': True, 'command': 'email.prepare', 'data': {'confirmation_required': True},
                  'message': 'Kiểm tra xong, gửi `xác nhận gửi mail` để gửi.'}
        self.chat.remember(self.key, 'gửi mail', result)
        self.assertNotIn('`', result['message'])
        self.assertEqual(self.route('ok'), 'xác nhận gửi mail')
        self.assertFalse(self.route('ok')['ok'])
        self.chat.remember(self.key, 'gửi mail', result)
        with closing(sqlite3.connect(db)) as cx, cx:
            cx.execute("UPDATE pending_email_reports SET report_path='b.xlsx'")
        self.assertFalse(self.route('gửi đi')['ok'])

    def test_model_proposed_preparation_never_sends(self):
        self.model.return_value = {'command': 'gửi mail', 'question': ''}
        self.assertEqual(self.route('Chuẩn bị báo cáo WH giúp mình với'), 'gửi mail')
        self.assertFalse(self.route('ok')['ok'])

    def test_change_warehouse_invalidates_old_proposal(self):
        self.model.return_value = {'command': 'sheet VNDL 12/12/2026', 'question': ''}
        self.route('Lấy dữ liệu kho L 12/12/2026')
        self.route('đổi sang kho B')
        self.assertEqual(self.route('ok'), 'sheet VNDB 12/12/2026')

    def test_today_date_evidence(self):
        from datetime import date
        self.model.return_value = {'command': 'sheet VNDL 14/12/2026', 'question': ''}
        with patch('dem_bot.natural_commands.local_day', return_value=date(2026, 12, 14)):
            self.assertEqual(self.route('Dán sheet kho L hôm nay')['code'], 'ai_review')
