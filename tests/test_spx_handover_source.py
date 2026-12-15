"""SPX source discovery, independent of WMS, Sheets and sending mail."""

import base64
from contextlib import ExitStack, closing
from copy import deepcopy
from datetime import date
import io
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from dem_bot import handover
from dem_bot import handover_mail
from dem_bot import spx_handover_source as source
from dem_bot.spx_handover_store import SourceCatalog
from dem_bot.mail_report import MailReportError

DAY = date(2026, 12, 6)
TITLE = "Hàng WH - Đơn hàng trả Shopee kho Đà Nẵng_SPX Express "
ACCOUNT = "test@example.com"


def workbook(codes):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"/></Relationships>',
        )
        rows = "".join(
            f'<row r="{i}"><c r="C{i}" t="inlineStr"><is><t>{code}</t></is></c></row>'
            for i, code in enumerate(codes, 1)
        )
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            + rows
            + "</sheetData></worksheet>",
        )
    return output.getvalue()


def message(title="07/12/2026", filename="WH ngày 06.12.xlsx", thread="thread1"):
    return {
        "threadId": thread,
        "labelIds": ["INBOX"],
        "payload": {
            "headers": [
                {"name": k, "value": v}
                for k, v in {
                    "Subject": TITLE + title,
                    "Date": "Sun, 6 Dec 2026 15:29:18 +0700",
                    "From": "SPX <carrier@example.com>",
                    "To": ACCOUNT,
                    "Cc": "warehouse@example.com",
                    "Message-ID": "<original@example.com>",
                }.items()
            ],
            "parts": [{"filename": filename, "body": {"attachmentId": "attachment1", "size": 200}}],
        },
    }


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(
            patch.object(source.mail, "_configuration", return_value={"sender": ACCOUNT})
        )
        self.stack.enter_context(
            patch.object(source.mail, "gmail_token_path", return_value="unused")
        )
        self.stack.enter_context(
            patch.object(source.mail, "_authorized_session", return_value=MagicMock())
        )
        self.messages = {"mail1": message()}
        self.contents = {"mail1": workbook([f"SPXVN{i:06}B" for i in range(657)])}
        self.calls = []
        self.profile = ACCOUNT
        self.fail = False

    def get(self, session, endpoint, **params):
        self.calls.append((endpoint, params))
        if endpoint == "profile":
            return {"emailAddress": self.profile}
        if self.fail:
            raise ConnectionError("mock offline")
        if endpoint == "messages":
            return {"messages": [{"id": key} for key in self.messages]}
        components = endpoint.split("/")
        if len(components) == 4:
            return {"data": base64.urlsafe_b64encode(self.contents[components[1]]).decode()}
        return deepcopy(self.messages[components[1]])

    def read(self, day=DAY):
        return source.read_sources(
            self.root, day, gmail_get=self.get, extract_codes=handover.extract_codes
        )

    def downloads(self):
        return sum("/attachments/" in endpoint for endpoint, _ in self.calls)

    def test_real_shaped_subject_mismatch_accepts_657_codes_and_preserves_reply_headers(self):
        codes, sources = self.read()
        self.assertEqual(len(codes), 657)
        self.assertEqual(sources[0]["thread_id"], "thread1")
        self.assertEqual(sources[0]["headers"]["cc"], "warehouse@example.com")
        self.assertEqual(sources[0]["headers"]["message-id"], "<original@example.com>")
        self.assertIn("tiêu đề lệch", sources[0]["date_warning"])
        self.assertEqual(self.downloads(), 1)

    def test_subject_next_day_does_not_reuse_previous_day_file(self):
        with self.assertRaisesRegex(MailReportError, "chưa tìm thấy Excel"):
            self.read(date(2026, 12, 7))
        self.assertEqual(self.downloads(), 0)

    def test_legacy_undated_filename_uses_exact_subject(self):
        self.messages["mail1"] = message("06/12/2026", "WH 834.xlsx")
        _, sources = self.read()
        self.assertEqual(sources[0]["date_warning"], "")

    def test_cache_rechecks_gmail_but_does_not_download_same_file(self):
        first = self.read()
        self.calls.clear()
        self.assertEqual(self.read(), first)
        self.assertEqual(self.downloads(), 0)
        self.assertTrue(any(endpoint == "messages" for endpoint, _ in self.calls))
        with closing(sqlite3.connect(self.root / "handover/source-catalog.sqlite3")) as cx:
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM source_history").fetchone()[0], 1)
        self.assertFalse(list(self.root.rglob("*.xlsx")))

    def test_cache_never_masks_failed_sync(self):
        self.read()
        self.fail = True
        with self.assertRaisesRegex(MailReportError, "Không đồng bộ"):
            self.read()

    def test_deleted_mail_not_used_from_cache(self):
        self.read()
        self.messages.clear()
        with self.assertRaisesRegex(MailReportError, "Không tìm thấy thư"):
            self.read()

    def test_changed_attachment_invalidates_cache(self):
        self.read()
        self.messages["mail1"]["payload"]["parts"][0]["body"]["attachmentId"] = "changed"
        self.contents["mail1"] = workbook(["SPXVN999C"])
        self.assertEqual(self.read()[0], ["SPXVN999C"])
        self.assertEqual(self.downloads(), 2)

    def test_wrong_account_blocks_before_catalog_lookup(self):
        self.profile = "other@example.com"
        with self.assertRaisesRegex(MailReportError, "Tài khoản Gmail"):
            self.read()
        self.assertEqual([e for e, _ in self.calls], ["profile"])

    def test_reply_forward_sent_and_report_files_are_excluded(self):
        for prefix in ("Fwd: ", "FW: "):
            self.messages["mail1"] = message()
            self.messages["mail1"]["payload"]["headers"][0]["value"] = prefix + TITLE + "06/12/2026"
            with self.assertRaisesRegex(MailReportError, "Không tìm thấy thư"):
                self.read()
        for label in ("SENT", "DRAFT", "TRASH", "SPAM"):
            self.messages["mail1"] = message()
            self.messages["mail1"]["labelIds"] = [label]
            with self.assertRaisesRegex(MailReportError, "Không tìm thấy thư"):
                self.read()
        self.messages["mail1"] = message("06/12/2026", "DOI-SOAT-SPX-2026-12-06.xlsx")
        with self.assertRaisesRegex(MailReportError, "chưa tìm thấy Excel"):
            self.read()
        self.assertEqual(self.downloads(), 0)

    def test_same_file_in_different_threads_never_picks_arbitrary_reply_all(self):
        self.messages["mail2"] = message(thread="thread2")
        self.contents["mail2"] = self.contents["mail1"]
        codes, sources = self.read()
        self.assertEqual(len(codes), 657)
        with self.assertRaisesRegex(MailReportError, "nhiều luồng mail"):
            handover_mail.build_message({'sources': sources}, ACCOUNT, b'')

    def test_conflicting_files_fail_before_commit(self):
        self.messages["mail2"] = message(thread="thread2")
        self.contents["mail2"] = workbook(["SPXVN999C"])
        with self.assertRaisesRegex(MailReportError, "nhiều file bàn giao"):
            self.read()
        with closing(sqlite3.connect(self.root / "handover/source-catalog.sqlite3")) as cx:
            self.assertEqual(cx.execute("SELECT COUNT(*) FROM source_syncs").fetchone()[0], 0)

    def test_duplicate_originals_in_same_thread_are_ambiguous(self):
        self.messages["mail2"] = message()
        self.contents["mail2"] = self.contents["mail1"]
        codes, sources = self.read()
        self.assertEqual(len(codes), 657)
        self.assertEqual(len(sources), 2)

    def test_distinct_lh_in_reply_or_other_thread_are_merged_once(self):
        self.messages['mail2'] = message(thread='thread2')
        self.contents['mail1'] = workbook(['SPXVN1B', 'SPXVN2B'])
        self.contents['mail2'] = workbook(['SPXVN2B', 'SPXVN3B'])
        for ident, lh in [('mail1','LT111'),('mail2','LT222')]:
            self.messages[ident]['payload']['parts'].append({
                'mimeType':'text/plain', 'body':{'data':base64.urlsafe_b64encode(f'Mã LH : {lh}'.encode()).decode()}})
        self.messages['mail2']['payload']['headers'][0]['value'] = 'Re: ' + TITLE + '06/12/2026'
        codes, sources = self.read()
        self.assertEqual(codes, ['SPXVN1B','SPXVN2B','SPXVN3B'])
        self.assertEqual({s['trip_id'] for s in sources}, {'LT111','LT222'})
        self.assertEqual(sources[0]['duplicate_trip_codes'], ['SPXVN2B'])

    def test_same_lh_changed_file_blocks_result(self):
        self.messages['mail2'] = message()
        self.contents['mail2'] = workbook(['SPXVN99B'])
        for value in self.messages.values():
            value['payload']['parts'].append({'mimeType':'text/plain','body':{
                'data':base64.urlsafe_b64encode(b'LH: LT111').decode()}})
        with self.assertRaisesRegex(MailReportError, 'LT111'):
            self.read()

    def test_empty_excel_has_specific_error(self):
        self.contents["mail1"] = workbook(["unrelated"])
        with self.assertRaisesRegex(MailReportError, "không có mã SPXVN"):
            self.read()

    def test_bad_workbook_has_specific_error(self):
        self.contents["mail1"] = b"not an excel file"
        with self.assertRaisesRegex(MailReportError, "Không đọc được Excel"):
            self.read()

    def test_unsupported_attachment_does_not_silently_ignore(self):
        self.messages["mail1"] = message(filename="WH 06.12.xls")
        with self.assertRaisesRegex(MailReportError, "chưa hỗ trợ"):
            self.read()

    def test_date_evidence_conflict_not_silently_resolved(self):
        self.messages["mail1"] = message("06/12/2026", "WH 05.12.xlsx")
        with self.assertRaisesRegex(MailReportError, "Ngày tên file"):
            self.read()

    def test_missing_thread_cannot_create_sendable_result(self):
        self.messages["mail1"]["threadId"] = ""
        with self.assertRaisesRegex(MailReportError, "thiếu luồng"):
            self.read()

    def test_cache_is_account_scoped(self):
        self.read()
        catalog = SourceCatalog(self.root, "someone@example.com")
        with closing(sqlite3.connect(catalog.path)) as cx:
            row = cx.execute("SELECT message_id,part_key,revision FROM source_files").fetchone()
        self.assertIsNone(catalog.cached(*row))

    def test_missing_fields_in_gmail_list_fail_clearly(self):
        for payload in ({"messages": None}, {"messages": [None]}, {"messages": [{}]}):
            with self.subTest(payload=payload), self.assertRaises(MailReportError):
                source._message_ids(lambda *a, **k: payload, None, DAY)

    def test_repeated_pagination_fails_instead_of_partial_result(self):
        with self.assertRaisesRegex(MailReportError, "Phân trang"):
            source._message_ids(lambda *a, **k: {"nextPageToken": "same"}, None, DAY)

    def test_page_limit_fails_instead_of_partial_result(self):
        counter = iter(range(100))
        with (
            patch.object(source, "MAX_PAGES", 2),
            self.assertRaisesRegex(MailReportError, "chưa đọc hết"),
        ):
            source._message_ids(lambda *a, **k: {"nextPageToken": str(next(counter))}, None, DAY)

    def test_public_read_mail_delegates_without_changing_contract(self):
        expected = (["SPXVN1B"], [{"thread_id": "t"}])
        with patch.object(source, "read_sources", return_value=expected) as read:
            self.assertEqual(handover.read_mail(self.root, DAY), expected)
        read.assert_called_once_with(
            self.root, DAY, gmail_get=handover.gmail_get, extract_codes=handover.extract_codes
        )

    def test_source_can_build_existing_reply_all_without_sending(self):
        _, sources = self.read()
        report = {"sources": sources, "email_body": "review", "report_path": "result.xlsx"}
        result, thread = handover_mail.build_message(report, ACCOUNT, b"report")
        self.assertEqual(thread, "thread1")
        self.assertEqual(str(result["To"]), "carrier@example.com")
        self.assertEqual(str(result["Cc"]), "warehouse@example.com")
        self.assertEqual(str(result["In-Reply-To"]), "<original@example.com>")
        self.assertIn("07/12/2026", str(result["Subject"]))

    def test_inline_attachment_uses_same_validation(self):
        self.messages["mail1"]["payload"]["parts"][0]["body"] = {
            "data": base64.urlsafe_b64encode(self.contents["mail1"]).decode()
        }
        self.assertEqual(len(self.read()[0]), 657)
        self.assertEqual(self.downloads(), 0)

    def test_corrupt_cache_is_redownloaded(self):
        self.read()
        with closing(sqlite3.connect(self.root / "handover/source-catalog.sqlite3")) as cx, cx:
            cx.execute("UPDATE source_files SET payload='broken json'")
        self.assertEqual(len(self.read()[0]), 657)
        self.assertEqual(self.downloads(), 2)

    def test_catalog_failure_does_not_return_success(self):
        with (
            patch.object(SourceCatalog, "commit_sync", side_effect=sqlite3.OperationalError()),
            self.assertRaisesRegex(MailReportError, "danh mục mail"),
        ):
            self.read()

    def test_attachment_limits_fail_before_download(self):
        bodies = [
            None,
            {"size": "bad"},
            {"size": -1},
            {"size": source.mail.MAX_WORKBOOK_BYTES + 1},
            {"attachmentId": "../../other"},
            {"data": None},
        ]
        for body in bodies:
            with self.subTest(body=body):
                self.messages["mail1"]["payload"]["parts"][0]["body"] = body
                with self.assertRaises(MailReportError):
                    self.read()
        self.assertEqual(self.downloads(), 0)

    def test_bad_inline_base64_and_xml_are_reported(self):
        part = self.messages["mail1"]["payload"]["parts"][0]
        for data in ("", "%%notbase64"):
            part["body"] = {"data": data}
            with self.assertRaisesRegex(MailReportError, "Không đọc được Excel"):
                self.read()
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("xl/workbook.xml", "<bad")
        part["body"] = {"data": base64.urlsafe_b64encode(output.getvalue()).decode()}
        with self.assertRaisesRegex(MailReportError, "Không đọc được Excel"):
            self.read()

    def test_attachment_failure_preserves_previous_complete_snapshot(self):
        self.read()
        with closing(sqlite3.connect(self.root / "handover/source-catalog.sqlite3")) as cx:
            before = cx.execute("SELECT evidence,synced_at FROM source_syncs").fetchone()
        self.messages["mail2"] = message(thread="thread2")
        self.contents["mail2"] = b"bad"
        with self.assertRaises(MailReportError):
            self.read()
        with closing(sqlite3.connect(self.root / "handover/source-catalog.sqlite3")) as cx:
            self.assertEqual(
                cx.execute("SELECT evidence,synced_at FROM source_syncs").fetchone(), before
            )

    def test_search_bounds_include_local_day_and_old_subject_query(self):
        self.read()
        queries = [params["q"] for endpoint, params in self.calls if endpoint == "messages"]
        self.assertEqual(len(queries), 2)
        self.assertIn("subject:06/12/2026", queries[1])
        self.assertNotIn("SPX", queries[0])

    def test_distinct_message_limit_is_not_silently_truncated(self):
        with (
            patch.object(source, "MAX_MESSAGES", 1),
            self.assertRaisesRegex(MailReportError, "chưa đọc đủ"),
        ):
            source._message_ids(
                lambda *a, **k: {"messages": [{"id": "one"}, {"id": "two"}]}, None, DAY
            )


