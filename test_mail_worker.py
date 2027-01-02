import os
import smtplib
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from email import policy
from email.parser import BytesParser
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from gmail_mailbox import Gmail, Mail, send_followup, send_test_email
from mail_backlog import DAILY_EMAIL_LIMIT, month_backlog
from mail_controls import Command, Draft
from mail_tracker import EVENT_HEADERS, TRACKER_HEADERS, Application, Event, Tracker
from mail_worker import (
    DEMO_APPLICATION_ID, Settings, Worker, _hash, _reply_matches, business_days_after,
    main, prepare_approval_test,
)

UTC = ZoneInfo("UTC")
NOW = datetime(2026, 12, 29, 10, 7, tzinfo=UTC)
APPLIED = datetime(2026, 12, 25, 14, tzinfo=UTC)
SETTINGS = Settings("me@example.net", "notify@example.net", "test", APPLIED.date(), UTC, "", "", "")
APP = Application(2, "acme.example", "Engineer", "hr@acme.example", "<app@id>", APPLIED, "waiting", "0", "")


def email_at(mid, stamp, *, author, to=SETTINGS.sender, other=""):
    text = (
        f"Message-ID: {mid}\r\nFrom: {author}\r\nTo: {to}\r\nSubject: Engineer\r\n"
        f"{other}\r\nhello"
    )
    return Mail(b"1", stamp, BytesParser(policy=policy.default).parsebytes(text.encode()))


