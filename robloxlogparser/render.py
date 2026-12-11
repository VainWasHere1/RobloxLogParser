"""Human-friendly terminal rendering for parsed Roblox logs."""

from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime, timezone
from typing import Iterable, Sequence

from .parser import Entry, Session

RESET = "\033[0m"
DIM = "\033[2m"
BOLD = "\033[1m"

LEVEL_COLOR = {
    "TRACE": "\033[38;5;245m",
    "DEBUG": "\033[38;5;110m",
    "INFO": "\033[38;5;39m",
    "WARN": "\033[38;5;214m",
    "ERROR": "\033[38;5;203m",
    "FATAL": "\033[48;5;52m\033[38;5;231m",
}
LEVEL_LABEL = {
    "TRACE": "trace",
    "DEBUG": "debug",
    "INFO": "info ",
    "WARN": "WARN ",
    "ERROR": "ERROR",
    "FATAL": "FATAL",
}
CHANNEL_COLOR = "\033[38;5;108m"
SCRIPT_COLOR = "\033[38;5;141m"
TIME_COLOR = "\033[38;5;244m"
HEAD_COLOR = "\033[38;5;81m"

# Channels and patterns that are pure engine bookkeeping. Hidden unless --all.
NOISE_CHANNELS = {
    "AppMemUsageStatus",
    "ClientMemStatus",
    "CrashpadHandlerLog",
    "DataModelPatchConfigurer",
    "DesignFoundationsCore",
    "DynamicFastVariableReloader",
    "LocalStorageHandler",
    "LogWin32BTId",
    "PerformanceControlIXP",
    "SessionL2ValidationHelper",
    "SurfaceController",
    "TombstoneCache",
    "WndProcessCheck",
}
NOISE_PREFIXES = (
    "Client // ",
    "LoadClientSettings",
    "Wrote UpdateController cache",
    "FLog::DebugDurationLogging",
)


def _can_encode(sample: str) -> bool:
    """True when the current stdout can represent *sample*."""
    encoding = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        sample.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


UNICODE_OK = _can_encode("─…→·")
RULE = "─" if UNICODE_OK else "-"
ELLIPSIS = "…" if UNICODE_OK else "..."
ARROW = "→" if UNICODE_OK else "->"
DOT = "·" if UNICODE_OK else "|"


def supports_color(force: bool | None = None) -> bool:
    if force is not None:
        return force
    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if os.name == "nt":
        try:  # enable ANSI sequences on the Windows console
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint32()
            if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                kernel32.SetConsoleMode(handle, mode.value | 0x0004)
        except Exception:
            return False
    return True


class Painter:
    """Wraps text in ANSI colors, or not."""

    def __init__(self, enabled: bool):
        self.enabled = enabled

    def __call__(self, text: str, *codes: str) -> str:
        if not self.enabled or not codes:
            return text
        return "".join(codes) + text + RESET


def term_width(default: int = 120) -> int:
    try:
        return max(60, shutil.get_terminal_size((default, 25)).columns)
    except Exception:
        return default


def is_noise(entry: Entry) -> bool:
    if entry.rank >= 3:  # never hide warnings or worse
        return False
    if entry.channel_short in NOISE_CHANNELS:
        return True
    message = entry.message
    return any(message.startswith(prefix) for prefix in NOISE_PREFIXES)


def fmt_time(
    value: datetime | None,
    utc: bool = False,
    with_date: bool = False,
    millis: bool = True,
) -> str:
    if value is None:
        return "--:--:--.---" if millis else "--:--:--"
    moment = value if utc else value.astimezone()
    pattern = "%Y-%m-%d %H:%M:%S" if with_date else "%H:%M:%S"
    text = moment.strftime(pattern)
    if millis:
        text += f".{moment.microsecond // 1000:03d}"
    return text


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def fmt_bytes(value: float | None) -> str:
    if not value:
        return "-"
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(value)
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def _ellipsize(text: str, room: int, tail: int = 30) -> str:
    """Shorten *text* to *room*, keeping the end as well as the start.

    Roblox puts the useful part of a failure (the reason) at the end of a long
    line, so a plain head-truncation makes distinct problems look identical.
    """
    if len(text) <= room:
        return text
    budget = room - len(ELLIPSIS)
    head = budget - tail
    if head < 12:  # too narrow to keep both ends
        return text[:budget] + ELLIPSIS
    return text[:head] + ELLIPSIS + text[-tail:]


def _wrap(text: str, width: int) -> list[str]:
    """Break *text* into chunks of at most *width* characters.

    Chunks come back unindented; callers add their own hanging indent, so a
    long path or URL cannot squeeze later lines into a narrow column.
    """
    width = max(20, width)
    out: list[str] = []
    for block in text.split("\n"):
        block = block.replace("\t", "    ")
        if not block:
            out.append("")
            continue
        while len(block) > width:
            cut = block.rfind(" ", 0, width + 1)
            if cut <= 0 or cut < width // 2:
                cut = width  # no sensible break: hard-cut long tokens
            out.append(block[:cut].rstrip())
            block = block[cut:].lstrip()
        out.append(block)
    return out


