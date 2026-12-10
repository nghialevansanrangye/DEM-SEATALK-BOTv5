import base64
from email.header import decode_header, make_header
from email import message_from_bytes
from datetime import date
import io
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from dem_bot import mail_report
from scripts import setup_mail_report


def workbook_fixture():
    workbook = b"""<?xml version="1.0" encoding="UTF-8"?>
    <workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
      xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
      <sheets><sheet name="PGNH_SPX" sheetId="1" r:id="rId1"/></sheets>
      <calcPr calcMode="manual"/></workbook>"""
    relationships = b"""<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
      <Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/></Relationships>"""
    sheet = """<?xml version="1.0" encoding="UTF-8"?>
    <worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
    <sheetData>
      <row r="3">
        <c r="A3" t="inlineStr"><is><t>Ngày (Date)</t></is></c>
        <c r="D3" s="47"><f>TODAY()</f><v>46000</v></c>
      </row>
      <row r="15">
        <c r="A15" t="inlineStr"><is><t>STT (No)</t></is></c>
        <c r="C15" t="inlineStr"><is><t>LM Tracking VNDB</t></is></c>
        <c r="D15" t="inlineStr"><is><t>LM Tracking VNDL</t></is></c>
      </row>
      <row r="16">
        <c r="A16" t="inlineStr"><is><t>Tổng cộng:</t></is></c>
        <c r="C16"><f>COUNTA(C17:C1048576)</f><v>9</v></c>
        <c r="D16"><f>COUNTA(D17:D670)</f><v>8</v></c>
        <c r="F16"><f>C16+D16</f><v>17</v></c>
      </row>
      <row r="17"><c r="A17"><v>1</v></c><c r="C17" t="inlineStr"><is><t>old1</t></is></c><c r="D17" t="inlineStr"><is><t>old2</t></is></c></row>
      <row r="18"><c r="A18"><v>2</v></c><c r="C18" t="inlineStr"><is><t>old3</t></is></c><c r="D18" t="inlineStr"><is><t>old4</t></is></c></row>
      <row r="19"><c r="A19"><v>3</v></c><c r="C19" t="inlineStr"><is><t>old5</t></is></c><c r="D19" t="inlineStr"><is><t>old6</t></is></c></row>
      <row r="20"><c r="A20"><v>4</v></c><c r="C20" t="inlineStr"><is><t>stale</t></is></c><c r="D20" t="inlineStr"><is><t>stale</t></is></c></row>
    </sheetData></worksheet>""".encode("utf-8")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("xl/workbook.xml", workbook)
        archive.writestr("xl/_rels/workbook.xml.rels", relationships)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)
    return output.getvalue()


def cell_value(cell):
    if cell is None:
        return ""
    if cell.attrib.get("t") == "inlineStr":
        return "".join(node.text or "" for node in cell.iter(mail_report.M + "t"))
    value = cell.find(mail_report.M + "v")
    return value.text if value is not None else ""


class MailReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data = self.root / "data"
        self.data.mkdir()
        self.template = self.root / "template.xlsx"
        self.template.write_bytes(workbook_fixture())
        self.db = self.data / "bot.sqlite3"
        self.config = {
            "spreadsheet_id": "17mGAO7SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss",
            "sheet_gid": "1404098047",
            "vndb_column": "F",
            "vndl_column": "J",
            "template_path": str(self.template),
            "sender": "owner@example.com",
            "recipients": ["owner@example.com"],
            "gmail_label": "WH",
            "subject": "Phiếu giao nhận hàng WH - {date}",
        }
        (self.data / "email-report.json").write_text(json.dumps(self.config), encoding="utf-8")
        (self.data / "gmail-token.json").write_text("{}", encoding="utf-8")

    def test_recipient_settings_load_save_and_allow_empty_list(self):
        self.assertEqual(
            mail_report.get_recipients(self.data)["data"],
            {
                "sender": "owner@example.com",
                "senders": ["owner@example.com"],
                "recipients": ["owner@example.com"],
            },
        )
        result = mail_report.save_recipients(
            self.data, [" team@example.com ", "warehouse@example.com"]
        )
        self.assertEqual(
            result["data"]["recipients"],
            ["team@example.com", "warehouse@example.com"],
        )
        self.assertEqual(
            mail_report.get_recipients(self.data)["data"]["recipients"],
            ["team@example.com", "warehouse@example.com"],
        )
        mail_report.save_recipients(self.data, [])
        self.assertEqual(mail_report.get_recipients(self.data)["data"]["recipients"], [])

    def test_recipient_settings_accept_more_than_twenty_addresses(self):
        recipients = [f"person{index}@example.com" for index in range(25)]
        result = mail_report.save_recipients(self.data, recipients)
        self.assertEqual(result["data"]["recipients"], recipients)
        self.assertEqual(mail_report.get_recipients(self.data)["data"]["recipients"], recipients)

    def test_legacy_uncertain_month_thread_is_migrated_and_stays_blocked(self):
        month = date.today().strftime("%Y-%m")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("""CREATE TABLE email_month_threads (
                       month TEXT PRIMARY KEY, thread_id TEXT NOT NULL,
                       message_id TEXT NOT NULL, references_header TEXT NOT NULL DEFAULT '',
                       state TEXT NOT NULL DEFAULT 'ready', updated_at REAL NOT NULL)""")
            cx.execute(
                """INSERT INTO email_month_threads
                   (month,thread_id,message_id,state,updated_at)
                   VALUES(?,?,?,?,?)""",
                (month, "", "", "uncertain", 1),
            )
            mail_report._initialize(cx)
            row = cx.execute("SELECT sender,month,state FROM email_month_threads").fetchone()
        self.assertEqual(row, ("", month, "uncertain"))
        with closing(sqlite3.connect(self.db)) as cx, cx:
            with self.assertRaisesRegex(mail_report.MailReportError, "Kiểm tra Gmail"):
                mail_report._reserve_month_thread(cx, "owner@example.com", month)

    def test_removed_recipient_is_excluded_until_explicitly_added_again(self):
        mail_report.save_recipients(self.data, ["owner@example.com", "bad@example.com"])
        mail_report.save_recipients(self.data, ["owner@example.com"])
        self.assertIn(
            "bad@example.com", mail_report._configuration(self.data)["excluded_recipients"]
        )
        mail_report.save_recipients(self.data, ["owner@example.com", "bad@example.com"])
        self.assertNotIn(
            "bad@example.com", mail_report._configuration(self.data)["excluded_recipients"]
        )

    def test_recipient_settings_reject_invalid_and_duplicate_addresses(self):
        for recipients in (["not-an-email"], ["Team@example.com", "team@example.com"]):
            with self.subTest(recipients=recipients):
                with self.assertRaises(mail_report.MailReportError):
                    mail_report.save_recipients(self.data, recipients)

    def test_prepare_allows_empty_recipient_list_for_thread_recipients(self):
        mail_report.save_recipients(self.data, ["team@example.com"])
        with patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "")], 17)):
            result = mail_report.prepare(self.db, self.data, "local-bot")
        self.assertIn("To/CC", result["message"])
        with closing(sqlite3.connect(self.db)) as cx, cx:
            row = cx.execute(
                "SELECT recipients FROM pending_email_reports WHERE owner='local-bot'"
            ).fetchone()
        self.assertEqual(json.loads(row[0]), ["team@example.com"])

        mail_report.save_recipients(self.data, [])
        with patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "")], 17)):
            result = mail_report.prepare(self.db, self.data, "local-bot")
        self.assertTrue(result["ok"])

    def test_compact_entries_deduplicates_across_warehouses_and_removes_gaps(self):
        self.assertEqual(
            mail_report._compact_entries(
                [
                    ("", ""),
                    (" A ", "B"),
                    ("A", ""),
                    ("", " C "),
                    ("B", "D"),
                    ("E", "C"),
                ]
            ),
            [("A", "B"), ("E", "C"), ("", "D")],
        )
        self.assertEqual(mail_report._compact_entries([(" ", "")]), [])

    def test_fill_workbook_maps_both_warehouses_and_clears_stale_rows(self):
        content, total, vndb_count, vndl_count = mail_report._fill_workbook(
            workbook_fixture(),
            [
                ("VNDB-1", "VNDL-1"),
                ("", "VNDL-2"),
                ("VNDB-3", ""),
                ("VNDB-1", "VNDL-2"),
                ("", ""),
                ("VNDL-1", ""),
            ],
            date(2026, 11, 10),
        )
        self.assertEqual((total, vndb_count, vndl_count), (2, 2, 2))
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            root = mail_report.ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            workbook_xml = archive.read("xl/workbook.xml")
        rows = {
            int(row.attrib["r"]): {
                mail_report._column_index(cell.attrib["r"]): cell
                for cell in row.findall(mail_report.M + "c")
            }
            for row in root.findall(".//" + mail_report.M + "row")
        }
        self.assertEqual(cell_value(rows[17][2]), "VNDB-1")
        self.assertEqual(cell_value(rows[17][3]), "VNDL-1")
        self.assertEqual(cell_value(rows[18][2]), "VNDB-3")
        self.assertEqual(cell_value(rows[18][3]), "VNDL-2")
        self.assertEqual(cell_value(rows[19][2]), "")
        self.assertEqual(cell_value(rows[20][2]), "")
        self.assertEqual(cell_value(rows[20][3]), "")
        self.assertEqual(cell_value(rows[16][2]), "2")
        self.assertEqual(cell_value(rows[16][3]), "2")
        self.assertEqual(cell_value(rows[16][5]), "4")
        date_cell = rows[3][3]
        self.assertEqual(date_cell.find(mail_report.M + "f").text, "TODAY()")
        self.assertEqual(
            cell_value(date_cell),
            str((date(2026, 11, 10) - date(1899, 12, 30)).days),
        )
        self.assertEqual(date_cell.attrib["s"], "47")
        formula = rows[16][3].find(mail_report.M + "f")
        self.assertEqual(formula.text, "COUNTA(D17:D1048576)")
        workbook = mail_report.ET.fromstring(workbook_xml)
        calc = workbook.find(mail_report.M + "calcPr")
        self.assertEqual(calc.get("fullCalcOnLoad"), "1")

    def test_prepare_creates_separate_copy_and_stages_confirmation(self):
        original = self.template.read_bytes()
        with patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "VNDL-1")], 17)):
            result = mail_report.prepare(self.db, self.data, "local-bot")
        self.assertTrue(result["ok"])
        self.assertIn("owner@example.com", result["message"])
        self.assertRegex(
            result["data"]["filename"],
            r"^BBBG -WH ngày \d{2}-\d{2}-\d{4}(?: \(\d+\))?\.xlsx$",
        )
        self.assertTrue((self.data / "email-reports" / result["data"]["filename"]).is_file())
        self.assertEqual(self.template.read_bytes(), original)
        with closing(sqlite3.connect(self.db)) as cx, cx:
            row = cx.execute(
                "SELECT state,sender,recipients,subject,total_orders,report_date "
                "FROM pending_email_reports"
            ).fetchone()
        self.assertEqual(row[0], "pending")
        self.assertEqual(row[1], "owner@example.com")
        self.assertEqual(json.loads(row[2]), ["owner@example.com"])
        self.assertRegex(
            row[3],
            r"^Team FD gửi xác nhận danh sách đơn hàng Cancel after checking từ OB tháng \d{2}\.\d{4}$",
        )
        self.assertEqual(row[4], 2)
        self.assertRegex(row[5], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(result["data"]["total_orders"], 2)
        self.assertIn("Tổng số đơn: 2", result["message"])

    def test_prepare_uses_numbered_filename_when_same_day_report_exists(self):
        with patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "")], 17)):
            first = mail_report.prepare(self.db, self.data, "local-bot")
            with closing(sqlite3.connect(self.db)) as cx, cx:
                cx.execute("UPDATE pending_email_reports SET state='error' WHERE owner='local-bot'")
            second = mail_report.prepare(self.db, self.data, "local-bot")
        self.assertNotEqual(first["data"]["filename"], second["data"]["filename"])
        self.assertTrue(second["data"]["filename"].endswith(" (2).xlsx"))

    def test_confirm_sends_once_and_will_not_repeat(self):
        with patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "VNDL-1")], 17)):
            mail_report.prepare(self.db, self.data, "local-bot")
        month = date.today().strftime("%Y-%m")
        sent = {
            "month": month,
            "sender": "owner@example.com",
            "thread_id": "thread-1",
            "message_id": "<message-1@example.com>",
            "references_header": "<message-1@example.com>",
        }
        with patch.object(mail_report, "_send_gmail", return_value=sent) as send:
            result = mail_report.confirm(self.db, self.data, "local-bot")
            self.assertTrue(result["ok"])
            with self.assertRaises(mail_report.MailReportError):
                mail_report.confirm(self.db, self.data, "local-bot")
        send.assert_called_once()
        self.assertEqual(send.call_args.args[5], 2)
        with closing(sqlite3.connect(self.db)) as cx, cx:
            state = cx.execute(
                "SELECT state FROM pending_email_reports WHERE owner='local-bot'"
            ).fetchone()[0]
        self.assertEqual(state, "sent")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            thread = cx.execute(
                "SELECT thread_id,message_id,state FROM email_month_threads "
                "WHERE sender=? AND month=?",
                ("owner@example.com", month),
            ).fetchone()
        self.assertEqual(thread, ("thread-1", "<message-1@example.com>", "ready"))

    def test_confirm_uses_one_sender_for_each_month_and_rotates_next_month(self):
        senders = ["owner@example.com", "warehouse@example.com"]
        self.config["senders"] = senders
        (self.data / "email-report.json").write_text(json.dumps(self.config), encoding="utf-8")
        token = mail_report.gmail_token_path(self.data, senders[1])
        token.write_text("{}", encoding="utf-8")
        sent_by = []

        def send(_data_dir, config, _report_path, _subject, report_date, _total, thread):
            sender = config["sender"]
            sent_by.append((sender, thread))
            count = sum(previous == sender for previous, _ in sent_by)
            return {
                "month": report_date.strftime("%Y-%m"),
                "sender": sender,
                "thread_id": sender.split("@")[0] + "-thread",
                "message_id": f"<{sender.split('@')[0]}-{count}@example.com>",
                "references_header": (
                    thread["references_header"] + " " if thread is not None else ""
                )
                + f"<{sender.split('@')[0]}-{count}@example.com>",
            }

        with (
            patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "")], 17)),
            patch.object(mail_report, "_send_gmail", side_effect=send),
            patch.object(
                mail_report,
                "_today",
                side_effect=[
                    date(2026, 11, 10),
                    date(2026, 11, 11),
                    date(2026, 12, 1),
                    date(2026, 12, 2),
                ],
            ),
        ):
            for _ in range(4):
                mail_report.prepare(self.db, self.data, "local-bot")
                result = mail_report.confirm(self.db, self.data, "local-bot")
                self.assertIn(result["data"]["sender"], senders)

        self.assertEqual(
            [sender for sender, _ in sent_by],
            [
                "owner@example.com",
                "owner@example.com",
                "warehouse@example.com",
                "warehouse@example.com",
            ],
        )
        self.assertIsNone(sent_by[0][1])
        self.assertEqual(sent_by[1][1]["thread_id"], "owner-thread")
        self.assertIsNone(sent_by[2][1])
        self.assertEqual(sent_by[3][1]["thread_id"], "warehouse-thread")

    def test_confirm_replies_to_the_same_month_thread_and_new_month_starts_another(self):
        first = {
            "month": "2026-11",
            "sender": "owner@example.com",
            "thread_id": "thread-nov",
            "message_id": "<nov-1@example.com>",
            "references_header": "<nov-1@example.com>",
        }
        second = {
            "month": "2026-11",
            "sender": "owner@example.com",
            "thread_id": "thread-nov",
            "message_id": "<nov-2@example.com>",
            "references_header": "<nov-1@example.com> <nov-2@example.com>",
        }
        third = {
            "month": "2026-12",
            "sender": "owner@example.com",
            "thread_id": "thread-dec",
            "message_id": "<dec-1@example.com>",
            "references_header": "<dec-1@example.com>",
        }
        with (
            patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "")], 17)),
            patch.object(mail_report, "_send_gmail", side_effect=[first, second, third]) as send,
            patch.object(
                mail_report,
                "_today",
                side_effect=[date(2026, 11, 10), date(2026, 11, 11), date(2026, 12, 1)],
            ),
        ):
            for _ in range(3):
                mail_report.prepare(self.db, self.data, "local-bot")
                mail_report.confirm(self.db, self.data, "local-bot")

        calls = send.call_args_list
        self.assertEqual(calls[0].args[3], calls[1].args[3])
        self.assertNotEqual(calls[1].args[3], calls[2].args[3])
        self.assertIsNone(calls[0].args[6])
        self.assertEqual(calls[1].args[6]["thread_id"], "thread-nov")
        self.assertEqual(calls[1].args[6]["message_id"], "<nov-1@example.com>")
        self.assertEqual(calls[2].args[6], None)
        with closing(sqlite3.connect(self.db)) as cx, cx:
            threads = cx.execute(
                "SELECT sender,month,thread_id,state FROM email_month_threads ORDER BY month"
            ).fetchall()
        self.assertEqual(
            threads,
            [
                ("owner@example.com", "2026-11", "thread-nov", "ready"),
                ("owner@example.com", "2026-12", "thread-dec", "ready"),
            ],
        )

    def test_uncertain_first_send_blocks_duplicate_month_thread_creation(self):
        with patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "")], 17)):
            mail_report.prepare(self.db, self.data, "local-bot")
        with patch.object(
            mail_report,
            "_send_gmail",
            side_effect=mail_report.MailDeliveryUncertain("Uncertain."),
        ):
            with self.assertRaises(mail_report.MailDeliveryUncertain):
                mail_report.confirm(self.db, self.data, "local-bot")

        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute("UPDATE pending_email_reports SET state='error' WHERE owner='local-bot'")
        with patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "")], 17)):
            mail_report.prepare(self.db, self.data, "local-bot")
        with patch.object(mail_report, "_send_gmail") as send:
            with self.assertRaisesRegex(mail_report.MailReportError, "Kiểm tra Gmail"):
                mail_report.confirm(self.db, self.data, "local-bot")
        send.assert_not_called()

    def test_confirmation_does_not_send_without_pending_report(self):
        with self.assertRaises(mail_report.MailReportError):
            mail_report.confirm(self.db, self.data, "local-bot")

    def test_expired_confirmation_is_persisted(self):
        with patch.object(mail_report, "_read_source", return_value=([("VNDB-1", "VNDL-1")], 17)):
            mail_report.prepare(self.db, self.data, "local-bot")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            cx.execute(
                "UPDATE pending_email_reports SET created_at=? WHERE owner='local-bot'",
                (mail_report.time.time() - 1801,),
            )
        with self.assertRaisesRegex(mail_report.MailReportError, "hết hạn"):
            mail_report.confirm(self.db, self.data, "local-bot")
        with closing(sqlite3.connect(self.db)) as cx, cx:
            state = cx.execute(
                "SELECT state FROM pending_email_reports WHERE owner='local-bot'"
            ).fetchone()[0]
        self.assertEqual(state, "expired")

    def test_sheet_reader_maps_f_and_j_by_tab_gid(self):
        class Response:
            def __init__(self, value):
                self.value = value

            def raise_for_status(self):
                return None

            def json(self):
                return self.value

        class Session:
            def __init__(self):
                self.responses = iter(
                    [
                        Response(
                            {
                                "sheets": [
                                    {"properties": {"sheetId": 123, "title": "wrong"}},
                                    {"properties": {"sheetId": 1404098047, "title": "Sheet 1"}},
                                ]
                            }
                        ),
                        Response(
                            {
                                "values": [
                                    ["", "", "", "", "", "", "", "", "", "", "", "17"],
                                    ["VNDB-1", "", "", "", "VNDL-1"],
                                    ["", "", "", "", "VNDL-2"],
                                    [],
                                    [" VNDB-1 ", "", "", "", "VNDL-2"],
                                    ["VNDL-1"],
                                ]
                            }
                        ),
                    ]
                )
                self.calls = []

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return next(self.responses)

        session = Session()
        with patch.object(mail_report, "_authorized_session", return_value=session):
            entries, total_orders = mail_report._read_source(self.data, self.config)
        self.assertEqual(entries, [("VNDB-1", "VNDL-1"), ("", "VNDL-2")])
        self.assertEqual(total_orders, 3)
        self.assertIn("Sheet%201", session.calls[1][0])
        self.assertIn("F15%3AQ", session.calls[1][0])

    def test_tracking_code_removes_paste_whitespace_and_invisible_format_chars(self):
        self.assertEqual(
            mail_report._normalize_tracking_code(" VNDB-\n001\t", "F", 2),
            "VNDB-001",
        )
        self.assertEqual(
            mail_report._normalize_tracking_code("VNDL-\u200b001", "J", 3),
            "VNDL-001",
        )

    def test_tracking_code_reports_cell_for_unsupported_control_character(self):
        with self.assertRaisesRegex(mail_report.MailReportError, "ô J7"):
            mail_report._normalize_tracking_code("VNDL-\x01-001", "J", 7)

    def test_prepare_fails_closed_when_source_data_is_empty(self):
        with patch.object(mail_report, "_read_source", return_value=([], 0)):
            with self.assertRaises(mail_report.MailReportError):
                mail_report.prepare(self.db, self.data, "local-bot")

    def test_latest_reply_skips_delivery_reports_even_with_month_in_subject(self):
        valid = {
            "internalDate": "10",
            "payload": {
                "headers": [
                    {"name": "Subject", "value": "Team FD tháng 11.2026"},
                    {"name": "Message-ID", "value": "<report@example.com>"},
                    {"name": "From", "value": "team@example.com"},
                ]
            },
        }
        for sender, content_type in (
            ("Mail Delivery Subsystem <mailer-daemon@googlemail.com>", "text/plain"),
            ("postmaster@example.com", "text/plain"),
            ("delivery@example.com", 'multipart/report; report-type="delivery-status"'),
        ):
            with self.subTest(sender=sender):
                bounce = {
                    "internalDate": "20",
                    "payload": {
                        "headers": [
                            {"name": "Subject", "value": "Delivery failure: Team FD tháng 11.2026"},
                            {"name": "Message-ID", "value": "<bounce@example.com>"},
                            {"name": "From", "value": sender},
                            {"name": "Content-Type", "value": content_type},
                        ]
                    },
                }
                with patch.object(
                    mail_report,
                    "_gmail_metadata_get",
                    return_value={
                        "id": "thread",
                        "messages": [bounce, valid],
                    },
                ):
                    reply = mail_report._latest_thread_message(None, "thread")
                self.assertEqual(reply["message_id"], "<report@example.com>")
                self.assertEqual(reply["subject"], "Team FD tháng 11.2026")
                self.assertEqual(reply["internal_date"], 10)
                with patch.object(
                    mail_report,
                    "_gmail_metadata_get",
                    return_value={
                        "id": "thread",
                        "messages": [bounce],
                    },
                ):
                    self.assertIsNone(mail_report._latest_thread_message(None, "thread"))

    def test_find_latest_thread_by_label_reads_only_metadata(self):
        title = "Team FD gửi xác nhận danh sách đơn hàng Cancel after checking từ OB tháng 11/2026"

        class Response:
            def __init__(self, value):
                self.value = value

            def json(self):
                return self.value

            def raise_for_status(self):
                return None

        class Session:
            def get(self, url, **kwargs):
                if url.endswith("/labels"):
                    return Response({"labels": [{"id": "Label_1", "name": "WH"}]})
                if url.endswith("/threads"):
                    self.list_request = (url, kwargs)
                    return Response({"threads": [{"id": "monthly-thread"}]})
                self.thread_request = (url, kwargs)
                return Response(
                    {
                        "id": "monthly-thread",
                        "messages": [
                            {
                                "id": "message-1",
                                "internalDate": "1",
                                "payload": {
                                    "headers": [
                                        {"name": "Subject", "value": title},
                                        {"name": "Message-ID", "value": "<mail@example.com>"},
                                        {"name": "From", "value": "Sender <sender@example.com>"},
                                        {"name": "To", "value": "team@example.com"},
                                        {"name": "Cc", "value": "copy@example.com"},
                                    ]
                                },
                            }
                        ],
                    }
                )

        session = Session()
        thread = mail_report._find_labeled_thread(session, "WH")
        self.assertEqual(thread["thread_id"], "monthly-thread")
        self.assertEqual(thread["message_id"], "<mail@example.com>")
        self.assertEqual(thread["headers"]["from"], "Sender <sender@example.com>")
        self.assertEqual(thread["references_header"], "<mail@example.com>")
        self.assertEqual(session.list_request[1]["params"]["labelIds"], ["Label_1"])
        self.assertEqual(session.thread_request[1]["params"]["format"], "metadata")
        self.assertNotIn("body", session.thread_request[1]["params"]["fields"])

    def test_gmail_payload_contains_report_body_and_xlsx(self):
        report = self.data / "report.xlsx"
        report.write_bytes(b"excel bytes")
        title = "Team FD gửi xác nhận danh sách đơn hàng Cancel after checking từ OB tháng 11.2026"

        class Response:
            def json(self):
                return {"id": "gmail-message-1", "threadId": "gmail-thread-1"}

            def raise_for_status(self):
                return None

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def get(self, url, **kwargs):
                if not url.endswith("/userinfo"):
                    raise AssertionError("No metadata GET after sending")

                class Profile:
                    def json(self):
                        return {"email": "owner@example.com"}

                    def raise_for_status(self):
                        return None

                return Profile()

            def post(self, _url, json, **kwargs):
                if _url.endswith("/modify"):
                    return Response()
                self.sent = json
                self.params = kwargs["params"]
                return Response()

        session = Session()
        latest = {
            "thread_id": "gmail-thread-1",
            "message_id": "<previous@example.com>",
            "references_header": "<previous@example.com>",
            "subject": title,
            "headers": {"from": "vendor@example.com", "to": "owner@example.com"},
        }
        with (
            patch.object(mail_report, "_authorized_session", return_value=session),
            patch.object(mail_report, "_gmail_label_id", return_value="Label_1"),
            patch.object(mail_report, "_find_labeled_thread", return_value=latest) as find,
        ):
            result = mail_report._send_gmail(
                self.data, self.config, report, "Unused generated title", date(2026, 11, 10), 17
            )
            find.assert_called_once_with(session, "WH", date(2026, 11, 10), "Label_1", strict=False)
        raw = session.sent["raw"]
        raw += "=" * (-len(raw) % 4)
        message = message_from_bytes(base64.urlsafe_b64decode(raw))
        self.assertEqual(message["To"], "vendor@example.com")
        self.assertEqual(message["From"], "owner@example.com")
        self.assertEqual(str(make_header(decode_header(message["Subject"]))), title)
        body = message.get_payload(0).get_payload(decode=True).decode("utf-8")
        self.assertEqual(
            body,
            "Team FD xác nhận số đơn hàng đã nhận bàn giao ngày 10/11/2026\n"
            "Tổng số đơn đã nhận: 17\nDanh sách đơn: File đính kèm.\n",
        )
        attachments = [part for part in message.walk() if part.get_filename()]
        self.assertEqual(attachments[0].get_filename(), "report.xlsx")
        self.assertEqual(attachments[0].get_payload(decode=True), b"excel bytes")
        self.assertEqual(session.sent["threadId"], "gmail-thread-1")
        self.assertEqual(session.params["fields"], "id,threadId")
        self.assertEqual(result["message_id"], message["Message-ID"])
        self.assertEqual(result["subject"], title)

    def test_gmail_reply_finds_label_again_and_uses_reply_all_headers(self):
        report = self.data / "report.xlsx"
        report.write_bytes(b"excel bytes")
        self.config["recipients"] = ["team@example.com", "warehouse@example.com"]
        self.config["excluded_recipients"] = ["removed@example.com"]

        class Response:
            def __init__(self, value):
                self.value = value

            def json(self):
                return self.value

            def raise_for_status(self):
                return None

        class Session:
            def __init__(self):
                self.sent = None

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def get(self, url, **kwargs):
                if url.endswith("/userinfo"):
                    return Response({"email": "owner@example.com"})
                if url.endswith("/labels"):
                    return Response({"labels": [{"id": "Label_1", "name": "WH"}]})
                if url.endswith("/threads"):
                    return Response({"threads": [{"id": "gmail-thread-1"}]})
                if url.endswith("/threads/gmail-thread-1"):
                    self.thread_request = (url, kwargs)
                    return Response(
                        {
                            "id": "gmail-thread-1",
                            "messages": [
                                {
                                    "id": "gmail-first",
                                    "threadId": "gmail-thread-1",
                                    "internalDate": "1",
                                    "payload": {
                                        "headers": [
                                            {
                                                "name": "Subject",
                                                "value": "Team FD gửi xác nhận danh sách đơn hàng Cancel after checking từ OB tháng 11/2026",
                                            },
                                            {"name": "Message-ID", "value": "<first@example.com>"},
                                            {"name": "References", "value": ""},
                                            {
                                                "name": "From",
                                                "value": "Vendor <vendor@example.com>",
                                            },
                                            {
                                                "name": "To",
                                                "value": "team@example.com, Removed@example.com, bounced@example.com",
                                            },
                                            {
                                                "name": "Cc",
                                                "value": "manager@example.com, removed@example.com, bounced@example.com",
                                            },
                                        ]
                                    },
                                },
                                {
                                    "internalDate": "99",
                                    "payload": {
                                        "headers": [
                                            {
                                                "name": "From",
                                                "value": "mailer-daemon@googlemail.com",
                                            },
                                            {
                                                "name": "Subject",
                                                "value": "Delivery Status Notification (Failure)",
                                            },
                                            {"name": "Message-ID", "value": "<bounce@example.com>"},
                                        ]
                                    },
                                },
                            ],
                        }
                    )
                self.metadata_request = (url, kwargs)
                return Response(
                    {
                        "id": "gmail-message-2",
                        "threadId": "gmail-thread-1",
                        "payload": {
                            "headers": [{"name": "Message-ID", "value": "<second@example.com>"}]
                        },
                    }
                )

            def post(self, _url, json, **_kwargs):
                if _url.endswith("/modify"):
                    return Response({"id": "gmail-thread-1"})
                self.sent = json
                self.params = _kwargs["params"]
                return Response(
                    {
                        "id": "gmail-message-2",
                        "threadId": "gmail-thread-1",
                        "payload": {
                            "headers": [{"name": "Message-ID", "value": "<second@example.com>"}]
                        },
                    }
                )

        session = Session()
        prior = {
            "thread_id": "stale-cached-thread",
            "message_id": "<first@example.com>",
            "references_header": "<first@example.com>",
        }
        with (
            patch.object(mail_report, "_authorized_session", return_value=session),
            patch.object(
                mail_report, "_failed_thread_recipients", return_value={"bounced@example.com"}
            ),
        ):
            result = mail_report._send_gmail(
                self.data,
                self.config,
                report,
                "Team FD gửi xác nhận danh sách đơn hàng Cancel after checking từ OB tháng 11/2026",
                date(2026, 11, 11),
                17,
                prior,
            )
        self.assertEqual(session.sent["threadId"], "gmail-thread-1")
        self.assertEqual(session.params["fields"], "id,threadId")
        raw = session.sent["raw"]
        raw += "=" * (-len(raw) % 4)
        message = message_from_bytes(base64.urlsafe_b64decode(raw))
        self.assertEqual(
            message["To"],
            "vendor@example.com, team@example.com",
        )
        self.assertEqual(message["Cc"], "manager@example.com")
        self.assertEqual(message["In-Reply-To"], "<first@example.com>")
        self.assertEqual(message["References"], "<first@example.com>")
        self.assertEqual(result["thread_id"], "gmail-thread-1")
        self.assertTrue(result["reply_all"])
        self.assertEqual(
            result["references_header"], "<first@example.com> " + message["Message-ID"]
        )

    def test_gmail_403_identifies_disabled_api_without_exposing_google_details(self):
        report = self.data / "report.xlsx"
        report.write_bytes(b"excel bytes")
        (self.data / "gmail-token.json").write_text("{}", encoding="utf-8")

        class Response:
            def __init__(self, value, status_code=200):
                self.value = value
                self.status_code = status_code

            def json(self):
                return self.value

            def raise_for_status(self):
                if self.status_code == 403:
                    error = RuntimeError("Google response")
                    error.response = self
                    raise error

        class Session:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def get(self, *_args, **_kwargs):
                return Response({"email": "owner@example.com"})

            def post(self, *_args, **_kwargs):
                return Response(
                    {
                        "error": {
                            "errors": [
                                {
                                    "reason": "accessNotConfigured",
                                    "message": "private project details",
                                }
                            ]
                        }
                    },
                    403,
                )

        with (
            patch.object(mail_report, "_authorized_session", return_value=Session()),
            patch.object(mail_report, "_gmail_label_id", return_value="Label_1"),
            patch.object(
                mail_report,
                "_find_labeled_thread",
                return_value={
                    "thread_id": "thread-1",
                    "subject": "Existing WH subject",
                    "message_id": "<previous@example.com>",
                    "references_header": "<previous@example.com>",
                    "headers": {"from": "vendor@example.com"},
                },
            ),
        ):
            with self.assertRaisesRegex(mail_report.MailReportError, "Gmail API chưa được bật"):
                mail_report._send_gmail(
                    self.data, self.config, report, "Subject", date(2026, 11, 10), 17
                )


