import base64
import unittest
from dem_bot.spx_handover_trips import aggregate, trip_id
from dem_bot.mail_report import MailReportError


class TripTests(unittest.TestCase):
    def test_html_extracts_current_lh_and_ignores_quoted_trip(self):
        html='<div>Mã LH : LTNEW1</div><div class="gmail_quote">Mã LH : LTOLD2</div>'
        payload={'mimeType':'text/html','body':{'data':base64.urlsafe_b64encode(html.encode()).decode()}}
        self.assertEqual(trip_id(payload), 'LTNEW1')

    def test_resaved_identical_code_list_does_not_duplicate(self):
        sources=[{'thread_id':'t','trip_id':'LH1','codes':['SPXVN1B'],'sha256':digest}
                 for digest in ('old','new')]
        self.assertEqual(aggregate(sources), ['SPXVN1B'])

    def test_unknown_trip_in_multi_trip_day_requires_clarification(self):
        sources=[{'thread_id':'t','trip_id':lh,'codes':['SPXVN1B']} for lh in ('LH1','')]
        with self.assertRaises(MailReportError):
            aggregate(sources)
