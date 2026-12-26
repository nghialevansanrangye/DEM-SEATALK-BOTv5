import unittest
from contextlib import nullcontext
from unittest.mock import patch
from dem_bot import ri_putaway as rack
from dem_bot.ri_sheet_records import fingerprint


class EditedSheetTests(unittest.TestCase):
    def plan(self, qty=2, sku="123_456", duplicate=False):
        headers = ["LM Tracking Number", "Sku", "WMS Qty", "Location_id", "Remark"]
        original = ["SPX1", "123_456", 2, "", "old"]
        record = dict(source_key="a"*64, fingerprint=fingerprint(headers, original),
                      workbook_id=rack.ri_sheet.configured_sheet_id('.'),
                      title="Damage", row=2, sku="123_456", qty=2)
        note = 'DEM_RI_V1:'+record['source_key']+':'+record['fingerprint']
        notes = {3: note}
        if duplicate:
            notes[2] = note
        grid = [headers, ["OTHER", "999_999", 1, "", ""],
                ["SPX1", sku, qty, "VNDB-DBC-01-02-11-01", "edited"]]
        with patch.object(rack.ri_sheet, 'open_session', return_value=nullcontext(object())), \
             patch.object(rack.ri_sheet, '_get', return_value={'values':grid}), \
             patch.object(rack, 'read_notes', return_value=notes):
            return rack.sheet_plan('.', 'VNDB', [record])

    def test_edited_remark_and_sorted_row_use_live_location(self):
        self.assertEqual(self.plan(), {'123_456': {'qty':2, 'location':'VNDB-DBC-01-02-11-01'}})

    def test_material_changes_and_duplicate_identity_are_blocked(self):
        for options in ({'qty':3}, {'sku':'555_666'}, {'duplicate':True}):
            with self.subTest(options=options), self.assertRaises(rack.PutawayError):
                self.plan(**options)
