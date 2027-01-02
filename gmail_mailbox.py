"""Read Gmail headers via IMAP and send test messages via SMTP."""

import imaplib
import os
import re
import smtplib
import ssl
from dataclasses import dataclass
from datetime import date, datetime
from email import policy
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import getaddresses, parsedate_to_datetime

AGENT_HEADER = "X-Mail-Agent"
HEADER_FIELDS = (
    "MESSAGE-ID FROM TO CC BCC SUBJECT IN-REPLY-TO REFERENCES AUTO-SUBMITTED "
    "CONTENT-TYPE " + AGENT_HEADER
)
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"Set {name} in the GitHub Actions configuration.")
    return value


def configured_address(name: str) -> str:
    value = required_env(name)
    try:
        address = Address(addr_spec=value)
    except (HeaderParseError, ValueError, IndexError):
        raise ValueError(f"{name} must contain one email address.") from None
    if not address.domain:
        raise ValueError(f"{name} must contain one email address.")
    return address.addr_spec


def addresses(message: EmailMessage, *fields: str) -> tuple[str, ...]:
    values = [str(value) for field in fields for value in message.get_all(field, [])]
    return tuple(dict.fromkeys(addr.lower() for _, addr in getaddresses(values) if "@" in addr))


def message_ids(message: EmailMessage, *fields: str) -> set[str]:
    return {
        identifier
        for field in fields
        for value in message.get_all(field, [])
        for identifier in re.findall(r"<[^<>\s]+>", str(value))
    }


@dataclass(frozen=True)
class Mail:
    uid: bytes
    received: datetime
    headers: EmailMessage
    thread_id: str = ""

    @property
    def id(self) -> str:
        ids = message_ids(self.headers, "Message-ID")
        return next(iter(ids)) if len(ids) == 1 else ""

    @property
    def subject(self) -> str:
        return str(self.headers.get("Subject", "")).strip() or "(no subject)"

    @property
    def bounce(self) -> bool:
        return self.headers.get_param("report-type") == "delivery-status"


def _check(response):
    status, data = response
    if status != "OK":
        raise RuntimeError("A Gmail IMAP command failed.")
    return data


