import html
import re
import unittest
from dataclasses import replace
from datetime import date, datetime, timezone
from unittest.mock import Mock, patch

import httpx

from mail_backlog import Backlog
from mail_controls import Draft
from owner_profile import Profile
from mail_tracker import Application
from web_app import _dispatch_worker, create_app

PASSWORD = "offline-only-test-passphrase"
APP = Application(
    2, "acme.example", "Engineer", "hr@acme.example", "<app@example.net>",
    datetime(2026, 12, 25, tzinfo=timezone.utc), "replied", "0", "",
)
DRAFT = Draft(APP.id, "reply:current", "They asked for a resume.", "Hello, I can send my resume.")


class WebAppTests(unittest.TestCase):
    def setUp(self):
        self.app = create_app({
            "TESTING": True, "SECRET_KEY": "test-only", "SESSION_COOKIE_SECURE": False,
            "DASHBOARD_PASSWORD": PASSWORD,
        })
        self.client = self.app.test_client()
        self.store = Mock()
        self.store.profile = Profile()
        self.store.applications.return_value = {APP.id: APP}
        self.store.drafts.return_value = {APP.id: DRAFT}
        self.store.commands.return_value = []
        self.store.backlog.return_value = Backlog(
            date(2026, 12, 1), date(2026, 12, 28), ("hr@acme.example",), (), 0, 400
        )
        self.store.has_stop.return_value = False
        store_patch = patch("web_app._controls", return_value=self.store)
        store_patch.start()
        self.addCleanup(store_patch.stop)

    def sign_in(self):
        self.client.get("/")
        with self.client.session_transaction() as state:
            csrf = state["csrf"]
        response = self.client.post("/login", data={"password": PASSWORD, "csrf": csrf})
        self.assertEqual(response.status_code, 302)
        with self.client.session_transaction() as state:
            state["csrf"] = "test-csrf"

    def preview(self, instruction, selected=APP.id, **fields):
        response = self.client.post("/preview", data={
            "csrf": "test-csrf", "instruction": instruction, "application": selected, **fields,
        })
        text = response.get_data(as_text=True)
        token = re.search(r'name="token" value="([^"]+)"', text)
        return response, html.unescape(token[1]) if token else ""

    def test_health_and_dashboard_access(self):
        self.assertEqual(self.client.get("/healthz").json, {"status": "ok"})
        self.assertIn(b"Dashboard password", self.client.get("/").data)
        self.assertEqual(self.client.get("/dashboard").status_code, 302)
        self.sign_in()
        dashboard = self.client.get("/dashboard", query_string={"application": APP.id})
        self.assertIn(b"Tell the agent what to do", dashboard.data)
        self.assertIn(b"Reply draft", dashboard.data)
        self.assertIn(b"Contact totals and daily email limit", dashboard.data)
        self.assertIn(b"0 / 400", dashboard.data)
        self.assertEqual(dashboard.headers["Cache-Control"], "no-store")

    def test_password_login_rejects_wrong_password_and_removed_oauth_route(self):
        self.client.get("/")
        with self.client.session_transaction() as state:
            csrf = state["csrf"]
        response = self.client.post("/login", data={"password": "wrong", "csrf": csrf})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.client.get("/dashboard").status_code, 302)
        self.assertEqual(self.client.get("/auth/callback").status_code, 404)
        self.sign_in()
        self.app.config["DASHBOARD_PASSWORD"] = "rotated-test-passphrase"
        self.assertEqual(self.client.get("/dashboard").status_code, 302)

    def chat(self, message, token=""):
        return self.client.post("/chat", data={"csrf": "test-csrf", "message": message,
                                                "mid": APP.id, "token": token}).get_json()

    def test_chat_approval_requires_exact_current_preview(self):
        self.sign_in()
        self.assertIn("Open a draft", self.chat("ok")["answer"])
        self.assertIn(b"Mail assistant", self.client.get("/dashboard").data)
        first = self.chat("Show draft")
        with patch("chat.generate_text", return_value="New wording."):
            edited = self.chat("Make it shorter", first["token"])
        self.assertIn("changed", self.chat("yes", first["token"])["answer"])
        self.store.enqueue.assert_not_called()
        with patch("web_app._dispatch_worker", return_value=True):
            self.chat("Okay, send it", edited["token"])
            self.chat("OK", edited["token"])
        self.store.enqueue.assert_called_once()
        self.assertEqual(self.store.enqueue.call_args.args[0].text, "New wording.")

    def test_chat_checks_attachment_and_revision(self):
        self.sign_in()
        self.store.drafts.return_value = {APP.id: replace(DRAFT, summary="Requests your resume.")}
        self.store.profile = Profile("Profile", b"first")
        preview = self.chat("Review draft")
        self.assertEqual(preview["proposal"]["pdf"], self.store.profile.fingerprint)
        self.store.profile = Profile("Profile", b"second")
        self.assertIn("changed", self.chat("yes", preview["token"])["answer"])
        self.store.drafts.return_value = {APP.id: replace(DRAFT, revision="new")}
        self.assertIn("new reply", self.chat("yes", preview["token"])["answer"])
        self.store.enqueue.assert_not_called()

    def test_profile_page_and_skip(self):
        self.sign_in()
        self.assertIn(b"Approved", self.client.get("/profile").data)
        preview = self.chat("Review draft")
        self.assertEqual(self.chat("skip", preview["token"])["skip"], APP.id)
        self.store.enqueue.assert_not_called()

    def test_typed_stop_is_previewed_before_queue_or_dispatch(self):
        self.sign_in()
        with patch("web_app._dispatch_worker", return_value=True) as dispatch:
            response, token = self.preview("called Acme", selected="")
            self.assertIn(b"Mark as called", response.data)
            self.store.enqueue.assert_not_called()
            dispatch.assert_not_called()
            response = self.client.post("/approve", data={"csrf": "test-csrf", "token": token})
            self.assertEqual(response.status_code, 302)
            dispatch.assert_called_once()
        command = self.store.enqueue.call_args.args[0]
        self.assertEqual((command.action, command.application_id, command.owner), ("called", APP.id, "owner"))

    def test_rewrite_and_explicit_approval_use_reviewed_text(self):
        self.sign_in()
        with (
            patch("web_app.generate_text", return_value="I can send my resume."),
            patch("web_app._dispatch_worker", return_value=False),
        ):
            response, token = self.preview("make it shorter")
            self.assertIn(b"I can send my resume.", response.data)
            self.store.enqueue.assert_not_called()
            response = self.client.post("/approve", data={"csrf": "test-csrf", "token": token})
            self.assertEqual(response.status_code, 302)
        self.assertEqual(self.store.enqueue.call_args.args[0].text, "I can send my resume.")

    def test_approval_rejects_forged_csrf_and_stale_draft(self):
        self.sign_in()
        _, token = self.preview("review draft")
        self.assertEqual(self.client.post("/approve", data={"token": token}).status_code, 400)
        self.assertEqual(self.client.post("/approve", data={
            "csrf": "test-csrf", "token": "forged",
        }).status_code, 400)
        self.store.drafts.return_value = {APP.id: replace(DRAFT, revision="reply:new")}
        self.assertEqual(self.client.post("/approve", data={
            "csrf": "test-csrf", "token": token,
        }).status_code, 409)
        self.store.enqueue.assert_not_called()

    def test_selected_followup_only_includes_the_selected_application(self):
        first = replace(APP, status="waiting")
        second = replace(first, id="<second@id>", contact="jobs@other.example")
        self.store.applications.return_value = {app.id: app for app in (first, second)}
        self.sign_in()
        with patch("web_app._originals", return_value={first.id: "First message"}), patch("contextual_drafts.generate_text", return_value="Can we talk?"):
            response, _ = self.preview("follow up")
        self.assertIn(first.contact.encode(), response.data)
        self.assertNotIn(second.contact.encode(), response.data)
        self.assertIn(b'value="0:0" checked', response.data)

    def test_bulk_followups_personalize_same_subject_and_require_selection(self):
        first = replace(APP, status="waiting", next_date="2000-01-01")
        second = replace(first, id="<second@id>", contact="jobs@other.example")
        self.store.applications.return_value = {app.id: app for app in (first, second)}
        self.sign_in()
        with patch("web_app._originals", return_value={first.id: "First email", second.id: "Second email"}), \
                patch("contextual_drafts.generate_text", return_value="Please call me on 12345.") as model, \
                patch("web_app._dispatch_worker", return_value=False), \
                patch.dict("os.environ", {"MAIL_SEND_MODE": ""}):
            response, token = self.preview("follow up with everyone due and ask them to call me on 12345", selected="")
            self.assertEqual(model.call_count, 2)
            self.assertIn("First email", model.call_args_list[0].args[0])
            self.assertIn("Second email", model.call_args_list[1].args[0])
            self.assertIn(b"jobs@other.example", response.data)
            self.assertNotIn(b'value="0:0" checked', response.data)
            self.assertNotIn(b'value="0:1" checked', response.data)
            self.store.enqueue.assert_not_called()
            self.client.post("/approve-followups", data={
                "csrf": "test-csrf", "token": token, "send": "1:0", "text-1": "Edited text",
            })
        command, = self.store.enqueue.call_args.args
        self.assertEqual(
            (command.action, command.revision, command.text), ("send followup", "test:1", "Edited text")
        )
        self.assertEqual(command.application_id, second.id)

    def test_dispatch_requests_existing_worker_workflow(self):
        env = {
            "MAIL_AGENT_GITHUB_REPO": "owner/mail-agent", "MAIL_AGENT_GITHUB_REF": "main",
            "GITHUB_ACTIONS_TOKEN": "fake",
        }
        with patch.dict("os.environ", env, clear=True), patch(
            "web_app.httpx.post", return_value=httpx.Response(204)
        ) as post:
            self.assertTrue(_dispatch_worker())
        self.assertTrue(post.call_args.args[0].endswith("/actions/workflows/mail-agent.yml/dispatches"))
        self.assertEqual(post.call_args.kwargs["json"], {"ref": "main", "inputs": {"check": "approvals"}})

    def test_chat_filters_and_pause_do_not_send(self):
        self.sign_in()
        response, _ = self.preview("Show me all positive responses", selected="")
        self.assertIn("view=positive", response.location)
        response, token = self.preview("I spoke to this recruiter. Stop following up.")
        self.assertTrue(token)
        self.assertIn(b"Hold follow-ups", response.data)
        self.store.enqueue.assert_not_called()

    def test_reply_approval_cannot_switch_to_live_after_test_preview(self):
        self.sign_in()
        with patch.dict("os.environ", {"MAIL_SEND_MODE": "test"}):
            _, token = self.preview("review draft")
        with patch.dict("os.environ", {"MAIL_SEND_MODE": "live"}), patch("web_app._dispatch_worker"):
            self.client.post("/approve", data={"csrf": "test-csrf", "token": token})
        self.assertEqual(self.store.enqueue.call_args.args[0].action, "send reply")


if __name__ == "__main__":
    unittest.main()
