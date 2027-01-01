"""Month-to-date report for contacts awaiting a first real follow-up."""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256

from gmail_mailbox import Mail, addresses, message_ids
from mail_tracker import Application, Event

BACKLOG_HEADERS = ("Item", "Value")
DAILY_EMAIL_LIMIT = 400
FOLLOWUP_SUBJECT = re.compile(r"^(?:(?:re\s*:|follow[- ]?up\s*(?::|on\b))\s*)+", re.IGNORECASE)


def hash_id(value: str) -> str:
    return sha256(value.encode("utf-8", errors="replace")).hexdigest()


def business_days_after(day: date, count: int) -> date:
    while count:
        day += timedelta(days=1)
        if day.weekday() < 5:
            count -= 1
    return day


def subject_key(subject: str) -> str:
    return " ".join(FOLLOWUP_SUBJECT.sub("", subject).casefold().split())


def contact_addresses(app: Application) -> set[str]:
    return {part.strip().casefold() for part in app.contact.split(",") if "@" in part}


def manual_followup_root(
    mail: Mail,
    earlier: dict[str, Application],
    aliases: dict[str, str],
    threads: dict[str, set[str]],
) -> Application | None:
    recipients = set(addresses(mail.headers, "To", "Cc", "Bcc"))
    for field in ("In-Reply-To", "References"):
        roots = {aliases[ref] for ref in message_ids(mail.headers, field) if ref in aliases}
        candidates = [earlier[key] for key in roots if recipients.intersection(contact_addresses(earlier[key]))]
        if candidates:
            return max(candidates, key=lambda app: (app.sent, app.id))
    roots = threads.get(mail.thread_id, set()) if mail.thread_id else set()
    candidates = [
        earlier[key] for key in roots if recipients.intersection(contact_addresses(earlier[key]))
    ]
    if len(candidates) == 1:
        return candidates[0]
    if FOLLOWUP_SUBJECT.match(mail.subject):
        subject = subject_key(mail.subject)
        matches = [
            app for app in earlier.values()
            if subject_key(app.role) == subject and recipients.intersection(contact_addresses(app))
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def manual_events(events: dict[str, Event]) -> dict[str, list[tuple[datetime, set[str]]]]:
    result = {}
    for key, event in events.items():
        if not key.startswith("manual:") or event.state != "observed":
            continue
        _, application, _, contacts = key.split(":", 3)
        result.setdefault(application, []).append((event.time, set(contacts.split(","))))
    return result


@dataclass(frozen=True)
class Backlog:
    start: date
    today: date
    due: tuple[str, ...]
    waiting: tuple[str, ...]
    unresolved: int
    emails_used: int
    refreshed: str = ""
    pending_ids: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        return len(self.due) + len(self.waiting)

    @property
    def emails_remaining(self) -> int:
        return max(0, DAILY_EMAIL_LIMIT - self.emails_used)

    def rows(self):
        return [
            ["start", self.start.isoformat()],
            ["today", self.today.isoformat()],
            ["unresolved", str(self.unresolved)],
            ["emails_used", str(self.emails_used)],
            *([["refreshed", self.refreshed]] if self.refreshed else []),
            *[["pending", mid] for mid in self.pending_ids],
            *[["due", address] for address in self.due],
            *[["waiting", address] for address in self.waiting],
        ]

    @classmethod
    def from_rows(cls, rows):
        if not rows:
            return None
        values = dict(rows)
        return cls(
            date.fromisoformat(values["start"]), date.fromisoformat(values["today"]),
            tuple(value for kind, value in rows if kind == "due"),
            tuple(value for kind, value in rows if kind == "waiting"),
            int(values["unresolved"]), int(values["emails_used"]),
            values.get("refreshed", ""), tuple(value for kind, value in rows if kind == "pending"),
        )


def month_backlog(
    applications: dict[str, Application],
    observed: dict[str, list[tuple[datetime, set[str]]]],
    unresolved: set[str],
    now: datetime,
    emails_used: int,
    start_date: date | None = None,
) -> Backlog:
    today = now.date()
    start = start_date or today.replace(day=1)
    due, waiting = set(), set()
    month_unresolved = 0
    for app in applications.values():
        applied = app.sent.astimezone(now.tzinfo).date()
        status = app.status.strip().casefold()
        if not start <= applied <= today:
            continue
        if status == "needs review" or (app.id in unresolved and status in {"waiting", "follow-ups complete"}):
            month_unresolved += 1
            continue
        if status not in {"waiting", "follow-ups complete"}:
            continue
        sent_to = set().union(*(recipients for _, recipients in observed.get(hash_id(app.id), [])))
        missing = {contact for contact in contact_addresses(app) if hash_id(contact) not in sent_to}
        if business_days_after(applied, 2) <= today:
            due.update(missing)
        else:
            waiting.update(missing)
    return Backlog(start, today, tuple(sorted(due)), tuple(sorted(waiting - due)), month_unresolved,
                   emails_used, now.isoformat(timespec="minutes"), tuple(sorted(unresolved)))
