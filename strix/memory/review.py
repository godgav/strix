"""Interactive review shared by named imports and post-scan review."""

from __future__ import annotations

import io
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from strix.core.paths import run_dir_for, run_record_path
from strix.memory.redact import REDACTION_VERSION, redact_text
from strix.report.writer import read_run_record


if TYPE_CHECKING:
    from collections.abc import Callable

_SUMMARY_LIMIT = 2000
_FOLLOW_UP_LIMIT = 1000
_DETAILS = re.compile(
    r"(?im)^[ \t]*(?:"
    r"(?:GET|HEAD|POST|PUT|DELETE|OPTIONS|PATCH|CONNECT|TRACE) \S+ HTTP/\d"
    r"|HTTP/\d[.\d]* \d{3}\b"
    r"|(?:#{1,6}\s*)?(?:evidence|proof of concept|poc|raw (?:target|request|response)|"
    r"original notes)(?:\s*:|\s*$))"
)
_FENCE = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[ \t]*$|\Z)")


class ReviewError(Exception):
    """The review could not safely produce an approval."""


@dataclass(frozen=True)
class ApprovedReview:
    engagement: str
    run_id: str
    summary: str
    follow_up: str
    redaction_version: str


@dataclass(frozen=True)
class _Report:
    run_id: str
    end_time: str
    summary: str
    follow_up: str


def _read_report(run_name: str) -> _Report:
    directory = run_dir_for(run_name)
    if Path(run_name).name != run_name or run_name in {".", ".."}:
        raise ReviewError("Expected a run name.")
    if directory.is_symlink() or run_record_path(directory).is_symlink():
        raise ReviewError("Cannot review a linked run.")
    try:
        record = read_run_record(directory)
        end = record.get("end_time")
        if record.get("status") != "completed" or not isinstance(end, str) or ":" not in end:
            raise ReviewError("Review requires a completed run with an end time.")
        datetime.fromisoformat(end)
        results = record["scan_results"]
        summary = results["executive_summary"]
        follow_up = results["recommendations"]
        run_id = record.get("run_id", run_name)
    except (OSError, RuntimeError, TypeError, KeyError, ValueError):
        raise ReviewError("Cannot read the completed report.") from None
    if not isinstance(summary, str) or not isinstance(follow_up, str):
        raise ReviewError("Invalid report fields.")
    if not isinstance(run_id, str) or not run_id.strip() or not run_id.isprintable():
        raise ReviewError("Invalid run ID.")
    return _Report(run_id, end, summary, follow_up)


def _prepare(text: str) -> str:
    # Even the two allowed fields can contain pasted code or a transcript.
    # Without a reliable boundary, omit everything after a detail heading.
    safe = _FENCE.sub("[code omitted]", redact_text(text))
    if details := _DETAILS.search(safe):
        return safe[: details.start()] + "[details omitted]"
    return safe


def _redact(summary: str, follow_up: str) -> tuple[str, str]:
    try:
        return _prepare(summary), _prepare(follow_up)
    except Exception:  # noqa: BLE001 - never disclose a draft or an exception containing it
        raise ReviewError("Redaction failed. Nothing was approved.") from None


def _line(prompt: str) -> str:
    sys.stdout.write(prompt)
    sys.stdout.flush()
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\r\n")


def _read_replacement(read: Callable[[str], str]) -> str:
    lines: list[str] = []
    sys.stdout.write("Input hidden. Enter replacement text, then a single . on its own line.\n")
    while (line := read("> ")) != ".":
        lines.append(line)
    return "\n".join(lines)


if sys.platform == "win32":
    import getpass

    def _edit() -> str:
        return _read_replacement(getpass.getpass)

else:
    import termios

    def _edit() -> str:
        # Keep echo off for the whole paste. Per-line getpass flushes queued lines.
        try:
            fd = sys.stdin.fileno()
        except io.UnsupportedOperation:
            return _read_replacement(_line)
        saved = termios.tcgetattr(fd)
        hidden = saved.copy()
        hidden[3] = (hidden[3] & ~termios.ECHO) | termios.ECHONL
        try:
            termios.tcsetattr(fd, termios.TCSANOW, hidden)
            return _read_replacement(_line)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)


def _show(label: str, value: str, limit: int) -> None:
    sys.stdout.write(f"{label} ({len(value)}/{limit})\n")
    for line in value.split("\n"):
        sys.stdout.write(f"  | {line}\n")


def review_run(engagement: str, run_name: str) -> ApprovedReview | None:
    """Return only explicitly approved text. Cancel and EOF discard the draft."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ReviewError("Review requires an interactive terminal.")
    if not all(name.strip() and name.isprintable() for name in (engagement, run_name)):
        raise ReviewError("Invalid engagement or run name.")
    report = _read_report(run_name)
    label = run_name if report.run_id == run_name else f"{run_name} ({report.run_id})"
    draft = (report.summary, report.follow_up)
    try:
        while True:
            summary, follow_up = _redact(*draft)
            sys.stdout.write(f"\nEngagement {engagement}   Run {label}\n")
            _show("Summary", summary, _SUMMARY_LIMIT)
            _show("Follow-up", follow_up, _FOLLOW_UP_LIMIT)
            valid = (
                bool(summary.strip())
                and len(summary) <= _SUMMARY_LIMIT
                and len(follow_up) <= _FOLLOW_UP_LIMIT
            )
            if not valid:
                sys.stdout.write("Provide a nonempty summary and edit fields to fit the limits.\n")
            prompt = "Check for secrets. Type summary, follow-up, approve or cancel [cancel] > "
            action = _line(prompt).strip().lower()
            draft = (summary, follow_up)
            if action in ("", "cancel"):
                return None
            if action == "summary":
                draft = (_edit(), follow_up)
            elif action == "follow-up":
                draft = (summary, _edit())
            elif action == "approve" and valid:
                if _read_report(run_name) != report:
                    raise ReviewError("The run changed. Start a new review.")
                checked = _redact(*draft)
                if checked == draft:
                    return ApprovedReview(
                        engagement, report.run_id, summary, follow_up, REDACTION_VERSION
                    )
                draft = checked
    except (EOFError, KeyboardInterrupt):
        return None
