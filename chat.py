"""A single pending suggestion per chat. Only explicit approval can enqueue it."""
import re
import secrets

from flask import abort, flash, redirect, render_template, request, session, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from mail_controls import Command, FOLLOWUP_ACTION, REPLY_STATUSES
from model_client import ModelError, generate_text
from owner_profile import Profile, save_profile

YES = re.compile(r"(?:yes|ok(?:ay)?|send(?: it)?|go ahead|approve)(?:[ ,]+(?:please|send(?: it)?|go ahead))?[.!]?", re.I)


def install_chat(app, controls, login_required, csrf, require_csrf, dispatch, live, followups):
    signer = URLSafeTimedSerializer(app.secret_key, salt="single-chat-proposal")

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        if request.method == "POST":
            require_csrf()
        store = controls()
        current = store.profile
        if request.method == "POST":
            pdf = current.pdf
            upload = request.files.get("resume")
            if request.form.get("remove"):
                pdf = b""
            elif upload and upload.filename:
                pdf = upload.read()
            try:
                save_profile(store.book, store.name, Profile(request.form.get("facts", "").strip(), pdf))
            except ValueError as exc:
                flash(str(exc))
                return redirect(url_for("profile"))
            flash("Profile saved.")
            return redirect(url_for("dashboard"))
        return render_template("profile.html", profile=current, owner="owner", csrf=csrf())

    @app.get("/chat/status/<command_id>")
    @login_required
    def chat_status(command_id):
        item = next((c for c in controls().commands() if c.id == command_id), None)
        if not item:
            abort(404)
        return {"state": item.state, "result": item.result}

    @app.post("/chat")
    @login_required
    def chat():
        require_csrf()
        store = controls()
        message = request.form.get("message", "").strip()
        token = request.form.get("token", "")
        if not 0 < len(message) <= 4000:
            return {"answer": "Enter a message of up to 4,000 characters."}
        try:
            if token:
                proposal = signer.loads(token, max_age=1200)
                if session.get("proposal") != proposal["id"] or proposal["live"] != live():
                    raise ValueError("That preview changed. Open a fresh draft.")
                if request.form.get("edit") != "exact" and message.casefold() in {"no", "skip", "cancel", "later"}:
                    session.pop("proposal", None)
                    return {"answer": "I left that draft unsent.", "skip": proposal["mid"]}
                item = store.applications().get(proposal["mid"])
                if not item or (item.contact, item.role) != (proposal["contact"], proposal["subject"]):
                    raise ValueError("The recipient or subject changed. Review again.")
                if proposal["action"] == FOLLOWUP_ACTION:
                    if item.status != "waiting" or item.followups != proposal["count"]:
                        raise ValueError("The follow-up status changed. Review again.")
                elif proposal["action"] != "hold":
                    draft = store.drafts().get(item.id)
                    if not draft or draft.revision != proposal["revision"] or item.status not in REPLY_STATUSES:
                        raise ValueError("A new reply arrived. Open the latest draft.")
                if YES.fullmatch(message) and request.form.get("edit") != "exact":
                    if store.has_stop(item.id):
                        raise ValueError("A pause is already queued for this conversation.")
                    if proposal["pdf"] and store.profile.fingerprint != proposal["pdf"]:
                        raise ValueError("The approved résumé changed. Preview it again.")
                    command = Command(proposal["id"], proposal["action"], item.id,
                                      proposal["revision"], proposal["text"], "owner")
                    store.enqueue(command)
                    session.pop("proposal", None)
                    started = dispatch()
                    return {"answer": "Approved. The worker was requested." if started else
                            "Approval saved. Worker startup failed. Check Activity for updates.",
                            "command": command.id, "skip": item.id}
                if proposal["action"] == "hold":
                    return {"answer": "Choose OK to pause or Skip to cancel.", "token": token}
                if request.form.get("edit") == "exact":
                    proposal["text"] = message
                else:
                    proposal["text"] = generate_text(
                        "Revise only the following email body according to my instruction. "
                        "Never send anything. Use confirmed facts only. Return just the email body.\n"
                        f"Profile: {store.profile.facts}\nDraft: {proposal['text']}\nInstruction: {message}"
                    ).strip()
            else:
                if YES.fullmatch(message):
                    return {"answer": "Open a draft first so I know exactly what you want to send."}
                item = store.applications().get(request.form.get("mid"))
                if not item:
                    return {"answer": "Select a conversation to continue."}
                report = store.backlog()
                if report and item.id in report.pending_ids:
                    raise ValueError("A newer message is waiting for review. Try after the next scan.")
                pdf = ""
                if re.fullmatch(r"(?:pause|hold|stop following up|don['’]t follow up)[.!]?", message, re.I):
                    action, revision, body = "hold", "", ""
                elif item.status in REPLY_STATUSES:
                    draft = store.drafts().get(item.id)
                    if not draft or not draft.text:
                        raise ValueError("There’s no reply draft for this message yet.")
                    revision, body = draft.revision, draft.text
                    action = "send live reply" if live() and revision.startswith("reply:") else "send reply"
                    if store.profile.requested(draft.summary):
                        pdf = store.profile.fingerprint
                elif item.status == "waiting":
                    action = FOLLOWUP_ACTION
                    revision = ("live:" if live() else "test:") + str(int(item.followups or 0) + 1)
                    body = followups({item.id: item}, item, message)[0]["text"]
                else:
                    raise ValueError("This conversation is paused or closed.")
                proposal = dict(mid=item.id, subject=item.role, contact=item.contact, count=item.followups,
                                action=action, revision=revision, text=body, live=live(), pdf=pdf)
            if proposal["action"] != "hold" and not 0 < len(proposal["text"]) <= 4000:
                raise ValueError("The draft is empty or too long. Try again.")
            proposal["id"] = secrets.token_urlsafe(18)
            if proposal["pdf"]:
                proposal["id"] += ":pdf:" + proposal["pdf"]
            session["proposal"] = proposal["id"]
            return {"token": signer.dumps(proposal), "proposal": proposal}
        except BadData:
            return {"answer": "Preview expired. Reopen the email to review the latest version."}
        except (ValueError, ModelError) as exc:
            return {"answer": str(exc)}