def render_entry(
    entry: Entry,
    paint: Painter,
    *,
    width: int,
    utc: bool = False,
    wrap: bool = True,
    show_thread: bool = False,
    show_continuation: bool = True,
    channel_width: int = 20,
) -> str:
    time_text = paint(fmt_time(entry.timestamp, utc), TIME_COLOR)
    level = LEVEL_LABEL.get(entry.severity, entry.severity[:5].ljust(5))
    level_text = paint(level, LEVEL_COLOR.get(entry.severity, ""))
    channel = entry.channel_short or "-"
    if len(channel) > channel_width:
        channel = channel[: channel_width - len(ELLIPSIS)] + ELLIPSIS
    channel_text = paint(
        channel.ljust(channel_width), SCRIPT_COLOR if entry.is_script else CHANNEL_COLOR
    )
    prefix_parts = [time_text, level_text]
    plain_len = 12 + 1 + 5 + 1 + channel_width + 1
    if show_thread:
        prefix_parts.append(paint(entry.thread.rjust(4), DIM))
        plain_len += 5
    prefix_parts.append(channel_text)
    prefix = " ".join(prefix_parts)

    message = entry.message if not show_continuation else entry.text
    body_width = max(20, width - plain_len)
    if wrap:
        lines = _wrap(message, body_width)
    else:
        lines = [message.split("\n")[0][:body_width]]
        if len(message.split("\n")) > 1 and show_continuation:
            lines[0] += paint(" " + ELLIPSIS, DIM)
    head, *rest = lines
    pad = " " * plain_len
    out = [f"{prefix} {head}"]
    for line in rest:
        out.append(line if line.startswith(pad) else pad + line)
    return "\n".join(out)


def render_entries(
    entries: Sequence[Entry],
    paint: Painter,
    *,
    width: int | None = None,
    utc: bool = False,
    wrap: bool = True,
    show_thread: bool = False,
    show_continuation: bool = True,
) -> str:
    width = width or term_width()
    return "\n".join(
        render_entry(
            entry,
            paint,
            width=width,
            utc=utc,
            wrap=wrap,
            show_thread=show_thread,
            show_continuation=show_continuation,
        )
        for entry in entries
    )


def heading(text: str, paint: Painter) -> str:
    return paint(text, BOLD, HEAD_COLOR)


def render_summary(session: Session, paint: Painter, *, utc: bool = False) -> str:
    width = term_width()
    lines: list[str] = []
    lines.append(heading(f"  {session.path.name}", paint))
    lines.append(paint("  " + RULE * min(width - 4, len(session.path.name) + 2), DIM))

    def row(label: str, value: str) -> None:
        if value:
            lines.append(f"  {paint(label.ljust(14), DIM)} {value}")

    kind = session.kind
    row("file", f"{kind} log {DOT} {fmt_bytes(session.path.stat().st_size if session.path.exists() else 0)}")
    row("client", session.version)
    started = session.start_time
    row("started", fmt_time(started, utc, with_date=True) + ("" if utc else " (local)"))
    row("duration", fmt_duration(session.duration))
    who = session.display_name or session.user_name or ""
    if who:
        if session.user_name and session.display_name and session.user_name != session.display_name:
            who = f"{session.display_name} (@{session.user_name})"
        elif session.user_name:
            who = f"@{session.user_name}"
    if session.user_id:
        who = f"{who} {DOT} id {session.user_id}" if who else f"id {session.user_id}"
    row("player", who)
    hardware = session.gpu
    if session.vram_mb:
        hardware = f"{hardware} {DOT} {session.vram_mb} MB VRAM" if hardware else f"{session.vram_mb} MB VRAM"
    if session.ram_mb:
        hardware = f"{hardware} {DOT} {session.ram_mb} MB RAM"
    row("gpu", hardware)
    row("cpu", session.cpu)
    row("window", session.resolution)
    row("peak memory", fmt_bytes(session.peak_memory_bytes))
    row(
        "messages",
        f"{len(session.entries)} lines {DOT} "
        + paint(f"{session.error_count} errors", LEVEL_COLOR["ERROR"])
        + " " + DOT + " "
        + paint(f"{session.warn_count} warnings", LEVEL_COLOR["WARN"]),
    )
    if session.session_history:
        row("fsm history", session.session_history)
    if not session.torn_down and session.kind != "CrashHandler":
        lines.append(
            "  "
            + paint(
                "no clean shutdown in this log (crash, kill, or still running)",
                LEVEL_COLOR["WARN"],
            )
        )

    if session.joins:
        lines.append("")
        lines.append(heading(f"  Experiences joined ({len(session.joins)})", paint))
        for n, join in enumerate(session.joins, start=1):
            when = fmt_time(join.joined_at, utc)
            lines.append(
                f"  {paint(f'{n}.', BOLD)} {paint(when, TIME_COLOR)}  place "
                f"{paint(join.place_id or '?', BOLD)}   {fmt_duration(join.duration)}"
                + (f"  ({join.leave_reason})" if join.leave_reason else "")
            )
            detail = []
            if join.server_ip:
                detail.append(f"server {join.server_ip}" + (f":{join.port}" if join.port else ""))
            if join.udmux_ip:
                detail.append(f"udmux {join.udmux_ip}")
            if join.join_time:
                detail.append(f"join {join.join_time:.2f}s")
            if join.referral:
                detail.append(f"via {join.referral}")
            if detail:
                lines.append("     " + paint((" " + DOT + " ").join(detail), DIM))
            ids = []
            if join.universe_id:
                ids.append(f"universe {join.universe_id}")
            if join.job_id:
                ids.append(f"job {join.job_id}")
            if ids:
                lines.append("     " + paint((" " + DOT + " ").join(ids), DIM))
            if join.place_id:
                lines.append("     " + paint(join.place_url, DIM))

    problems = session.problems("WARN")
    if problems:
        groups = session.rollup(problems)
        lines.append("")
        lines.append(heading(f"  Problems ({len(problems)} lines, {len(groups)} distinct)", paint))
        for group in groups[:12]:
            entry: Entry = group["example"]
            level = paint(
                LEVEL_LABEL.get(group["severity"], group["severity"]),
                LEVEL_COLOR.get(group["severity"], ""),
            )
            count = f"x{group['count']}" if group["count"] > 1 else "  "
            channel = paint(group["channel"][:18].ljust(18), SCRIPT_COLOR if entry.is_script else CHANNEL_COLOR)
            body = _ellipsize(entry.message.split("\n")[0], max(30, width - 36))
            lines.append(f"  {level} {paint(count.rjust(5), DIM)} {channel} {body}")
        if len(groups) > 12:
            lines.append(paint(f"       {ELLIPSIS} {len(groups) - 12} more (rlp errors)", DIM))
        if session.benign_warn_count:
            lines.append(
                paint(
                    f"       + {session.benign_warn_count} routine startup warnings "
                    "(rlp errors -b)",
                    DIM,
                )
            )
    else:
        lines.append("")
        note = "no warnings or errors"
        if session.benign_warn_count:
            note += f" beyond {session.benign_warn_count} routine startup warnings"
        lines.append("  " + paint(note, LEVEL_COLOR["INFO"]))
    return "\n".join(lines)


