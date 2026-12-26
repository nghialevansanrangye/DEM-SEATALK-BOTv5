import unittest
import tempfile
import json
from pathlib import Path
from unittest.mock import patch

from dem_bot import handover_draft as draft
from dem_bot.mail_report import MailReportError


class DraftTests(unittest.TestCase):
    def base(self):
        return dict(sent_codes=['SPXVN1'], received_codes=['SPXVN1', 'SPXVN2', 'SPXVN3'],
                    spx_statuses={'SPXVN2': 'returned', 'SPXVN3': 'other'}, unknown=[])

    def test_returned_removed_from_mail_stays_in_file(self):
        result = draft.project(self.base(), ['SPXVN3'])
        self.assertEqual(result['received_codes'], ['SPXVN1', 'SPXVN2', 'SPXVN3'])
        self.assertEqual(result['extra'], ['SPXVN3'])

    def test_other_removed_from_file(self):
        result = draft.project(self.base(), [])
        self.assertEqual(result['received_codes'], ['SPXVN1', 'SPXVN2'])
        self.assertEqual(result['extra'], [])

    def test_add_other_and_deduplicate(self):
        base = self.base()
        base['spx_statuses']['SPXVN4'] = 'other'
        result = draft.project(base, ['spxvn4', 'SPXVN4'])
        self.assertEqual(result['received_codes'], ['SPXVN1', 'SPXVN2', 'SPXVN4'])
        self.assertEqual(result['extra'], ['SPXVN4'])

    def test_unknown_new_code_is_allowed(self):
        result = draft.project(self.base(), ['SPXVN4'])
        self.assertIn('SPXVN4', result['extra'])
        self.assertIn('SPXVN4', result['received_codes'])

    def test_unknown_removed_from_mail_stays_in_attachment(self):
        base = self.base()
        base['spx_statuses']['SPXVN3'] = 'unknown'
        result = draft.project(base, [])
        self.assertIn('SPXVN3', result['received_codes'])
        self.assertNotIn('SPXVN3', result['extra'])
        self.assertNotIn('SPXVN3', result['excluded_returned_extra'])

    def test_missing_edit_changes_received_without_changing_sent(self):
        base = self.base()
        result = draft.project(base, ['SPXVN3'], ['SPXVN1'])
        self.assertEqual(result['missing'], ['SPXVN1'])
        self.assertNotIn('SPXVN1', result['received_codes'])
        restored = draft.project(base, ['SPXVN3'], [])
        self.assertIn('SPXVN1', restored['received_codes'])
        self.assertEqual(base['sent_codes'], ['SPXVN1'])
        with self.assertRaises(MailReportError):
            draft.project(base, [], ['SPXVN999'])

    def test_sent_code_cannot_become_extra(self):
        with self.assertRaises(MailReportError):
            draft.project(self.base(), ['SPXVN1'])

    def test_update_persists_revision_and_rejects_old_confirmation(self):
        from dem_bot import handover, handover_mail
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            handover_mail.mail, '_configuration', return_value={'sender': 'test@example.com'}
        ), patch.object(handover_mail, 'confirm') as send:
            folder = Path(tmp) / 'handover'
            folder.mkdir()
            path = folder / 'old.xlsx'
            path.write_bytes(b'original')
            report = dict(date='2026-12-20', revision='original', draft_source=self.base(),
                          sent_count=1, received_count=3, extra=['SPXVN3'], missing=[],
                          unknown=[], email_ready=True, email_body='old', report_path=str(path), sources=[])
            handover_mail.prepare(tmp, 'owner', report)
            with patch.object(handover, 'fill_template', return_value=b'updated') as fill:
                result = draft.request(tmp, 'owner', 'update', {'revision': 'original', 'codes': []})
                self.assertEqual(fill.call_args.args[2], ['SPXVN1', 'SPXVN2'])
            saved = json.loads(handover_mail.pending_path(tmp, 'owner').read_text(encoding='utf-8'))
            self.assertEqual(Path(saved['report_path']).read_bytes(), b'updated')
            self.assertEqual(saved['extra'], [])
            self.assertNotEqual(saved['revision'], 'original')
            with self.assertRaises(MailReportError):
                draft.request(tmp, 'owner', 'confirm', {'revision': 'original'})
            send.assert_not_called()
            draft.request(tmp, 'owner', 'confirm', {'revision': result['data']['revision']})
            send.assert_called_once()

    def test_invalid_inputs(self):
        for codes in (None, ['<script>'], ['SPXVN1\nwrong']):
            with self.assertRaises(MailReportError):
                draft.normalize(codes)

    def test_refresh_preserves_edits_file_and_requires_update(self):
        from dem_bot import handover_mail, handover_spx
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            handover_mail.mail, '_configuration', return_value={'sender': 'test@example.com'}
        ), patch.object(handover_spx, 'query', return_value={'SPXVN3': 'other'}) as query:
            folder = Path(tmp) / 'handover'
            folder.mkdir()
            path = folder / 'original.xlsx'
            path.write_bytes(b'original')
            base = self.base()
            base['spx_statuses']['SPXVN3'] = 'unknown'
            report = dict(date='2026-12-20', revision='old', draft_source=base,
                          draft_codes=['SPXVN2', 'SPXVN3'], sent_count=1, received_count=3,
                          extra=['SPXVN3'], email_body='old mail', report_path=str(path),
                          unknown=[], email_ready=False, sources=[])
            handover_mail.prepare(tmp, 'owner', report)
            result = draft.request(tmp, 'owner', 'refresh', {'revision': 'old', 'codes': ['SPXVN2']})
            query.assert_called_once_with(Path(tmp).parent, ['SPXVN3'])
            saved = json.loads(handover_mail.pending_path(tmp, 'owner').read_text(encoding='utf-8'))
            self.assertEqual(saved['draft_codes'], ['SPXVN2', 'SPXVN3'])
            self.assertEqual(path.read_bytes(), b'original')
            self.assertEqual(saved['email_body'], 'old mail')
            self.assertFalse(saved['email_ready'])
            self.assertTrue(result['data']['requires_update'])