class MailSetupTests(unittest.TestCase):
    def test_gmail_authorization_checks_identity_with_minimal_scopes(self):
        class Credentials:
            def to_json(self):
                return '{"token":"local-test-token"}'

        class Flow:
            def run_local_server(self, **kwargs):
                self.options = kwargs
                return Credentials()

        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {"email": "owner@example.com", "email_verified": True}

        class Session:
            def __init__(self, _credentials):
                self.calls = []

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return Response()

        sessions = []

        def session_factory(credentials):
            session = Session(credentials)
            sessions.append(session)
            return session

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "google-sheet-token.json").write_text(
                json.dumps({"client_id": "test-client", "client_secret": "test-secret"}),
                encoding="utf-8",
            )
            observed = {}

            def flow_factory(client, scopes):
                observed["client"] = client
                observed["scopes"] = scopes
                observed["flow"] = Flow()
                return observed["flow"]

            token = setup_mail_report.authorize_gmail(
                root,
                "owner@example.com",
                flow_factory=flow_factory,
                session_factory=session_factory,
            )
        self.assertEqual(token, {"token": "local-test-token"})
        self.assertEqual(observed["scopes"], mail_report.GMAIL_AUTH_SCOPES)
        self.assertEqual(observed["flow"].options["port"], 0)
        self.assertEqual(
            sessions[0].calls[0][0], "https://openidconnect.googleapis.com/v1/userinfo"
        )

    def test_parse_sheet_url_accepts_gid_in_query_or_fragment(self):
        sheet_id = "17mGAO7SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss"
        self.assertEqual(
            setup_mail_report.parse_sheet_url(
                f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit?gid=1404098047#gid=1404098047"
            ),
            (sheet_id, "1404098047"),
        )
        self.assertEqual(
            setup_mail_report.parse_sheet_url(
                f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit#gid=1404098047"
            ),
            (sheet_id, "1404098047"),
        )
        for value in ("http://docs.google.com/spreadsheets/d/a/edit", "https://evil.example/a"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                setup_mail_report.parse_sheet_url(value)

    def test_configure_saves_oauth_and_private_report_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            template = root / "template.xlsx"
            template.write_bytes(workbook_fixture())
            recipients = [f"person{index}@example.com" for index in range(25)]
            config = setup_mail_report.configure(
                root,
                "https://docs.google.com/spreadsheets/d/17mGAO7SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss/edit?gid=1404098047",
                str(template),
                "owner@example.com",
                recipients,
                "Phiếu giao nhận hàng WH - {date}",
                authorize=lambda *_args: {"token": "local-test-token"},
            )
            self.assertEqual(config["vndb_column"], "F")
            self.assertEqual(config["vndl_column"], "J")
            self.assertTrue(mail_report.gmail_token_path(root, config["sender"]).is_file())
            self.assertEqual(config["recipients"], recipients)
            self.assertEqual(
                json.loads((root / "email-report.json").read_text(encoding="utf-8"))["sheet_gid"],
                "1404098047",
            )

    def test_configure_authorizes_each_sender_account(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            template = root / "template.xlsx"
            template.write_bytes(workbook_fixture())
            senders = ["owner@example.com", "warehouse@example.com"]
            authorized = []

            def authorize(_data_dir, sender):
                authorized.append(sender)
                return {"token": sender}

            config = setup_mail_report.configure(
                root,
                "https://docs.google.com/spreadsheets/d/17mGAO7SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss/edit?gid=1404098047",
                str(template),
                senders,
                ["team@example.com"],
                "Phiếu giao nhận hàng WH - {date}",
                authorize=authorize,
            )
            self.assertEqual(authorized, senders)
            self.assertEqual(config["senders"], senders)
            self.assertTrue(mail_report.gmail_token_path(root, config["sender"]).is_file())
            self.assertTrue(mail_report.gmail_token_path(root, senders[1]).is_file())

    def test_update_senders_preserves_existing_authorization_and_adds_new_one(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            template = root / "template.xlsx"
            template.write_bytes(workbook_fixture())
            config = {
                "spreadsheet_id": "17mGAO7SY4dCqSb2mJiN0Qori4amBRcEiB_sYluV_Ss",
                "sheet_gid": "1404098047",
                "vndb_column": "F",
                "vndl_column": "J",
                "template_path": str(template),
                "sender": "owner@example.com",
                "recipients": ["owner@example.com"],
                "subject": "Phiếu giao nhận hàng WH - {date}",
            }
            (root / "email-report.json").write_text(json.dumps(config), encoding="utf-8")
            (root / "gmail-token.json").write_text(
                json.dumps({"token": "existing", "scopes": list(mail_report.GMAIL_AUTH_SCOPES)}),
                encoding="utf-8",
            )
            authorizations = []

            def authorize(_data_dir, sender):
                authorizations.append(sender)
                return {"token": "new", "scopes": list(mail_report.GMAIL_AUTH_SCOPES)}

            updated = setup_mail_report.update_senders(
                root,
                ["owner@example.com", "warehouse@example.com"],
                authorize=authorize,
            )
            self.assertEqual(updated["senders"], ["owner@example.com", "warehouse@example.com"])
            self.assertEqual(authorizations, ["warehouse@example.com"])
            self.assertTrue(mail_report.gmail_token_path(root, "warehouse@example.com").is_file())
            setup_mail_report.update_senders(
                root,
                ["warehouse@example.com", "owner@example.com"],
                authorize=authorize,
            )
            self.assertEqual(authorizations, ["warehouse@example.com"])
