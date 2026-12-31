"""Google Sheets storage for the test worker."""

import json
import re
from dataclasses import dataclass
from datetime import datetime

import gspread

DEFAULT_TRACKER_TAB = "Mail Agent"
TRACKER_HEADERS = (
    "Company", "Role", "Contact", "Message ID", "Applied at", "Status",
    "Follow-ups sent", "Next date", "Notes",
)
EVENT_HEADERS = ("Event", "State", "Timestamp")


@dataclass(frozen=True)
class Application:
    row: int
    company: str
    role: str
    contact: str
    id: str
    sent: datetime
    status: str
    followups: str
    next_date: str


@dataclass(frozen=True)
class Event:
    row: int
    state: str
    time: datetime


def _tab(book, name: str, headers: tuple[str, ...]):
    try:
        tab = book.worksheet(name)
    except gspread.WorksheetNotFound:
        tab = book.add_worksheet(title=name, rows=1000, cols=len(headers))
    first_row = tab.row_values(1)
    if not any(first_row) and not any(any(row) for row in tab.get_all_values()):
        tab.update(range_name="A1", values=[list(headers)], raw=True)
    elif tuple(first_row) != headers:
        raise RuntimeError("A Mail-Agent tab has incompatible headers. Choose a new test tab.")
    return tab


def open_book(credentials: str, sheet_id: str):
    service = gspread.service_account_from_dict(
        json.loads(credentials), scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    service.set_timeout(15)
    return service.open_by_key(sheet_id)


class Tracker:
    def __init__(self, credentials: str, sheet_id: str, tab_name: str):
        self.book = open_book(credentials, sheet_id)
        self.apps = _tab(self.book, tab_name, TRACKER_HEADERS)
        self.log = _tab(self.book, f"{tab_name} Events", EVENT_HEADERS)
        self.events = {}
        for index, row in enumerate(self.log.get_all_values()[1:], start=2):
            if not any(row):
                continue
            key, state, timestamp = row
            if key in self.events:
                raise RuntimeError("Duplicate event IDs in the test events tab.")
            self.events[key] = Event(index, state, datetime.fromisoformat(timestamp))

    def applications(self) -> dict[str, Application]:
        return read_applications(self.apps)

    def add(self, rows: list[list[str]]):
        if rows:
            self.apps.append_rows(rows, value_input_option="RAW", insert_data_option="INSERT_ROWS")

    def stop(self, app: Application, status: str):
        if app.status.strip().casefold() == "waiting":
            self.set_status(app, status)

    def set_status(self, app: Application, status: str):
        self.apps.update(range_name=f"F{app.row}", values=[[status]], raw=True)

    def show_timing(self, app: Application, count: int, due: str):
        if (str(count), due) != (app.followups, app.next_date):
            self.apps.update(range_name=f"G{app.row}:H{app.row}", values=[[str(count), due]], raw=True)

    def record(self, key: str, state: str, stamp: datetime):
        existing = self.events.get(key)
        if existing:
            self.log.update(
                range_name=f"B{existing.row}:C{existing.row}",
                values=[[state, stamp.isoformat()]],
                raw=True,
            )
            index = existing.row
        else:
            result = self.log.append_row(
                [key, state, stamp.isoformat()],
                value_input_option="RAW",
                insert_data_option="INSERT_ROWS",
            )
            match = re.search(r"!A(\d+):C\d+$", result["updates"]["updatedRange"])
            if not match:
                raise RuntimeError("Could not confirm the test event was recorded.")
            index = int(match[1])
        self.events[key] = Event(index, state, stamp)

    def record_manual_followups(self, items: dict[str, datetime]):
        new = [(key, stamp) for key, stamp in items.items() if key not in self.events]
        if not new:
            return
        result = self.log.append_rows(
            [[key, "observed", stamp.isoformat()] for key, stamp in new],
            value_input_option="RAW", insert_data_option="INSERT_ROWS",
        )
        match = re.search(r"!A(\d+):C(\d+)$", result["updates"]["updatedRange"])
        if not match or int(match[2]) - int(match[1]) + 1 != len(new):
            raise RuntimeError("Could not confirm the manual follow-ups were recorded.")
        for row, (key, stamp) in enumerate(new, start=int(match[1])):
            self.events[key] = Event(row, "observed", stamp)


def read_applications(tab) -> dict[str, Application]:
    result = {}
    for index, cells in enumerate(tab.get_all_values()[1:], start=2):
        row = (cells + [""] * len(TRACKER_HEADERS))[:len(TRACKER_HEADERS)]
        company, role, contact, mid, applied, status, count, due, _notes = row
        if not mid:
            continue
        if mid in result:
            raise RuntimeError("Duplicate message IDs in the test tracker.")
        stamp = datetime.fromisoformat(applied)
        if stamp.tzinfo is None:
            raise RuntimeError("An application timestamp in the test tracker has no timezone.")
        result[mid] = Application(index, company, role, contact, mid, stamp, status, count, due)
    return result
