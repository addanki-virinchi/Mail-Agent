"""Owner-approved facts and PDF, shared by the dashboard and the worker."""
import base64
import hashlib
import re
from dataclasses import dataclass

from mail_tracker import _tab

MAX_PDF = 3 * 1024 * 1024
REQUEST = re.compile(
    r"\b(?:send|share|attach|provide|forward|submit|requests?|upload|need|asking for|asked for)"
    r"\b.{0,90}\b(?:r[eé]sum[eé]|cv)\b", re.I | re.S
)


@dataclass(frozen=True)
class Profile:
    facts: str = ""
    pdf: bytes = b""

    @property
    def fingerprint(self):
        return hashlib.sha256(self.pdf).hexdigest() if self.pdf else ""

    def requested(self, summary):
        return bool(self.pdf and REQUEST.search(summary))


def load_profile(book, name):
    sheet = _tab(book, name + " Profile", ("Field", "Value"))
    values = sheet.get_all_values()[1:]
    if not values:
        return Profile()
    fields = dict(row[:2] for row in values if len(row) == 2)
    chunks = "".join(value for key, value in sorted(fields.items()) if key.startswith("pdf-"))
    profile = Profile(fields.get("facts", ""), base64.b64decode(chunks, validate=True))
    if profile.fingerprint != fields.get("digest", ""):
        raise ValueError("Upload the approved PDF again.")
    return profile


def save_profile(book, name, profile):
    if len(profile.facts) > 4000:
        raise ValueError("Keep your profile under 4,000 characters.")
    if profile.pdf and (len(profile.pdf) > MAX_PDF or not profile.pdf.startswith(b"%PDF-")
                        or b"%%EOF" not in profile.pdf[-2048:]):
        raise ValueError("Choose a valid PDF up to 3 MB.")
    sheet = _tab(book, name + " Profile", ("Field", "Value"))
    encoded = base64.b64encode(profile.pdf).decode("ascii")
    rows = [["facts", profile.facts], ["digest", profile.fingerprint]]
    for offset in range(0, len(encoded), 40000):
        rows.append([f"pdf-{offset:08}", encoded[offset:offset + 40000]])
    rows.extend([["", ""]] * max(0, len(sheet.get_all_values()) - 1 - len(rows)))
    sheet.update(range_name="A2", values=rows, raw=True)