def render_list(sessions: Iterable[tuple[int, Session]], paint: Painter, *, utc: bool = False) -> str:
    width = term_width()
    header = (
        f"  {'#':>3}  {'started':<19} {'duration':>11}  {'kind':<13} {'client':<16} "
        f"{'err':>4} {'warn':>5}  places"
    )
    lines = [paint(header, BOLD, HEAD_COLOR), paint("  " + RULE * (width - 4), DIM)]
    for index, session in sessions:
        places = ", ".join(dict.fromkeys(j.place_id for j in session.joins if j.place_id)) or "-"
        if len(places) > max(16, width - 86):
            places = places[: max(16, width - 86) - len(ELLIPSIS)] + ELLIPSIS
        errors = session.error_count
        warns = session.warn_count
        error_text = paint(str(errors).rjust(4), LEVEL_COLOR["ERROR"] if errors else DIM)
        warn_text = paint(str(warns).rjust(5), LEVEL_COLOR["WARN"] if warns else DIM)
        started = fmt_time(
            session.start_time or session.file_start, utc, with_date=True, millis=False
        )
        lines.append(
            f"  {index:>3}  {paint(started.ljust(19), TIME_COLOR)} "
            f"{fmt_duration(session.duration):>11}  "
            f"{session.kind:<13} {session.version:<16} {error_text} {warn_text}  {paint(places, DIM)}"
        )
    return "\n".join(lines)


def render_rollup(
    session: Session,
    paint: Painter,
    *,
    min_level: str = "WARN",
    limit: int = 0,
    utc: bool = False,
    include_benign: bool = False,
) -> str:
    entries = session.problems(min_level, include_benign=include_benign)
    groups = session.rollup(entries)
    total_groups = len(groups)
    if limit:
        groups = groups[:limit]
    width = term_width()
    shown = f", showing {len(groups)}" if len(groups) < total_groups else ""
    lines = [
        heading(
            f"  {len(entries)} lines at {min_level}+ in {session.path.name} "
            f"({total_groups} distinct{shown})",
            paint,
        ),
        paint("  " + RULE * (width - 4), DIM),
    ]
    for group in groups:
        entry: Entry = group["example"]
        level = paint(LEVEL_LABEL.get(group["severity"], group["severity"]), LEVEL_COLOR.get(group["severity"], ""))
        times = fmt_time(group["first"], utc)
        if group["count"] > 1 and group["last"] != group["first"]:
            times += " " + ARROW + " " + fmt_time(group["last"], utc)
        lines.append("")
        lines.append(
            f"  {level} {paint('x' + str(group['count']), BOLD)}  "
            f"{paint(group['channel'], SCRIPT_COLOR if entry.is_script else CHANNEL_COLOR)}  "
            f"{paint(times, TIME_COLOR)}"
        )
        for line in _wrap(entry.message, width - 8):
            lines.append("      " + line)
    return "\n".join(lines)
