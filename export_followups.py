import csv
import imaplib
import ssl
import sys
from pathlib import Path

from dotenv import load_dotenv
from contextual_drafts import draft_batch
from gmail_mailbox import Gmail
from mail_backlog import month_backlog
from mail_controls import Controls
from mail_tracker import Tracker
from mail_worker import Settings, Worker, ROOT


def export(path):
    load_dotenv(ROOT / ".env", interpolate=False)
    settings = Settings.from_environment()
    tracker = Tracker(settings.credentials, settings.sheet_id, settings.tab)
    controls = Controls(tracker.book, settings.tab)
    backlog = controls.backlog()
    if not backlog:
        raise ValueError("Run the dashboard scan first.")
    with imaplib.IMAP4_SSL("imap.gmail.com", ssl_context=ssl.create_default_context(), timeout=90) as conn:
        conn.login(settings.sender, settings.password)
        mailbox = Gmail(conn)
        worker = Worker(settings, mailbox, tracker)
        now = worker.now()
        apps = tracker.applications()
        originals = {m.id: m for m in mailbox.scan("sent", worker.since) if m.id}
        for mid, mail in originals.items():
            if mid in apps:
                worker.sent_aliases[mid] = mid
                worker.sent_threads.setdefault(mail.thread_id, set()).add(mid)
        worker.outgoing_ids.update(originals)
        unresolved = {app.id for _, _, matches in worker.pending_replies(apps) for app in matches}
        done = set()
        if path.exists():
            with path.open(encoding="utf-8-sig", newline="") as f:
                done = {r["Original message ID"] for r in csv.DictReader(f)}
        candidates = []
        for app in sorted(apps.values(), key=lambda a: a.sent, reverse=True):
            if app.id in done or app.id not in originals:
                continue
            due = month_backlog({app.id: app}, worker.observed, unresolved, now, 0).due
            if due:
                candidates.append((app, due))
        print(f"{len(candidates)} original emails to review", flush=True)
        with path.open("a", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            if not f.tell():
                writer.writerow(["Original message ID","Original subject","Due addresses","Applied","Review status","Follow-up draft"])
            for index in range(0, len(candidates), 8):
                batch = candidates[index:index+8]
                mails = [originals[app.id] for app, _ in batch]
                bodies = mailbox.sent_texts(mails)
                items = [{"subject":m.subject, "body":body, "sent":app.sent.date().isoformat(), "number":1}
                         for m,body,(app,_) in zip(mails,bodies,batch)]
                usable = [i for i,item in enumerate(items) if item["body"]]
                drafts = dict(zip(usable, draft_batch([items[i] for i in usable]))) if usable else {}
                for i,(app,due) in enumerate(batch):
                    draft = drafts.get(i,"")
                    cells = [app.id, app.role, ", ".join(due), app.sent.date().isoformat(),
                             "Draft ready" if draft else "Review original", draft]
                    writer.writerow(["'" + cell if cell.lstrip().startswith(("=", "+", "-", "@")) else cell
                                     for cell in cells])
                f.flush()
                print(f"Reviewed {index+len(batch)} of {len(candidates)}", flush=True)


if __name__ == "__main__":
    export(Path(sys.argv[1]))