class Gmail:
    def __init__(self, connection: imaplib.IMAP4_SSL):
        self.connection = connection
        self.cache: dict[str, dict[bytes, Mail]] = {}
        self.folders = {}
        for line in _check(connection.list()):
            if not isinstance(line, bytes):
                continue
            match = re.fullmatch(rb'\(([^)]*)\) ("[^"]*"|NIL) (.+)', line)
            if match:
                for flag, name in ((b"\\sent", "sent"), (b"\\all", "all")):
                    if flag in match[1].lower().split():
                        self.folders[name] = match[3]
        if set(self.folders) != {"sent", "all"}:
            raise RuntimeError("Expose Gmail Sent and All Mail to IMAP before running the worker.")

    def _select(self, folder: str):
        _check(self.connection.select(self.folders[folder], readonly=True))
        _, values = self.connection.response("UIDVALIDITY")
        if not values or not values[-1]:
            raise RuntimeError("Gmail did not return the mailbox UID validity.")
        return self.cache.setdefault(f"{folder}:{values[-1].decode('ascii')}", {})

    def scan(self, folder: str, since: date) -> list[Mail]:
        cache = self._select(folder)
        imap_date = f"{since.day:02d}-{MONTHS[since.month - 1]}-{since.year}"
        result = _check(self.connection.uid("SEARCH", None, "SINCE", imap_date))
        uids = result[0].split() if result and result[0] else []
        missing = [uid for uid in uids if uid not in cache]
        for start in range(0, len(missing), 100):
            batch = missing[start:start + 100]
            results = _check(self.connection.uid(
                "FETCH", b",".join(batch),
                f"(UID INTERNALDATE X-GM-THRID BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])",
            ))
            for index, item in enumerate(results):
                if not isinstance(item, tuple):
                    continue
                metadata = item[0]
                if index + 1 < len(results) and isinstance(results[index + 1], bytes):
                    metadata += b" " + results[index + 1]
                uid = re.search(rb"\bUID (\d+)", metadata)
                stamp = re.search(rb'\bINTERNALDATE "([^"]+)"', metadata)
                thread = re.search(rb"\bX-GM-THRID (\d+)", metadata)
                if not uid or not stamp:
                    raise RuntimeError("Gmail omitted the UID or date of a message.")
                received = parsedate_to_datetime(stamp[1].decode("ascii"))
                if received.tzinfo is None:
                    raise RuntimeError("Gmail omitted the timezone of a message.")
                headers = BytesParser(policy=policy.default).parsebytes(item[1], headersonly=True)
                cache[uid[1]] = Mail(uid[1], received, headers, thread[1].decode("ascii") if thread else "")
            if any(uid not in cache for uid in batch):
                raise RuntimeError("Gmail did not return all requested message headers.")
        return [cache[uid] for uid in uids]

    def sent_texts(self, mails):
        from contextual_drafts import original_text

        cache = self._select("sent")
        if any(cache.get(mail.uid) is not mail for mail in mails):
            raise RuntimeError("The sent folder changed during drafting.")
        results = _check(self.connection.uid(
            "FETCH", b",".join(mail.uid for mail in mails), "(UID BODY.PEEK[]<0.98304>)"
        ))
        bodies = {}
        for item in results:
            if isinstance(item, tuple):
                uid = re.search(rb"\bUID (\d+)", item[0])
                if uid:
                    message = BytesParser(policy=policy.default).parsebytes(item[1])
                    bodies[uid[1]] = original_text(message)
        return [bodies[mail.uid] for mail in mails]

    def body(self, mail: Mail) -> EmailMessage:
        cache = self._select("all")
        if cache.get(mail.uid) is not mail:
            raise RuntimeError("The Gmail mailbox changed during the run.")
        parts = _check(self.connection.uid("FETCH", mail.uid, "(BODY.PEEK[])"))
        for part in parts:
            if isinstance(part, tuple):
                return BytesParser(policy=policy.default).parsebytes(part[1])
        raise RuntimeError("Gmail did not return a matched message.")

    def original(self, mid: str) -> str:
        """Fetch only the original sent message selected in the dashboard."""
        from contextual_drafts import original_text

        if not re.fullmatch(r'<[^<>"\\\s]+>', mid) or not mid.isascii():
            raise ValueError("This message has an unsupported ID. Review it in Gmail.")
        self._select("sent")
        result = _check(self.connection.uid("SEARCH", None, "HEADER", "Message-ID", f'"{mid}"'))
        for uid in result[0].split():
            for part in _check(self.connection.uid("FETCH", uid, "(BODY.PEEK[]<0.98304>)")):
                if isinstance(part, tuple):
                    message = BytesParser(policy=policy.default).parsebytes(part[1])
                    if message_ids(message, "Message-ID") == {mid}:
                        return original_text(message)
        raise ValueError("The original email is unavailable in Sent.")


def send_test_email(sender: str, password: str, recipient: str, subject: str, body: str, *, pdf=None):
    """The test recipient is the only SMTP recipient and the only To header."""
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message[AGENT_HEADER] = "test"
    message.set_content(body)
    if pdf:
        message.add_attachment(pdf, maintype="application", subtype="pdf", filename="Resume.pdf")
    _deliver(sender, password, message, [recipient])


def reply_subject(subject: str) -> str:
    subject = " ".join(subject.split())
    return subject if subject.casefold().startswith("re:") else f"Re: {subject}"


def send_followup(sender: str, password: str, recipients: list[str], subject: str, parent_id: str, body: str, *, pdf=None):
    """A real reply in the original thread. No agent header, so the next scan counts it as a follow-up."""
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message["Subject"] = reply_subject(subject)
    message["In-Reply-To"] = parent_id
    message["References"] = parent_id
    message.set_content(body)
    if pdf:
        message.add_attachment(pdf, maintype="application", subtype="pdf", filename="Resume.pdf")
    _deliver(sender, password, message, recipients)


def _deliver(sender: str, password: str, message: EmailMessage, recipients: list[str]):
    with smtplib.SMTP_SSL(
        "smtp.gmail.com", 465, timeout=30, context=ssl.create_default_context()
    ) as smtp:
        smtp.login(sender, password)
        refused = smtp.send_message(message, sender, recipients)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)
