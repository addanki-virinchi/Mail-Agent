"""Shared Google Sheets queue for user approvals and reply drafts."""

from dataclasses import dataclass
from functools import cached_property
from owner_profile import load_profile

from mail_backlog import BACKLOG_HEADERS, Backlog
from mail_tracker import TRACKER_HEADERS, _tab, read_applications

STOP_ACTIONS = {"hold": "hold", "called": "called", "not a job": "not a job"}
REPLY_STATUSES = {"replied", "interview", "positive"}
FOLLOWUP_ACTION = "send followup"
COMMAND_HEADERS = ("ID", "Action", "Application ID", "Revision", "Text", "Approved by", "State", "Result")
DRAFT_HEADERS = ("Application ID", "Revision", "Summary", "Draft")


@dataclass(frozen=True)
class Draft:
    application_id: str
    revision: str
    summary: str
    text: str


@dataclass(frozen=True)
class Command:
    id: str
    action: str
    application_id: str
    revision: str
    text: str
    owner: str
    state: str = "queued"
    result: str = ""
    row: int = 0


class Controls:
    def __init__(self, book, name: str):
        self.book = book
        self.name = name
        self.apps = _tab(book, name, TRACKER_HEADERS)
        self.draft_tab = _tab(book, f"{name} Drafts", DRAFT_HEADERS)
        self.queue = _tab(book, f"{name} Approvals", COMMAND_HEADERS)
        self.backlog_tab = _tab(book, f"{name} Backlog", BACKLOG_HEADERS)

    @cached_property
    def profile(self):
        return load_profile(self.book, self.name)

    def applications(self):
        return read_applications(self.apps)

    def drafts(self) -> dict[str, Draft]:
        result = {}
        for row in self.draft_tab.get_all_values()[1:]:
            if row and row[0]:
                draft = Draft(*(row + [""] * len(DRAFT_HEADERS))[:len(DRAFT_HEADERS)])
                result[draft.application_id] = draft
        return result

    def save_draft(self, draft: Draft):
        if self.drafts().get(draft.application_id) != draft:
            self.draft_tab.append_row(
                [draft.application_id, draft.revision, draft.summary, draft.text],
                value_input_option="RAW", insert_data_option="INSERT_ROWS",
            )

    def commands(self) -> list[Command]:
        return [
            Command(*(row + [""] * len(COMMAND_HEADERS))[:len(COMMAND_HEADERS)], row=index)
            for index, row in enumerate(self.queue.get_all_values()[1:], start=2)
            if row and row[0]
        ]

    def enqueue(self, *commands: Command):
        existing = {command.id for command in self.commands()}
        rows = [
            [
                command.id, command.action, command.application_id, command.revision,
                command.text, command.owner, command.state, command.result,
            ]
            for command in commands if command.id not in existing
        ]
        if rows:
            self.queue.append_rows(rows, value_input_option="RAW", insert_data_option="INSERT_ROWS")

    def finish(self, command: Command, state: str, result: str):
        self.queue.update(
            range_name=f"G{command.row}:H{command.row}", values=[[state, result]], raw=True
        )

    def has_stop(self, application_id: str) -> bool:
        return any(
            cmd.state == "queued" and cmd.application_id == application_id and cmd.action in STOP_ACTIONS
            for cmd in self.commands()
        )

    def backlog(self) -> Backlog | None:
        rows = self.backlog_tab.get_all_values()[1:]
        return Backlog.from_rows([row for row in rows if row and row[0]])

    def save_backlog(self, report: Backlog):
        rows = report.rows()
        previous = self.backlog_tab.get_all_values()[1:]
        if previous == rows:
            return
        padding = [["", ""]] * max(0, len(previous) - len(rows))
        needed = len(rows) + 1
        if needed > self.backlog_tab.row_count:
            self.backlog_tab.resize(rows=needed)
        self.backlog_tab.update(range_name="A2", values=rows + padding, raw=True)
