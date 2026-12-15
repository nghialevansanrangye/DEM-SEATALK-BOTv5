import unittest
from dem_bot.ri_sheet_sync import plan_sync, note_request
from dem_bot.ri_sheet_records import source_key, fingerprint
from dem_bot.commands import default_registry, CommandError

H = ['LM Tracking Number', 'Sku', 'WMS Qty', 'Issue']
S = ['Return ASN', 'SKU', 'Sku Quality', 'Box ID']
SOURCE = ['ASN1', '123', 'Damage', 'RIB1']
TARGET = ['SPX1', '123', '1', 'broken']
KEY = source_key(S, SOURCE, 'VNDL')
SIG = fingerprint(H, TARGET)
REC = dict(source_key=KEY, fingerprint=SIG, title='Damage', row=2)


class SyncTests(unittest.TestCase):
    def plan(self, rows, known=None, notes=None, restore=False):
        return plan_sync(S, [SOURCE], H, [TARGET], 'VNDL', 'Damage',
                         [H, *rows], len(rows)+1, known or {}, notes or {}, restore)

    def test_deleted_requires_explicit_restore(self):
        planned, issues = self.plan([], {KEY: REC})
        self.assertFalse(planned)
        self.assertEqual(len(issues), 1)
        planned, issues = self.plan([], {KEY: REC}, restore=True)
        self.assertTrue(planned[0][3])
        self.assertTrue(planned[0][2]['restored'])
        self.assertFalse(issues)

    def test_marked_edit_is_preserved_after_move(self):
        edited = ['SPX1', '123', '9', 'manual']
        planned, issues = self.plan([[], edited], {KEY: REC}, {3:f'DEM_RI_V1:{KEY}:{SIG}'})
        self.assertFalse(issues)
        self.assertEqual(planned[0][1], edited)
        self.assertTrue(planned[0][2]['preserve_edits'])
        self.assertEqual(planned[0][2]['row'], 3)
        self.assertFalse(planned[0][3])

    def test_legacy_edit_never_appends_even_in_restore(self):
        planned, issues = self.plan([['SPX1','123','9','manual']], {KEY:REC}, restore=True)
        self.assertFalse(planned)
        self.assertEqual(len(issues),1)

    def test_copied_marker_is_conflict(self):
        marker=f'DEM_RI_V1:{KEY}:{SIG}'
        planned, issues=self.plan([TARGET,TARGET], notes={2:marker,3:marker})
        self.assertFalse(planned)
        self.assertEqual(len(issues),1)

    def test_note_preserves_user_text(self):
        request=note_request(1,0,REC,'manual note')
        self.assertTrue(request['updateCells']['rows'][0]['values'][0]['note'].startswith('manual note\n'))

    def test_conflict_does_not_block_unrelated_new_record(self):
        other_source = ['ASN2','456','Damage','RIB1']
        other_target = ['SPX2','456','2','broken']
        planned, issues = plan_sync(S, [SOURCE, other_source], H, [TARGET, other_target],
                                    'VNDL', 'Damage', [H], 1, {KEY: REC}, {})
        self.assertEqual(len(issues), 1)
        self.assertEqual(len(planned), 1)
        self.assertEqual(planned[0][2]['row'], 2)
        self.assertEqual(planned[0][1], other_target)

    def test_changed_source_never_overwrites_marked_sheet(self):
        changed = list(TARGET)
        changed[2] = '4'
        planned, issues = plan_sync(S,[SOURCE],H,[changed],'VNDL','Damage',
                                    [H,TARGET],2,{KEY:REC},{2:f'DEM_RI_V1:{KEY}:{SIG}'},True)
        self.assertFalse(planned)
        self.assertEqual(len(issues),1)

    def test_restore_requires_explicit_site_and_done(self):
        registry=default_registry()
        parsed=registry.parse('nhập lại sheet VNDL 7 day Done=11/12/2026')
        self.assertTrue(parsed.args['restore'])
        preview=registry.parse('xem nhập lại sheet VNDL 7 day Done=11/12/2026')
        self.assertTrue(preview.args['preview'])
        for text in ('nhập lại sheet ALL 7 day Done=11/12/2026','nhập lại sheet VNDL 7 day'):
            with self.assertRaises(CommandError):
                registry.parse(text)