class WorkerTests(unittest.TestCase):
    def test_test_attachment_is_only_sent_to_notification_inbox(self):
        with patch("gmail_mailbox.smtplib.SMTP_SSL") as smtp:
            deliver = smtp.return_value.__enter__.return_value.send_message
            deliver.return_value = {}
            send_test_email(SETTINGS.sender, SETTINGS.password, SETTINGS.recipient,
                            "Test", "Body", pdf=b"approved bytes")
        message, _, recipients = deliver.call_args.args
        self.assertEqual(recipients, [SETTINGS.recipient])
        attachment, = message.iter_attachments()
        self.assertEqual(attachment.get_payload(decode=True), b"approved bytes")

    def test_automatic_followup_requires_opt_in_and_sends_once(self):
        self.worker.settings = replace(SETTINGS, live=True)
        self.tracker.events[f"digest:{NOW.date()}"] = Event(2, "sent", NOW.replace(hour=8))
        with patch("mail_worker.send_followup") as send:
            self.worker.preview_due_followups(self.apps)
            send.assert_not_called()
            self.worker.settings = replace(SETTINGS, live=True, automatic=True)
            self.worker.preview_due_followups(self.apps)
            self.worker.preview_due_followups(self.apps)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2:5], ([APP.contact], APP.role, APP.id))

    def test_unrelated_incoming_thread_gets_a_draft_without_outgoing_followup(self):
        self.worker.controls = Mock()
        self.gmail.scan.return_value = [email_at("<new@id>", NOW, author="new@example.org")]
        with patch("mail_worker._classify", return_value=("positive", "Interested", "Can we talk?")):
            self.worker.process_replies(self.apps.copy(), notify=False)
        row = self.tracker.add.call_args.args[0][0]
        self.assertEqual(row[5], "positive")
        self.assertTrue(row[3].startswith("incoming:"))
        self.worker.controls.save_draft.assert_called_once()

    def test_live_reply_requires_matching_approval_and_sender(self):
        from mail_worker import _reply_key
        parent = email_at("<reply@id>", NOW, author=APP.contact)
        self.apps[APP.id] = replace(APP, status="replied")
        revision = _reply_key(parent)
        self.tracker.events[revision] = Event(2, "handled", NOW)
        self.gmail.scan.return_value = [parent]
        self.worker.settings = replace(SETTINGS, live=True)
        self.worker.controls = Mock()
        controls = self.worker.controls
        controls.has_stop.return_value = False
        controls.drafts.return_value = {APP.id: Draft(APP.id, revision, "Summary", "Draft")}
        controls.commands.return_value = [Command("a", "send live reply", APP.id, revision, "Approved", "owner")]
        with patch("mail_worker.send_followup") as send:
            self.worker.deliver_approvals(test_only=True)
            send.assert_not_called()
            self.worker.deliver_approvals()
            self.worker.deliver_approvals()
        send.assert_called_once()
        self.assertEqual(send.call_args.args[4:], (parent.id, "Approved"))

    def test_monitor_prepares_reply_without_sending_mail(self):
        self.worker.controls = Mock()
        self.gmail.scan.return_value = [email_at("<new@id>", NOW, author=APP.contact)]
        with patch("mail_worker._classify", return_value=("interview", "Asked about availability", "What time?")), patch("mail_worker.send_test_email") as send:
            self.worker.process_replies(self.apps.copy(), notify=False)
        send.assert_not_called()
        self.assertEqual(self.worker.controls.save_draft.call_args.args[0].text, "What time?")
        self.assertEqual(self.apps[APP.id].status, "interview")

    def test_january_keeps_december_threads_and_pending_replies(self):
        january = NOW.replace(year=2027, month=1, day=1)
        other = replace(APP, id="<second@id>", contact="second@example.invalid")
        report = month_backlog({**self.apps, other.id: other}, {}, {other.id}, january, 0, date(2026, 12, 1))
        self.assertEqual(report.due, (APP.contact,))
        self.assertEqual(report.pending_ids, (other.id,))
        self.assertEqual(type(report).from_rows(report.rows()), report)

    def setUp(self):
        self.gmail = Mock()
        self.gmail.scan.return_value = [email_at(APP.id, APPLIED, author=SETTINGS.sender, to=APP.contact)]
        self.gmail.sent_texts.return_value = ["My application for the Engineer position"]
        model = patch("mail_worker.draft_batch", return_value=["Is the role still open?"])
        self.model = model.start()
        self.addCleanup(model.stop)
        self.tracker = Mock()
        self.tracker.events = {}
        self.apps = {APP.id: APP}
        self.tracker.applications.side_effect = self.apps.copy
        self.tracker.stop.side_effect = lambda app, status: self.apps.update({
            app.id: replace(app, status=status)
        })

        def record(key, state, stamp):
            self.tracker.events[key] = Event(2, state, stamp)

        self.tracker.record.side_effect = record
        self.tracker.record_manual_followups.side_effect = lambda items: [
            record(key, "observed", stamp) for key, stamp in items.items()
        ]
        self.worker = Worker(SETTINGS, self.gmail, self.tracker)
        self.worker.now = Mock(return_value=NOW)

    def test_schedule_uses_business_days_and_digest_grace(self):
        self.assertEqual(business_days_after(APPLIED.date(), 2), NOW.date())
        with patch("mail_worker.send_test_email") as send:
            self.worker.now.return_value = NOW.replace(hour=8)
            self.worker.preview_due_followups(self.apps)
            self.worker.now.return_value = NOW
            self.worker.preview_due_followups(self.apps)
            self.worker.preview_due_followups(self.apps)
            self.assertEqual(send.call_count, 2)
            self.assertEqual(self.worker.followup_state(APP, preview=True), (1, date(2027, 1, 5)))
            self.worker.now.return_value = NOW.replace(year=2027, month=1, day=5, hour=8)
            self.worker.preview_due_followups(self.apps)
            self.worker.now.return_value = self.worker.now.return_value.replace(hour=10)
            self.worker.preview_due_followups(self.apps)
            self.assertEqual(send.call_count, 4)
            self.assertEqual(self.worker.followup_state(APP, preview=True), (2, None))
            self.assertEqual(self.worker.followup_state(APP), (0, NOW.date()))
            self.assertEqual(self.apps[APP.id].status, "waiting")
            self.assertTrue(all(call.args[2] == SETTINGS.recipient for call in send.call_args_list))

    def test_sent_import_skips_worker_notifications_and_deduplicates(self):
        sent = email_at("<new@id>", NOW, author=SETTINGS.sender, to=APP.contact)
        notice = email_at(
            "<test@id>", NOW, author=SETTINGS.sender, to=SETTINGS.recipient,
            other="X-Mail-Agent: test\r\n",
        )
        self.gmail.scan.return_value = [sent, sent, notice]
        self.worker.import_applications()
        rows = self.tracker.add.call_args.args[0]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2:4], [APP.contact, sent.id])

    def test_reply_headers_take_precedence_over_domain(self):
        other = replace(APP, id="<other@id>", contact="team@different.example")
        reply = email_at(
            "<reply@id>", NOW, author=APP.contact,
            other="In-Reply-To: <other@id>\r\nReferences: <app@id> <other@id>\r\n",
        )
        self.assertEqual(_reply_matches(
            reply, {APP.id: APP, other.id: other},
            {APP.id, other.id}, {APP.contact}
        ), [other])
        self.assertEqual(_reply_matches(
            reply, self.apps, set(), {"recruiter@acme.example"}
        ), [APP])

    def test_automatic_acknowledgement_keeps_waiting_and_human_reply_stops(self):
        automatic = email_at("<auto@id>", NOW, author=APP.contact)
        human = email_at("<human@id>", NOW, author=APP.contact)
        self.gmail.scan.return_value = [automatic, human]
        with patch("mail_worker._classify", side_effect=[
            ("automatic", "Acknowledged", ""),
            ("person", "Asked a question.", "Draft answer"),
        ]), patch("mail_worker.send_test_email") as send:
            self.worker.process_replies(self.apps.copy())
        self.assertEqual(self.apps[APP.id].status, "replied")
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], SETTINGS.recipient)
        self.assertIn("Draft answer", send.call_args.args[-1])

    def test_reply_or_hold_added_after_digest_prevents_preview(self):
        self.tracker.events[f"digest:{NOW.date()}"] = Event(2, "sent", NOW.replace(hour=8))
        self.gmail.scan.return_value += [email_at("<reply@id>", NOW, author=APP.contact)]
        with patch("mail_worker.send_test_email") as send:
            self.worker.preview_due_followups(self.apps.copy())
            self.gmail.scan.return_value = [email_at(APP.id, APPLIED, author=SETTINGS.sender, to=APP.contact)]
            self.apps[APP.id] = replace(APP, status="hold")
            self.worker.preview_due_followups({APP.id: APP})
        send.assert_not_called()
        self.assertEqual(self.tracker.events[f"followup-preview:{_hash(APP.id)}:1"].state, "cancelled")

    def test_uncertain_delivery_is_not_retried(self):
        with patch("mail_worker.send_test_email", side_effect=OSError) as send:
            with self.assertRaises(OSError):
                self.worker.notify("key", "test", "body")
            self.assertFalse(self.worker.notify("key", "test", "body"))
        self.assertEqual(self.tracker.events["key"].state, "reserved")
        send.assert_called_once()

    def test_manual_sample_sends_one_report_for_at_most_three_original_messages(self):
        self.gmail.scan.return_value = [
            email_at(f"<{i}@id>", NOW - timedelta(minutes=i), author=SETTINGS.sender, to=f"user{i}@example.net")
            for i in range(5)
        ] + [
            email_at("<notice@id>", NOW, author=SETTINGS.sender, to=SETTINGS.recipient,
                     other="X-Mail-Agent: test\r\n"),
        ]
        with patch("mail_worker.send_test_email") as send:
            self.assertEqual(self.worker.send_sample("sample-1"), 3)
            self.worker.send_sample("sample-1")
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], SETTINGS.recipient)
        self.assertIn("user2@example.net", send.call_args.args[-1])
        self.assertNotIn("user3@example.net", send.call_args.args[-1])
        self.tracker.add.assert_not_called()

    def test_same_subject_uses_each_original_body(self):
        for mid, body in [("<one@id>", "I applied for QA"), ("<two@id>", "Seeking Python openings")]:
            mail = email_at(mid, NOW, author=SETTINGS.sender)
            self.gmail.sent_texts.return_value = [body]
            self.worker.draft_followup(mail, 1)
            self.assertEqual(self.model.call_args.args[0][0]["body"], body)
            self.gmail.sent_texts.assert_called_with([mail])

    def test_approval_demo_is_synthetic_and_does_not_send(self):
        controls = Mock()
        controls.drafts.return_value = {}
        with patch("mail_worker.send_test_email") as send:
            prepare_approval_test(self.tracker, controls, NOW)
        row = self.tracker.add.call_args.args[0][0]
        self.assertEqual(row[2:4], ["recruiter@example.invalid", DEMO_APPLICATION_ID])
        self.assertEqual(controls.save_draft.call_args.args[0].application_id, DEMO_APPLICATION_ID)
        send.assert_not_called()

    def test_approval_run_avoids_import_and_followups(self):
        self.worker.controls = Mock()
        self.worker.controls.commands.return_value = []
        with patch.object(self.worker, "import_applications") as ingest, patch(
            "mail_worker.send_test_email"
        ) as send:
            self.worker.run_approvals()
        ingest.assert_not_called()
        send.assert_not_called()
        self.gmail.scan.assert_not_called()

    def test_event_reservation_is_loaded_from_sheet_on_next_run(self):
        with patch("mail_tracker.gspread.service_account_from_dict") as service:
            book = service.return_value.open_by_key.return_value
            apps = Mock()
            log = Mock()
            book.worksheet.side_effect = lambda name: log if name.endswith(" Events") else apps
            apps.row_values.return_value = list(TRACKER_HEADERS)
            log.row_values.return_value = list(EVENT_HEADERS)
            log.get_all_values.return_value = [list(EVENT_HEADERS)]
            log.append_row.return_value = {
                "updates": {"updatedRange": "'Test Events'!A2:C2"}
            }
            tracker = Tracker("{}", "fake", "Test")
            tracker.record("followup:example:1", "reserved", NOW)
            log.append_row.assert_called_once_with(
                ["followup:example:1", "reserved", NOW.isoformat()],
                value_input_option="RAW",
                insert_data_option="INSERT_ROWS",
            )
            log.get_all_values.return_value.append(["followup:example:1", "reserved", NOW.isoformat()])
            tracker = Tracker("{}", "fake", "Test")
            self.assertEqual(tracker.events["followup:example:1"], Event(2, "reserved", NOW))

    def test_smtp_uses_only_notification_address(self):
        with patch("gmail_mailbox.smtplib.SMTP_SSL") as smtp:
            smtp.return_value.__enter__.return_value.send_message.return_value = {}
            send_test_email(SETTINGS.sender, SETTINGS.password, SETTINGS.recipient, "Test", APP.contact)
        mail, sender, recipients = smtp.return_value.__enter__.return_value.send_message.call_args.args
        self.assertEqual(sender, SETTINGS.sender)
        self.assertEqual(recipients, [SETTINGS.recipient])
        self.assertEqual(str(mail["To"]), SETTINGS.recipient)
        self.assertEqual(mail["X-Mail-Agent"], "test")

    def test_smtp_reports_a_refused_recipient(self):
        recipients = [APP.contact, "refused@example.invalid"]
        with patch("gmail_mailbox.smtplib.SMTP_SSL") as smtp:
            smtp.return_value.__enter__.return_value.send_message.return_value = {
                recipients[1]: (550, b"rejected")
            }
            with self.assertRaises(smtplib.SMTPRecipientsRefused):
                send_followup(SETTINGS.sender, SETTINGS.password, recipients, APP.role, APP.id, "Draft")

    def test_worker_applies_stop_then_skips_approved_reply(self):
        self.apps[APP.id] = replace(APP, status="replied")
        controls = Mock()
        approval = Command("a", "send reply", APP.id, "rev", "Approved text", "owner@example.net")
        hold = Command("b", "hold", APP.id, "", "", "owner@example.net")
        controls.commands.return_value = [approval, hold]
        controls.drafts.return_value = {APP.id: Draft(APP.id, "rev", "Summary", "Raw draft")}
        self.tracker.set_status.side_effect = self.tracker.stop.side_effect
        self.worker.controls = controls
        self.tracker.events["backlog:2026-12-01"] = Event(2, "sent", NOW)
        with patch("mail_worker.send_test_email") as send:
            self.worker.run()
        send.assert_not_called()
        self.assertEqual(self.apps[APP.id].status, "hold")
        self.assertIn("skipped", [call.args[1] for call in controls.finish.call_args_list])

    def test_worker_delivers_only_the_approved_text_once_in_test_mode(self):
        self.apps[APP.id] = replace(APP, status="replied")
        controls = Mock()
        command = Command("a", "send reply", APP.id, "rev", "Approved text", "owner@example.net")
        controls.commands.return_value = [command, replace(command, id="b")]
        controls.drafts.return_value = {APP.id: Draft(APP.id, "rev", "Summary", "Raw draft")}
        controls.has_stop.return_value = False
        self.worker.controls = controls
        with patch("mail_worker.send_test_email") as send:
            self.worker.deliver_approvals()
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], SETTINGS.recipient)
        self.assertIn("Approved text", send.call_args.args[-1])
        self.assertNotIn("Raw draft", send.call_args.args[-1])
        self.assertEqual([call.args[1] for call in controls.finish.call_args_list], ["done", "done"])

    def queue_followup(self, revision, live):
        controls = Mock()
        controls.commands.return_value = [Command("a", "send followup", APP.id, revision, "Approved text", "owner")]
        controls.has_stop.return_value = False
        self.worker = Worker(replace(SETTINGS, live=live), self.gmail, self.tracker, controls)
        self.worker.now = Mock(return_value=NOW)
        with patch("gmail_mailbox.smtplib.SMTP_SSL") as smtp:
            smtp.return_value.__enter__.return_value.send_message.return_value = {}
            self.worker.run_approvals()
        return controls, smtp.return_value.__enter__.return_value.send_message

    def test_live_followup_replies_in_the_original_thread(self):
        controls, send = self.queue_followup("live:1", True)
        message, _, recipients = send.call_args.args
        self.assertEqual(recipients, [APP.contact])
        self.assertEqual(message["Subject"], "Re: Engineer")
        self.assertEqual(message["In-Reply-To"], APP.id)
        self.assertIsNone(message["X-Mail-Agent"])
        self.assertEqual(message.get_content().strip(), "Approved text")
        self.assertEqual(controls.finish.call_args.args[1], "done")
        self.assertEqual(self.tracker.events[f"sent-followup:{_hash(APP.id)}:1"].state, "sent")

    def test_live_approval_is_not_sent_by_a_test_mode_worker(self):
        controls, send = self.queue_followup("live:1", False)
        send.assert_not_called()
        self.assertEqual(controls.finish.call_args.args[1], "skipped")

    def test_test_followup_goes_to_the_notification_inbox_only(self):
        _, send = self.queue_followup("test:1", True)
        self.assertEqual(send.call_args.args[2], [SETTINGS.recipient])
        self.assertNotIn(f"sent-followup:{_hash(APP.id)}:1", self.tracker.events)

    def test_legacy_preview_history_does_not_count_as_a_real_send(self):
        self.tracker.events[f"followup:{_hash(APP.id)}:1"] = Event(2, "sent", NOW)
        self.assertEqual(self.worker.followup_state(APP, preview=True)[0], 1)
        self.assertEqual(self.worker.followup_state(APP)[0], 0)

    def test_recovery_processes_test_followup_and_leaves_live_command_queued(self):
        controls = Mock()
        live = Command("a", "send followup", APP.id, "live:1", "Live text", "owner")
        approved = replace(live, id="b", revision="test:1", text="Approved test text")
        controls.commands.return_value = [live, approved]
        controls.has_stop.return_value = False
        self.worker.controls = controls
        self.worker.settings = replace(SETTINGS, live=True)
        with patch("mail_worker.send_test_email") as send, patch("mail_worker.send_followup") as live_send:
            self.worker.run_approvals(test_only=True)
        live_send.assert_not_called()
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], SETTINGS.recipient)
        controls.finish.assert_called_once_with(approved, "done", "Sent to the test inbox, not to the recipient.")

    def test_import_counts_manual_followups_from_the_same_gmail_thread(self):
        initial = replace(email_at(APP.id, APPLIED, author=SETTINGS.sender, to=APP.contact), thread_id="42")
        followup = replace(email_at("<followup@id>", NOW, author=SETTINGS.sender, to=APP.contact), thread_id="42")
        self.gmail.scan.return_value = [followup, initial]
        self.worker.import_applications()
        self.tracker.add.assert_called_once_with([])
        self.assertEqual(self.worker.followup_state(APP), (1, date(2027, 1, 5)))
        report = month_backlog(self.apps, self.worker.observed, set(), NOW, 0)
        self.assertEqual(report.total, 0)

    def test_backlog_deduplicates_addresses_and_excludes_other_months_and_replies(self):
        other = replace(APP, id="<other@id>", contact="hr@acme.example, another@acme.example")
        waiting = replace(APP, id="<waiting@id>", contact="new@example.net", sent=NOW)
        old = replace(APP, id="<old@id>", contact="old@example.net", sent=APPLIED.replace(month=11))
        replied = replace(APP, id="<replied@id>", status="replied", contact="replied@example.net")
        pending = replace(APP, id="<pending@id>", contact="pending@example.net")
        apps = {app.id: app for app in (APP, other, waiting, old, replied, pending)}
        observed = {_hash(other.id): [(NOW, {_hash("another@acme.example")})]}
        report = month_backlog(apps, observed, {pending.id}, NOW, 399)
        self.assertEqual(report.due, ("hr@acme.example",))
        self.assertEqual(report.waiting, ("new@example.net",))
        self.assertEqual((report.total, report.unresolved, report.emails_remaining), (2, 1, 1))

    def test_backlog_is_emailed_once_and_test_previews_do_not_lower_count(self):
        self.worker.controls = Mock()
        self.tracker.events[f"followup:{_hash(APP.id)}:1"] = Event(2, "sent", NOW)
        with patch("mail_worker.send_test_email") as send:
            report = self.worker.report_backlog()
            self.worker.report_backlog()
        self.assertEqual(report.due, (APP.contact,))
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2], SETTINGS.recipient)
        self.assertIn("Unique contacts awaiting a first follow-up: 1", send.call_args.args[-1])

    def test_daily_limit_counts_uncertain_sends_and_resets_next_calendar_day(self):
        self.tracker.events.update({
            f"used:{i}": Event(i + 2, "sent", NOW) for i in range(DAILY_EMAIL_LIMIT - 2)
        })
        self.tracker.events["uncertain"] = Event(401, "reserved", NOW)
        self.tracker.events["cancelled"] = Event(402, "cancelled", NOW)
        with patch("mail_worker.send_test_email") as send:
            self.assertTrue(self.worker.notify("last", "test", "body"))
            self.assertFalse(self.worker.notify("over-cap", "test", "body"))
            self.assertNotIn("over-cap", self.tracker.events)
            send.assert_called_once()
            self.worker.now.return_value = NOW + timedelta(days=1)
            self.assertTrue(self.worker.notify("over-cap", "test", "body"))
            self.assertEqual(send.call_count, 2)

    def test_local_dry_run_does_not_open_sheets_or_send_mail(self):
        env = {
            "GMAIL_ADDRESS": SETTINGS.sender, "NOTIFICATION_EMAIL": SETTINGS.recipient,
            "GMAIL_APP_PASSWORD": "fake", "MAIL_START_DATE": "2026-12-25",
        }
        with (
            patch("sys.argv", ["mail_worker.py", "--dry-run"]),
            patch.dict(os.environ, env, clear=True),
            patch("mail_worker.load_dotenv"),
            patch("mail_worker.imaplib.IMAP4_SSL"),
            patch("mail_worker.Gmail", return_value=self.gmail),
            patch("mail_worker.Tracker") as tracker,
            patch("mail_worker.send_test_email") as send,
        ):
            self.assertEqual(main(), 0)
        self.assertEqual(self.gmail.scan.call_count, 2)
        tracker.assert_not_called()
        send.assert_not_called()

    def test_gmail_scans_new_uids_with_read_only_imap(self):
        client = Mock()
        client.list.return_value = (
            "OK", [b'(\\HasNoChildren \\Sent) "/" "[Gmail]/Sent Mail"',
                   b'(\\HasNoChildren \\All) "/" "[Gmail]/All Mail"'],
        )
        client.select.return_value = ("OK", [b"1"])
        client.response.return_value = ("UIDVALIDITY", [b"7"])
        headers = b"From: someone@acme.example\r\nMessage-ID: <sample@id>\r\n\r\n"
        client.uid.side_effect = [
            ("OK", [b"1"]),
            ("OK", [
                (b'1 (UID 1 INTERNALDATE "29-Dec-2026 10:00:00 +0000" BODY[HEADER] {75}', headers),
                b" X-GM-THRID 42)",
            ]),
            ("OK", [b"1"]),
        ]
        gmail = Gmail(client)
        first = gmail.scan("all", NOW.date())
        self.assertIs(gmail.scan("all", NOW.date())[0], first[0])
        self.assertEqual(first[0].id, "<sample@id>")
        self.assertEqual(first[0].thread_id, "42")
        self.assertEqual(client.uid.call_count, 3)
        client.select.assert_called_with(b'"[Gmail]/All Mail"', readonly=True)


if __name__ == "__main__":
    unittest.main()