class DateEvidenceTests(unittest.TestCase):
    def test_yearless_filename_can_use_unambiguous_subject_year(self):
        self.assertEqual(source._selection(DAY, TITLE + "06/12/2026", "WH 06.12.xlsx", None), "")
        self.assertIsNone(source._selection(DAY, TITLE + "06/12/2026", "WH 05.12.xlsx", None))

    def test_supported_date_formats(self):
        for text in ("06/12/2026", "06.12.2026", "06-12-2026", "2026-12-06", "WH 06.12.xlsx"):
            with self.subTest(text=text):
                self.assertEqual(source._dates(text, reference=DAY), {DAY})

    def test_year_boundary_uses_nearest_year(self):
        self.assertEqual(
            source._dates("WH 31.12.xlsx", reference=date(2027, 1, 1)), {date(2026, 12, 31)}
        )

    def test_invalid_date_fails(self):
        with self.assertRaises(MailReportError):
            source._dates("WH 31.02.2026.xlsx", reference=DAY)

    def test_multiple_filename_dates_are_ambiguous(self):
        with self.assertRaisesRegex(MailReportError, "nhiều ngày"):
            source._selection(DAY, TITLE + "06/12/2026", "WH 05.12 - 06.12.xlsx", DAY)

    def test_date_without_corroboration_is_not_accepted(self):
        with self.assertRaisesRegex(MailReportError, "chưa xác nhận"):
            source._selection(DAY, TITLE + "07/12/2026", "WH 06.12.2026.xlsx", date(2026, 12, 8))

    def test_timezone_conversion_uses_vietnam_day(self):
        self.assertEqual(source._sent_day({}, {"date": "Sat, 5 Dec 2026 19:00:00 +0000"}), DAY)
        self.assertIsNone(source._sent_day({}, {"date": "bad date"}))


if __name__ == "__main__":
    unittest.main()
