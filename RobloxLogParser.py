#!/usr/bin/env python3
"""Roblox Log Parser - a single-file viewer for Roblox client logs.

Run it:         python RobloxLogParser.py
Build an exe:   pyinstaller --onefile --windowed --name RobloxLogParser RobloxLogParser.py

Everything is in this one file and uses nothing but the Python standard
library, so PyInstaller has nothing extra to bundle.

Optional arguments:
    --dir <folder>   read logs from somewhere other than Roblox's own folder
    --tab <name>     open on overview or log (bypass opens its own window)
    --selftest       build the window, exercise it, exit (used for testing)
    --no-admin       start without asking Windows for administrator
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator

import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

APP_NAME = "Roblox Log Parser"
VERSION = "2.0.0"

# =====================================================================
# Parsing
# =====================================================================

LEVELS = ("TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")
LEVEL_RANK = {name: i for i, name in enumerate(LEVELS)}

_SEVERITY_ALIASES = {
    "trace": "TRACE",
    "verbose": "TRACE",
    "debug": "DEBUG",
    "info": "INFO",
    "warn": "WARN",
    "warning": "WARN",
    "error": "ERROR",
    "fatal": "FATAL",
}

# 2026-12-07T23:26:33.102Z,0.102954,3e68,6,Warning [FLog::Output] message
LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d+Z),"
    r"(?P<uptime>-?[\d.]+),"
    r"(?P<thread>[0-9A-Fa-f]+),"
    r"(?P<flags>\d+)"
    r"(?:,(?P<severity>[A-Za-z]+))?"
    r"(?:[ \t]+\[(?P<channel>[^\]]*)\])?"
    r"[ \t]?(?P<message>.*)$"
)

# 0.749.0.7491426_20261207T232633Z_Player_0B3B8_last.log
FILENAME_RE = re.compile(
    r"^(?P<version>[\d.]+)_(?P<stamp>\d{8}T\d{6}Z)_(?P<kind>[A-Za-z]+)_(?P<id>[0-9A-Fa-f]+)"
    r"(?P<suffix>_[^.]*)?\.log$"
)

# Channels that log routine startup chatter at Warning level. Their warnings
# stay in the line view but are kept out of the problem list, where they would
# drown out anything real.
BENIGN_WARN_CHANNELS = {
    "AppRemoteCheckStarterModule",
    "DataModelStarterModule",
    "FlagFetchingStarterModule",
    "RobloxStarter",
    "RobloxStarterNetworkStarterModule",
    "Systray",
    "UpdateController",
}

# Pure engine bookkeeping, hidden unless "Show engine noise" is ticked.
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


def default_log_dir() -> Path:
    """The Roblox client log folder for the current user."""
    override = os.environ.get("RLP_LOG_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "Roblox" / "logs"
    return Path.home() / "AppData" / "Local" / "Roblox" / "logs"


def _parse_ts(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


@dataclass
class Entry:
    """One log record: a timestamped line plus any continuation lines."""

    index: int
    line_no: int
    raw: str
    timestamp: datetime | None = None
    uptime: float | None = None
    thread: str = ""
    channel: str = ""
    severity: str = "TRACE"
    explicit_severity: bool = False
    message: str = ""
    continuation: list[str] = field(default_factory=list)

    @property
    def channel_short(self) -> str:
        """Channel without its FLog:: / DFLog:: prefix."""
        return self.channel.split("::")[-1] if self.channel else ""

    @property
    def rank(self) -> int:
        return LEVEL_RANK.get(self.severity, 0)

    @property
    def is_script(self) -> bool:
        """True for messages printed by the experience's own Lua scripts."""
        return self.channel_short.startswith("Creator")

    @property
    def text(self) -> str:
        """Message plus continuation lines."""
        if not self.continuation:
            return self.message
        return "\n".join([self.message, *self.continuation])

    @property
    def one_line(self) -> str:
        """Message squashed onto a single line, for table display."""
        text = self.text.replace("\t", " ")
        return " ".join(text.split())


def is_benign_warning(entry: Entry) -> bool:
    return entry.severity == "WARN" and entry.channel_short in BENIGN_WARN_CHANNELS


def is_noise(entry: Entry) -> bool:
    if entry.rank >= LEVEL_RANK["WARN"]:
        return False  # never hide warnings or worse
    if entry.channel_short in NOISE_CHANNELS:
        return True
    return any(entry.message.startswith(prefix) for prefix in NOISE_PREFIXES)


def _severity_for(explicit: str | None, channel: str) -> tuple[str, bool]:
    if explicit:
        mapped = _SEVERITY_ALIASES.get(explicit.lower())
        if mapped:
            return mapped, True
    short = channel.split("::")[-1]
    if short.endswith("Error"):
        return "ERROR", False
    if short.endswith("Warning"):
        return "WARN", False
    return "TRACE", False


def parse_lines(lines: Iterable[str]) -> Iterator[Entry]:
    """Turn raw log lines into Entry records.

    Lines that do not start with a timestamp belong to the record before them;
    Roblox embeds JSON blobs and command lines that way.
    """
    current: Entry | None = None
    index = 0
    for line_no, raw in enumerate(lines, start=1):
        raw = raw.rstrip("\r\n")
        match = LINE_RE.match(raw)
        if match is None:
            if current is not None:
                current.continuation.append(raw)
                continue
            if not raw.strip():
                continue
            # A header line before the first timestamped record.
            channel = ""
            message = raw
            head = re.match(r"^\[(?P<channel>[^\]]*)\][ \t]?(?P<message>.*)$", raw)
            if head:
                channel = head.group("channel")
                message = head.group("message")
            index += 1
            current = Entry(
                index=index, line_no=line_no, raw=raw, channel=channel, message=message
            )
            yield current
            continue

        index += 1
        channel = match.group("channel") or ""
        severity, explicit = _severity_for(match.group("severity"), channel)
        message = match.group("message") or ""
        if match.group("severity") and not explicit:
            # Not a severity word after all: put it back on the message.
            message = f"{match.group('severity')} {message}".strip()
        try:
            uptime = float(match.group("uptime"))
        except (TypeError, ValueError):
            uptime = None
        current = Entry(
            index=index,
            line_no=line_no,
            raw=raw,
            timestamp=_parse_ts(match.group("ts")),
            uptime=uptime,
            thread=match.group("thread") or "",
            channel=channel,
            severity=severity,
            explicit_severity=explicit,
            message=message,
        )
        yield current


@dataclass
class GameJoin:
    """One experience the client connected to during a session."""

    joined_at: datetime | None = None
    uptime: float | None = None
    place_id: str = ""
    job_id: str = ""
    server_ip: str = ""
    udmux_ip: str = ""
    port: str = ""
    universe_id: str = ""
    user_id: str = ""
    join_time: float | None = None
    referral: str = ""
    left_at: datetime | None = None
    leave_reason: str = ""

    @property
    def duration(self) -> float | None:
        if self.joined_at and self.left_at:
            return (self.left_at - self.joined_at).total_seconds()
        return None

    @property
    def place_url(self) -> str:
        return f"https://www.roblox.com/games/{self.place_id}" if self.place_id else ""


_RE_JOINING = re.compile(r"^! Joining game '(?P<job>[^']+)' place (?P<place>\d+) at (?P<ip>[\d.]+)")
_RE_JOIN_REPORT = re.compile(r"Report game_join_loadtime:\s*(?P<body>.*)$")
_RE_UDMUX = re.compile(
    r"UDMUX Address = (?P<udmux>[\d.]+), Port = (?P<uport>\d+)"
    r"(?:\s*\|\s*RCC Server Address = (?P<rcc>[\d.]+), Port = (?P<rport>\d+))?"
)
_RE_GPU = re.compile(r"D3D11 Adapter: (?P<name>[^\n]+?)\s*$")
_RE_GPU_MEM = re.compile(r"D3D11 Adapter: Vendor \w+ Device \w+ VRAM (?P<vram>\d+) RAM (?P<ram>\d+)")
_RE_RES = re.compile(r"SceneManager: resizing main targets to (?P<w>\d+)x(?P<h>\d+)")
_RE_UA = re.compile(r"userAgent: Roblox/\w+/(?P<version>[\d.]+)")
_RE_USERNAME = re.compile(r'"UserName"(?:%3a|:)"(?P<name>[^"]+)"')
_RE_DISPLAYNAME = re.compile(r'"DisplayName"(?:%3a|:)"(?P<name>[^"]+)"')
_RE_MEM = re.compile(r"^(?P<bytes>\d+(?:\.\d+)?)$")
_RE_CPU = re.compile(r"annotation=CPUMake=(?P<cpu>[^\n]+?)(?:\s+--annotation|$)")
_RE_SESSION_HISTORY = re.compile(r"Session history: (?P<hist>\S+)")


def _kv_pairs(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for chunk in body.split(","):
        if ":" not in chunk:
            continue
        key, _, value = chunk.partition(":")
        key = key.strip().lower()
        if key:
            out[key] = value.strip()
    return out


class Session:
    """A single Roblox log file, parsed."""

    def __init__(self, path: Path, entries: list[Entry]):
        self.path = Path(path)
        self.entries = entries
        self.version = ""
        self.kind = "Other"
        self.file_id = ""
        self.file_start: datetime | None = None
        self.user_id = ""
        self.user_name = ""
        self.display_name = ""
        self.gpu = ""
        self.vram_mb: int | None = None
        self.ram_mb: int | None = None
        self.cpu = ""
        self.resolution = ""
        self.session_history = ""
        self.peak_memory_bytes: float | None = None
        self.joins: list[GameJoin] = []
        self.counts: dict[str, int] = {level: 0 for level in LEVELS}
        self.channels: dict[str, int] = {}
        self.torn_down = False
        self._read_filename()
        self._extract()

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> "Session":
        path = Path(path)
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            entries = list(parse_lines(handle))
        return cls(path, entries)

    @classmethod
    def from_text(cls, text: str, path: str = "<memory>") -> "Session":
        return cls(Path(path), list(parse_lines(text.splitlines())))

    def _read_filename(self) -> None:
        match = FILENAME_RE.match(self.path.name)
        if not match:
            return
        self.version = match.group("version")
        self.file_id = match.group("id")
        suffix = match.group("suffix") or ""
        kind = match.group("kind")
        if "crashhandler" in suffix.lower():
            kind = "CrashHandler"
        self.kind = kind
        try:
            self.file_start = datetime.strptime(match.group("stamp"), "%Y%m%dT%H%M%SZ").replace(
                tzinfo=timezone.utc
            )
        except ValueError:
            self.file_start = None

    def _extract(self) -> None:
        pending_report: dict[str, str] = {}
        for entry in self.entries:
            self.counts[entry.severity] = self.counts.get(entry.severity, 0) + 1
            if entry.channel:
                self.channels[entry.channel] = self.channels.get(entry.channel, 0) + 1

            text = entry.text
            short = entry.channel_short

            if short == "AppMemUsageStatus":
                mem = _RE_MEM.match(entry.message.strip())
                if mem:
                    value = float(mem.group("bytes"))
                    if self.peak_memory_bytes is None or value > self.peak_memory_bytes:
                        self.peak_memory_bytes = value

            if "game_join_loadtime" in text:
                report = _RE_JOIN_REPORT.search(text)
                if report:
                    pending_report = _kv_pairs(report.group("body"))
                    self.user_id = self.user_id or pending_report.get("userid", "")
                    continue

            joining = _RE_JOINING.match(entry.message)
            if joining:
                join = GameJoin(
                    joined_at=entry.timestamp,
                    uptime=entry.uptime,
                    job_id=joining.group("job"),
                    place_id=joining.group("place"),
                    server_ip=joining.group("ip"),
                    universe_id=pending_report.get("universeid", ""),
                    user_id=pending_report.get("userid", ""),
                    referral=pending_report.get("referral_page", ""),
                )
                try:
                    join.join_time = float(pending_report.get("join_time", ""))
                except ValueError:
                    join.join_time = None
                if self.joins and self.joins[-1].left_at is None:
                    self.joins[-1].left_at = entry.timestamp
                    self.joins[-1].leave_reason = self.joins[-1].leave_reason or "switched server"
                self.joins.append(join)
                pending_report = {}
                continue

            if self.joins:
                udmux = _RE_UDMUX.search(text)
                if udmux:
                    join = self.joins[-1]
                    join.udmux_ip = udmux.group("udmux")
                    join.port = udmux.group("uport")
                    if udmux.group("rcc") and not join.server_ip:
                        join.server_ip = udmux.group("rcc")
                    continue
                if short == "SessionTransitionFSM" and entry.message.startswith("Teleported"):
                    join = self.joins[-1]
                    if join.left_at is None:
                        join.left_at = entry.timestamp
                        join.leave_reason = "teleported"
                    continue
                if "shutDown: (stage:" in entry.message:
                    join = self.joins[-1]
                    if join.left_at is None:
                        join.left_at = entry.timestamp
                        join.leave_reason = "left experience"
                    continue

            if short == "SessionTransitionFSM":
                history = _RE_SESSION_HISTORY.search(entry.message)
                if history:
                    self.session_history = history.group("hist")
                if entry.message.startswith("Tearing down"):
                    self.torn_down = True

            if not self.gpu:
                gpu_mem = _RE_GPU_MEM.search(entry.message)
                if gpu_mem:
                    self.vram_mb = int(gpu_mem.group("vram"))
                    self.ram_mb = int(gpu_mem.group("ram"))
                elif short == "Graphics":
                    gpu = _RE_GPU.search(entry.message)
                    if gpu and "Vendor" not in gpu.group("name"):
                        self.gpu = gpu.group("name").strip()
            elif self.vram_mb is None:
                gpu_mem = _RE_GPU_MEM.search(entry.message)
                if gpu_mem:
                    self.vram_mb = int(gpu_mem.group("vram"))
                    self.ram_mb = int(gpu_mem.group("ram"))

            res = _RE_RES.search(entry.message)
            if res:
                self.resolution = f"{res.group('w')}x{res.group('h')}"

            if not self.version:
                agent = _RE_UA.search(entry.message)
                if agent:
                    self.version = agent.group("version")

            if not self.cpu:
                cpu = _RE_CPU.search(text)
                if cpu:
                    self.cpu = cpu.group("cpu").strip()

            if not self.user_name:
                name = _RE_USERNAME.search(text)
                if name:
                    self.user_name = name.group("name")
            if not self.display_name:
                shown = _RE_DISPLAYNAME.search(text)
                if shown:
                    self.display_name = shown.group("name")

        if self.joins and self.joins[-1].left_at is None and self.end_time:
            self.joins[-1].left_at = self.end_time
            self.joins[-1].leave_reason = (
                "session ended" if self.torn_down else "still open / crashed"
            )

    @property
    def start_time(self) -> datetime | None:
        for entry in self.entries:
            if entry.timestamp:
                return entry.timestamp
        return self.file_start

    @property
    def end_time(self) -> datetime | None:
        for entry in reversed(self.entries):
            if entry.timestamp:
                return entry.timestamp
        return None

    @property
    def duration(self) -> float | None:
        start, end = self.start_time, self.end_time
        if start and end:
            return (end - start).total_seconds()
        for entry in reversed(self.entries):
            if entry.uptime is not None:
                return entry.uptime
        return None

    @property
    def error_count(self) -> int:
        return self.counts.get("ERROR", 0) + self.counts.get("FATAL", 0)

    @property
    def warn_count(self) -> int:
        return self.counts.get("WARN", 0)

    @property
    def benign_warn_count(self) -> int:
        return sum(1 for e in self.entries if is_benign_warning(e))

    @property
    def player_label(self) -> str:
        if self.user_name and self.display_name and self.user_name != self.display_name:
            return f"{self.display_name} (@{self.user_name})"
        if self.user_name:
            return f"@{self.user_name}"
        return self.display_name or ""

    def problems(self, min_level: str = "WARN", *, include_benign: bool = False) -> list[Entry]:
        """Warnings and errors worth a human's attention."""
        want = LEVEL_RANK.get(min_level, 0)
        entries = [e for e in self.entries if e.rank >= want]
        if include_benign:
            return entries
        return [e for e in entries if not is_benign_warning(e)]

    def rollup(self, entries: Iterable[Entry]) -> list[dict]:
        """Group similar messages so repeated spam collapses into one row."""
        groups: dict[tuple[str, str], dict] = {}
        for entry in entries:
            key = (entry.severity, signature(entry.message))
            group = groups.get(key)
            if group is None:
                groups[key] = {
                    "severity": entry.severity,
                    "channel": entry.channel_short,
                    "count": 1,
                    "first": entry.timestamp,
                    "last": entry.timestamp,
                    "example": entry,
                }
            else:
                group["count"] += 1
                group["last"] = entry.timestamp or group["last"]
        return sorted(
            groups.values(), key=lambda g: (-LEVEL_RANK.get(g["severity"], 0), -g["count"])
        )


_SIG_SUBS = (
    (re.compile(r"https?://\S+"), "<url>"),
    (re.compile(r"rbxassetid://\d+"), "rbxassetid://<id>"),
    (
        re.compile(
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
        ),
        "<guid>",
    ),
    (re.compile(r"0x[0-9a-fA-F]+"), "<ptr>"),
    # No \b here: Roblox writes values glued to units, e.g. "time:1889.9ms".
    (re.compile(r"\d+\.\d+"), "<f>"),
    (re.compile(r"\d+"), "<n>"),
)


def signature(message: str) -> str:
    """Normalize a message so near-identical lines share one signature."""
    text = message
    for pattern, replacement in _SIG_SUBS:
        text = pattern.sub(replacement, text)
    return text.strip()[:400]


def find_logs(
    directory: str | os.PathLike[str] | None = None, *, include_crash_handler: bool = True
) -> list[Path]:
    """Roblox log files in *directory*, newest first."""
    base = Path(directory) if directory else default_log_dir()
    if not base.is_dir():
        return []
    files = [p for p in base.glob("*.log") if p.is_file()]
    if not include_crash_handler:
        files = [p for p in files if "crashhandler" not in p.name.lower()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files


# =====================================================================
# Formatting helpers
# =====================================================================


def fmt_time(value: datetime | None, with_date: bool = False, millis: bool = True) -> str:
    if value is None:
        return ""
    moment = value.astimezone()
    text = moment.strftime("%Y-%m-%d %H:%M:%S" if with_date else "%H:%M:%S")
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
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def fmt_bytes(value: float | None) -> str:
    if not value:
        return "-"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# =====================================================================
# USN journal (NTFS change journal) - the Bypass Check
# =====================================================================
#
# Windows records every change to every file on an NTFS volume in the USN
# journal. For a PC check that makes it the place to see whether an executable
# was overwritten, truncated, deleted or renamed - and whether the journal
# itself was wiped to hide that. Reading it needs raw volume access, so this
# whole section is administrator-only and Windows-only.

USN_REASONS = (
    (0x00000001, "DATA_OVERWRITE"),
    (0x00000002, "DATA_EXTEND"),
    (0x00000004, "DATA_TRUNCATION"),
    (0x00000010, "NAMED_DATA_OVERWRITE"),
    (0x00000020, "NAMED_DATA_EXTEND"),
    (0x00000040, "NAMED_DATA_TRUNCATION"),
    (0x00000100, "FILE_CREATE"),
    (0x00000200, "FILE_DELETE"),
    (0x00000400, "EA_CHANGE"),
    (0x00000800, "SECURITY_CHANGE"),
    (0x00001000, "RENAME_OLD_NAME"),
    (0x00002000, "RENAME_NEW_NAME"),
    (0x00004000, "INDEXABLE_CHANGE"),
    (0x00008000, "BASIC_INFO_CHANGE"),
    (0x00010000, "HARD_LINK_CHANGE"),
    (0x00020000, "COMPRESSION_CHANGE"),
    (0x00040000, "ENCRYPTION_CHANGE"),
    (0x00080000, "OBJECT_ID_CHANGE"),
    (0x00100000, "REPARSE_POINT_CHANGE"),
    (0x00200000, "STREAM_CHANGE"),
    (0x00400000, "TRANSACTED_CHANGE"),
    (0x00800000, "INTEGRITY_CHANGE"),
    (0x80000000, "CLOSE"),
)

# Reasons that matter on an executable: its bytes changed, or it vanished or
# was renamed. CLOSE and BASIC_INFO_CHANGE ride along with everything, so they
# are never interesting on their own.
REASON_CONTENT = 0x00000001 | 0x00000002 | 0x00000004  # overwrite, extend, truncate
REASON_NAMED = 0x00000010 | 0x00000020 | 0x00000040  # same, on an alternate stream
REASON_GONE = 0x00000200  # FILE_DELETE
REASON_RENAME = 0x00001000 | 0x00002000
REASON_SUSPECT = REASON_CONTENT | REASON_NAMED | REASON_GONE | REASON_RENAME

FSCTL_QUERY_USN_JOURNAL = 0x000900F4
FSCTL_READ_USN_JOURNAL = 0x000900BB
GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = -1
ERROR_ACCESS_DENIED = 5
ERROR_HANDLE_EOF = 38
ERROR_JOURNAL_NOT_ACTIVE = 1179
ERROR_JOURNAL_DELETE_IN_PROGRESS = 1178
ERROR_JOURNAL_ENTRY_DELETED = 1181


def reason_names(reason: int) -> list[str]:
    """Human-readable names for a USN reason bitmask, CLOSE left off."""
    return [name for bit, name in USN_REASONS if reason & bit and name != "CLOSE"]


def hide_own_console() -> bool:
    """Hide the console window if this process created one of its own.

    Double-clicking a .py runs it through python.exe, which opens a console
    behind the window. A console that belongs to another process - the
    terminal you launched from - is left alone.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        user32 = ctypes.windll.user32
        kernel32.GetConsoleWindow.restype = wintypes.HWND
        console = kernel32.GetConsoleWindow()
        if not console:
            return False  # already windowed, e.g. the built exe
        owner = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(console, ctypes.byref(owner))
        if owner.value != kernel32.GetCurrentProcessId():
            return False  # someone else's terminal
        user32.ShowWindow(console, 0)  # SW_HIDE
        return True
    except Exception:
        return False


def is_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin(extra: Iterable[str] = ()) -> bool:
    """Ask Windows to restart this program elevated. True if the prompt was accepted.

    *extra* is appended to the arguments this process was given. The startup
    path passes --no-admin so the elevated copy can never ask again, however
    Windows reports its own privileges.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes

        args = [*sys.argv[1:], *extra]
        if getattr(sys, "frozen", False):
            program = sys.executable
            params = " ".join(f'"{a}"' for a in args)
        else:
            # python.exe would put a console behind the elevated window;
            # pythonw.exe next to it runs the same interpreter without one.
            program = sys.executable
            quiet = Path(program).with_name("pythonw.exe")
            if quiet.exists():
                program = str(quiet)
            params = " ".join(f'"{a}"' for a in [os.path.abspath(sys.argv[0]), *args])
        result = ctypes.windll.shell32.ShellExecuteW(None, "runas", program, params, None, 1)
        return int(result) > 32
    except Exception:
        return False


# Set when elevation was offered at launch and turned down, so the UI can say
# so up front instead of discovering it when the Bypass Check is pressed.
ELEVATION_DECLINED = False


def ensure_admin() -> str:
    """Restart elevated at launch, before any window exists.

    Reading the USN journal needs administrator, so that is settled the moment
    the program is started - one UAC prompt, at the click that launched it -
    rather than in the middle of a session when the Bypass Check is pressed.
    Returns "already", "relaunched" (the caller should exit and let the
    elevated copy take over) or "declined".
    """
    global ELEVATION_DECLINED
    if os.name != "nt" or is_admin():
        return "already"
    if relaunch_as_admin(["--no-admin"]):
        return "relaunched"
    ELEVATION_DECLINED = True
    return "declined"


def ntfs_volumes() -> list[str]:
    """Drive letters on this machine formatted NTFS, e.g. ['C:', 'D:']."""
    if os.name != "nt":
        return []
    import ctypes

    kernel32 = ctypes.windll.kernel32
    out: list[str] = []
    mask = kernel32.GetLogicalDrives()
    for i in range(26):
        if not mask & (1 << i):
            continue
        letter = f"{chr(ord('A') + i)}:"
        if kernel32.GetDriveTypeW(f"{letter}\\") != 3:  # DRIVE_FIXED
            continue
        name = ctypes.create_unicode_buffer(261)
        fs = ctypes.create_unicode_buffer(261)
        ok = kernel32.GetVolumeInformationW(
            f"{letter}\\", name, 261, None, None, None, fs, 261
        )
        if ok and fs.value.upper() == "NTFS":
            out.append(letter)
    return out


@dataclass
class UsnRecord:
    """One change the file system recorded."""

    usn: int
    timestamp: datetime | None
    reason: int
    attributes: int
    name: str
    file_ref: int
    parent_ref: int

    @property
    def is_directory(self) -> bool:
        return bool(self.attributes & 0x10)

    @property
    def reasons(self) -> list[str]:
        return reason_names(self.reason)

    @property
    def suspect(self) -> bool:
        return bool(self.reason & REASON_SUSPECT)


class UsnError(RuntimeError):
    """Raised when the journal cannot be read, with a human-readable reason."""

    def __init__(self, message: str, *, needs_admin: bool = False):
        super().__init__(message)
        self.needs_admin = needs_admin


def _filetime_to_dt(value: int) -> datetime | None:
    """Windows FILETIME (100ns ticks since 1601) to an aware datetime."""
    if value <= 0:
        return None
    try:
        return datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=value // 10)
    except (OverflowError, ValueError):
        return None


def _kernel32():
    """kernel32 with argument types declared.

    Without these, ctypes defaults to C int and a 64-bit HANDLE overflows on
    the way back in.
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.DeviceIoControl.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _open_volume(volume: str):
    import ctypes

    kernel32 = _kernel32()
    handle = kernel32.CreateFileW(
        f"\\\\.\\{volume}",
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    invalid = ctypes.c_void_p(INVALID_HANDLE_VALUE).value
    if handle is None or handle == invalid:
        code = ctypes.GetLastError()
        if code == ERROR_ACCESS_DENIED:
            raise UsnError(
                "Reading the USN journal needs administrator rights.", needs_admin=True
            )
        raise UsnError(f"Could not open {volume} (Windows error {code}).")
    return handle


def query_journal(volume: str = "C:") -> dict:
    """Facts about the volume's journal: id, range, size."""
    if os.name != "nt":
        raise UsnError("The USN journal only exists on Windows.")
    import ctypes
    from ctypes import wintypes

    kernel32 = _kernel32()
    handle = _open_volume(volume)
    try:
        buffer = ctypes.create_string_buffer(80)
        returned = wintypes.DWORD(0)
        ok = kernel32.DeviceIoControl(
            handle,
            FSCTL_QUERY_USN_JOURNAL,
            None,
            0,
            buffer,
            ctypes.sizeof(buffer),
            ctypes.byref(returned),
            None,
        )
        if not ok:
            code = ctypes.GetLastError()
            if code in (ERROR_JOURNAL_NOT_ACTIVE, ERROR_JOURNAL_DELETE_IN_PROGRESS):
                raise UsnError(
                    f"{volume} has no active USN journal - it is disabled or was just deleted."
                )
            raise UsnError(f"Could not query the journal on {volume} (Windows error {code}).")
        import struct

        (journal_id, first_usn, next_usn, lowest_valid, max_usn, max_size, delta) = struct.unpack(
            "<QQQQQQQ", buffer.raw[:56]
        )
        return {
            "volume": volume,
            "journal_id": journal_id,
            "first_usn": first_usn,
            "next_usn": next_usn,
            "lowest_valid_usn": lowest_valid,
            "max_usn": max_usn,
            "max_size": max_size,
            "allocation_delta": delta,
        }
    finally:
        kernel32.CloseHandle(handle)


def read_journal(
    volume: str = "C:",
    *,
    name_filter=None,
    progress=None,
    should_stop=None,
    limit: int = 0,
) -> list[UsnRecord]:
    """Walk the whole journal, keeping records whose file name passes *name_filter*.

    *name_filter* takes a lowercase file name and returns True to keep it.
    *progress* is called with (records_read, position_fraction) now and then so
    a UI can show movement; *should_stop* lets the caller cancel.
    """
    if os.name != "nt":
        raise UsnError("The USN journal only exists on Windows.")
    import ctypes
    import struct
    from ctypes import wintypes

    kernel32 = _kernel32()
    info = query_journal(volume)
    handle = _open_volume(volume)
    kept: list[UsnRecord] = []
    scanned = 0
    try:
        start = info["lowest_valid_usn"] or info["first_usn"]
        span = max(1, info["next_usn"] - start)
        buffer_size = 1 << 20  # 1 MB at a time
        buffer = ctypes.create_string_buffer(buffer_size)
        returned = wintypes.DWORD(0)
        next_usn = start
        while True:
            if should_stop is not None and should_stop():
                break
            # READ_USN_JOURNAL_DATA_V0: StartUsn, ReasonMask, ReturnOnlyOnClose,
            # Timeout, BytesToWaitFor, UsnJournalID
            # READ_USN_JOURNAL_DATA_V0 is 40 bytes with no padding.
            packed = struct.pack("<QIIQQQ", next_usn, 0xFFFFFFFF, 0, 0, 0, info["journal_id"])
            request = ctypes.create_string_buffer(packed, len(packed))
            ok = kernel32.DeviceIoControl(
                handle,
                FSCTL_READ_USN_JOURNAL,
                request,
                len(packed),
                buffer,
                buffer_size,
                ctypes.byref(returned),
                None,
            )
            if not ok:
                code = ctypes.GetLastError()
                if code in (ERROR_HANDLE_EOF, ERROR_JOURNAL_ENTRY_DELETED):
                    break
                raise UsnError(f"Reading the journal failed (Windows error {code}).")
            if returned.value <= 8:
                break
            data = buffer.raw[: returned.value]
            next_usn, batch = parse_usn_buffer(data)
            scanned += len(batch)
            for record in batch:
                if name_filter is None or name_filter(record.name.lower()):
                    kept.append(record)
                    if limit and len(kept) >= limit:
                        return kept
            if progress is not None:
                done = min(1.0, max(0.0, (next_usn - start) / span))
                progress(scanned, done)
            if next_usn >= info["next_usn"]:
                break
    finally:
        kernel32.CloseHandle(handle)
    return kept


def parse_usn_buffer(data: bytes) -> tuple[int, list[UsnRecord]]:
    """Split a FSCTL_READ_USN_JOURNAL buffer into records.

    The buffer is the next USN as a 64-bit int, then packed USN_RECORD_V2 or
    V3 structures. V3 carries 128-bit file ids, which shifts every field after
    them, so the version is checked per record rather than assumed.
    """
    import struct

    if len(data) < 8:
        return 0, []
    next_usn = struct.unpack("<Q", data[:8])[0]
    records: list[UsnRecord] = []
    offset = 8
    while offset + 8 <= len(data):
        length, major, _minor = struct.unpack("<IHH", data[offset : offset + 8])
        if length < 8 or offset + length > len(data):
            break
        record = data[offset : offset + length]
        try:
            if major == 2:
                (
                    file_ref, parent_ref, usn, stamp, reason, _src, _sec, attrs, name_len, name_off
                ) = struct.unpack("<QQQqIIIIHH", record[8:60])
            elif major == 3:
                # 128-bit file ids; the low half identifies the file well enough here.
                file_ref = struct.unpack("<Q", record[8:16])[0]
                parent_ref = struct.unpack("<Q", record[24:32])[0]
                (usn, stamp, reason, _src, _sec, attrs, name_len, name_off) = struct.unpack(
                    "<QqIIIIHH", record[40:76]
                )
            else:
                offset += length
                continue
            name = record[name_off : name_off + name_len].decode("utf-16-le", "replace")
        except (struct.error, UnicodeDecodeError):
            offset += length
            continue
        records.append(
            UsnRecord(
                usn=usn,
                timestamp=_filetime_to_dt(stamp),
                reason=reason,
                attributes=attrs,
                name=name,
                file_ref=file_ref,
                parent_ref=parent_ref,
            )
        )
        offset += length
    return next_usn, records


@dataclass
class Finding:
    """One thing the Bypass Check wants to tell you about."""

    level: str  # "ALERT", "WARN", "OK"
    title: str
    detail: str


def analyze_journal(info: dict, records: list[UsnRecord], targets: list[str]) -> list[Finding]:
    """Turn journal facts and matching records into plain-language findings."""
    findings: list[Finding] = []
    now = datetime.now(timezone.utc)

    stamps = [r.timestamp for r in records if r.timestamp]
    oldest = min(stamps) if stamps else None

    # A journal that only goes back a little way is the classic sign of one
    # that was deleted and recreated to erase history.
    if oldest is not None:
        hours = (now - oldest).total_seconds() / 3600
        if hours < 24:
            findings.append(
                Finding(
                    "ALERT",
                    "Journal history is very short",
                    f"The oldest matching record is only {hours:.1f} hours old. A journal that "
                    "was deleted and recreated looks exactly like this.",
                )
            )
        elif hours < 72:
            findings.append(
                Finding(
                    "WARN",
                    "Journal history is short",
                    f"History reaches back {hours / 24:.1f} days. Normal on a fresh install, "
                    "worth a second look otherwise.",
                )
            )
    if info.get("first_usn", 0) == 0 and info.get("next_usn", 0) > 0:
        findings.append(
            Finding(
                "WARN",
                "Journal starts at USN 0",
                "The journal was recreated at some point rather than running continuously.",
            )
        )
    max_size = info.get("max_size", 0)
    if max_size and max_size < 8 * 1024 * 1024:
        findings.append(
            Finding(
                "WARN",
                "Journal is unusually small",
                f"Maximum size is {fmt_bytes(max_size)}, so history is overwritten quickly. "
                "Windows normally allocates far more.",
            )
        )

    # Per-executable verdicts.
    by_name: dict[str, list[UsnRecord]] = {}
    for record in records:
        by_name.setdefault(record.name.lower(), []).append(record)

    for target in targets:
        hits = by_name.get(target.lower(), [])
        if not hits:
            continue
        deleted = [r for r in hits if r.reason & REASON_GONE]
        renamed = [r for r in hits if r.reason & REASON_RENAME]
        content = [r for r in hits if r.reason & REASON_CONTENT]
        truncated = [r for r in hits if r.reason & 0x00000004]
        streams = [r for r in hits if r.reason & REASON_NAMED]

        if deleted:
            when = max(r.timestamp for r in deleted if r.timestamp) if any(
                r.timestamp for r in deleted
            ) else None
            findings.append(
                Finding(
                    "ALERT",
                    f"{target} was deleted",
                    f"{len(deleted)} delete record(s)"
                    + (f", most recently {fmt_time(when, with_date=True)}" if when else "")
                    + ".",
                )
            )
        if truncated:
            findings.append(
                Finding(
                    "ALERT",
                    f"{target} was truncated",
                    f"{len(truncated)} DATA_TRUNCATION record(s): the file was cut shorter, "
                    "which is how contents get wiped in place.",
                )
            )
        if renamed:
            findings.append(
                Finding(
                    "WARN",
                    f"{target} was renamed",
                    f"{len(renamed)} rename record(s). Renaming is a common way to move a file "
                    "out of the way of a check.",
                )
            )
        if streams:
            findings.append(
                Finding(
                    "WARN",
                    f"{target} has alternate data stream changes",
                    f"{len(streams)} record(s) touching a named stream rather than the file body.",
                )
            )
        if content and not truncated:
            when = max((r.timestamp for r in content if r.timestamp), default=None)
            findings.append(
                Finding(
                    "WARN",
                    f"{target} contents changed",
                    f"{len(content)} write record(s)"
                    + (f", most recently {fmt_time(when, with_date=True)}" if when else "")
                    + ". Normal for an update, suspicious if nothing updated.",
                )
            )

    findings.extend(_log_findings(records))

    if not findings:
        findings.append(
            Finding(
                "OK",
                "Nothing stood out",
                "No deletions, truncations or renames on the executables checked, and the "
                "journal's history looks continuous.",
            )
        )
    return findings


# What every USN reason means for a file that Roblox only ever appends to.
# JournalTrace lists all of them and classifies none; this keeps the full
# list but carries a level with each, so the check can still say pass or
# fail. (bit, level, what happened, what it means.)
LOG_REASON_VERDICTS: tuple[tuple[int, str, str, str], ...] = (
    (0x00000004, "ALERT", "were shortened",
     "Roblox only ever appends to a log, so something cut data out of one."),
    (0x00000200, "ALERT", "were deleted",
     "Normal if old logs were cleared out, suspicious if it covers the session being checked."),
    (0x00001000, "ALERT", "were renamed away",
     "The log no longer answers to the name it was written under."),
    (0x00000001, "ALERT", "were written over in place",
     "An overwrite with no matching extend is a file being saved over, not Roblox writing to it."),
    (0x00008000, "WARN", "had their timestamps or attributes changed",
     "Backdating a log you have just edited looks exactly like this."),
    (0x00000800, "WARN", "had their permissions changed",
     "Denying write access is one way to stop a log recording what happens next."),
    (0x00002000, "WARN", "had something renamed into their name",
     "A file put in place of a log, or an editor saving through a temporary file."),
    (0x00200000, "WARN", "gained or lost a named stream",
     "Data parked in an alternate stream does not show in the file's own contents."),
    (0x00000010, "WARN", "had an alternate stream overwritten", "Changes beside the file body."),
    (0x00000020, "WARN", "had an alternate stream extended", "Changes beside the file body."),
    (0x00000040, "WARN", "had an alternate stream shortened", "Changes beside the file body."),
    (0x00100000, "WARN", "became reparse points",
     "A junction or symlink in place of a log sends reads somewhere else entirely."),
    (0x00010000, "WARN", "had a hard link added or removed",
     "A second name for the same data, which survives the first being deleted."),
    (0x00040000, "WARN", "had their encryption changed", "An encrypted log cannot be read back."),
    (0x00000400, "WARN", "had their extended attributes changed", "Metadata beside the file body."),
    (0x00080000, "WARN", "had their object id changed", "The file's tracking id was replaced."),
    (0x00000002, "OK", "were appended to", "This is how Roblox writes a log."),
    (0x00000100, "OK", "were created", "Every session creates its log."),
    (0x00004000, "OK", "had their indexing attribute changed", "A search-indexing flag, not content."),
    (0x00020000, "OK", "had their compression changed", "Windows compacting cold files."),
    (0x00400000, "OK", "were changed inside a transaction", "Transactional NTFS bookkeeping."),
    (0x00800000, "OK", "had their integrity setting changed", "ReFS-style integrity streams."),
    (0x80000000, "OK", "were closed", "The handle was released - every write ends with one."),
)

_REASON_NAME = dict(USN_REASONS)


def _log_findings(records: list[UsnRecord]) -> list[Finding]:
    """One verdict per USN reason that actually appeared on a Roblox log."""
    logs = [r for r in records if is_roblox_log_name(r.name)]
    if not logs:
        return []

    def names(hits: list[UsnRecord]) -> str:
        unique = sorted({r.name for r in hits})
        return ", ".join(unique[:3]) + (f" and {len(unique) - 3} more" if len(unique) > 3 else "")

    def when(hits: list[UsnRecord]) -> str:
        stamps = [r.timestamp for r in hits if r.timestamp]
        return f", most recently {fmt_time(max(stamps), with_date=True)}" if stamps else ""

    findings: list[Finding] = []
    for bit, level, happened, meaning in LOG_REASON_VERDICTS:
        hits = [r for r in logs if r.reason & bit]
        if not hits:
            continue
        # An overwrite alongside an extend is Roblox finishing a partial
        # block. Only a bare overwrite is a rewrite, so the level turns on
        # that rather than on the flag being present at all.
        if bit == 0x00000001 and all(r.reason & 0x00000002 for r in hits):
            level = "OK"
            meaning = "Each one came with an extend, so this is Roblox finishing a partial block."
        findings.append(
            Finding(
                level,
                f"Session logs {happened} ({_REASON_NAME[bit]})",
                f"{len(hits)} record(s) on {names(hits)}{when(hits)}. {meaning}",
            )
        )
    rank = {"ALERT": 0, "WARN": 1, "OK": 2}
    findings.sort(key=lambda f: rank[f.level])
    return findings


# Executables worth checking by default on a Roblox machine.
DEFAULT_TARGETS = (
    "RobloxPlayerBeta.exe",
    "RobloxPlayerLauncher.exe",
    "RobloxPlayerInstaller.exe",
    "RobloxCrashHandler.exe",
    "Bloxstrap.exe",
    "RobloxStudioBeta.exe",
)

_RE_EXE = re.compile(r"([A-Za-z0-9_.+\-]+\.exe)", re.IGNORECASE)

# A Roblox log file name: version, UTC stamp, then the process and its id -
# e.g. 0.748.0.7481526_20261120T021825Z_Player_8D350_last.log. Distinctive
# enough that nothing else on the volume collides with it, which matters
# because the journal reports names without their folder.
_RE_LOGFILE = re.compile(r"^\d+(?:\.\d+)+_\d{8}t\d{6}z_.+\.(?:log|txt)$")


def is_roblox_log_name(name: str) -> bool:
    """Is that file name (lowercased) one of Roblox's own session logs?"""
    return bool(_RE_LOGFILE.match(name.lower()))


def executables_in(session: Session | None) -> list[str]:
    """Executable names the log itself mentions, newest-looking first."""
    if session is None:
        return []
    seen: dict[str, None] = {}
    for entry in session.entries:
        for match in _RE_EXE.finditer(entry.text):
            seen.setdefault(match.group(1), None)
    return list(seen)


# =====================================================================
# Theme
# =====================================================================

# detect.ac's structure - its surface ladder, line colours and radius scale -
# with the accent moved from its signal green to blue. The blue is detect.ac's
# own --info, so it is still a colour from that palette rather than an
# unrelated one, and the near-black ground is tinted to match it.
BG = "#0a0b0d"            # --bg, tinted blue
BG_ALT = "#101316"        # --surface, the chrome strips
PANEL = "#101316"         # --surface, cards
PANEL_ALT = "#151a1e"     # --surface-raised
SUNK = "#0d0f11"          # --surface-sunk, inputs and troughs
HOVER = "#1a1f24"         # --surface-hover
LINE = "#1e2328"          # --line
LINE_STRONG = "#2c3238"   # --line-strong
# The accent at low alpha, blended onto BG, so a selection reads without tk
# needing real transparency.
SELECT = "#153453"
FG = "#e6e9eb"            # --text
MUTED = "#a3a9ad"         # --text-secondary
FAINT = "#6f767a"         # --text-muted
ACCENT = "#47a6f5"        # --info, promoted to the accent
ACCENT_SOFT = "#6fbcfc"   # hover
ACCENT_PRESS = "#2a86d9"  # press
INK = "#04121f"           # what sits on top of the accent
SCRIPT = "#9db8ff"        # game scripts, kept clear of the accent blue
OK_GREEN = "#23ee75"      # pass, the only green left in the UI
DANGER = "#f4525c"        # --danger
# Caution keeps its own colour so it never blends into the blue chrome.
CAUTION = "#f0a92e"       # --warn

LEVEL_FG = {
    "TRACE": "#5a6063",
    "DEBUG": "#8a9095",
    "INFO": "#c7cdd2",
    "WARN": "#f0a92e",
    "ERROR": "#f4525c",
    "FATAL": "#ff8a92",
}

# detect.ac's radius scale (--r-sm/md/lg). Its corners are tighter than a
# typical dark dashboard's; 12px rounds read as the wrong product.
R_SM = 5
R_MD = 7
R_LG = 10

LEVEL_FILTERS = (
    ("Everything", "TRACE"),
    ("Info and up", "INFO"),
    ("Warnings and up", "WARN"),
    ("Errors only", "ERROR"),
)


def round_rect(canvas: tk.Canvas, x1, y1, x2, y2, radius, **kwargs):
    """A rounded rectangle, the shape detect.ac builds its panels from."""
    radius = min(radius, abs(x2 - x1) / 2, abs(y2 - y1) / 2)
    points = [
        x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
        x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class RoundPanel(tk.Frame):
    """A rounded surface sized by its parent, for panels that hold a table.

    Card grows to fit what is put in it; this is the other way round - the
    parent decides the size and the content is inset far enough that its own
    square corners stay clear of the rounded ones.
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        radius: int = R_LG,
        fill: str = PANEL,
        outline: str = LINE,
        background: str = BG,
        inset: int = 8,
        width: int = 320,
        height: int = 240,
    ):
        super().__init__(parent, background=background)
        self._radius = radius
        self._fill = fill
        self._outline = outline
        self._inset = inset
        self.canvas = tk.Canvas(
            self, background=background, highlightthickness=0, borderwidth=0,
            width=width, height=height,
        )
        self.canvas.pack(fill="both", expand=True)
        self._shape = round_rect(
            self.canvas, 1, 1, width - 1, height - 1, radius, fill=fill, outline=outline
        )
        self.body = tk.Frame(self.canvas, background=fill)
        self._window = self.canvas.create_window(
            inset, inset, window=self.body, anchor="nw",
            width=max(1, width - 2 * inset), height=max(1, height - 2 * inset),
        )
        self.canvas.bind("<Configure>", self._fit)

    def _fit(self, event) -> None:
        width, height = event.width, event.height
        if width <= 2 or height <= 2:
            return
        self.canvas.delete(self._shape)
        self._shape = round_rect(
            self.canvas, 1, 1, width - 1, height - 1, self._radius,
            fill=self._fill, outline=self._outline,
        )
        self.canvas.tag_lower(self._shape)
        self.canvas.itemconfigure(
            self._window,
            width=max(1, width - 2 * self._inset),
            height=max(1, height - 2 * self._inset),
        )


class RoundButton(tk.Canvas):
    """A rounded button, drawn rather than themed.

    clam keeps its square corners whatever you set, and detect.ac's buttons
    are rounded, so the shape is drawn on a canvas and hover, press and
    disabled are repainted by hand.
    """

    # kind -> (fill, hover, press, outline, text)
    KINDS = {
        "accent": (ACCENT, ACCENT_SOFT, ACCENT_PRESS, ACCENT, INK),
        "quiet": (PANEL_ALT, HOVER, LINE, LINE_STRONG, FG),
    }

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command=None,
        *,
        ui_font: str,
        kind: str = "accent",
        background: str = BG_ALT,
        radius: int = R_MD,
        padx: int = 18,
        pady: int = 8,
        size: int = 10,
    ):
        self._font = tkfont.Font(family=ui_font, size=size, weight="bold")
        width = self._font.measure(text) + 2 * padx
        height = self._font.metrics("linespace") + 2 * pady
        super().__init__(
            parent, background=background, highlightthickness=0, borderwidth=0,
            width=width, height=height, cursor="hand2",
        )
        self._command = command
        self._colours = self.KINDS.get(kind, self.KINDS["accent"])
        self._radius = radius
        self._text = text
        self._enabled = True
        self._hover = False
        self._down = False
        self.bind("<Enter>", self._entered)
        self.bind("<Leave>", self._left)
        self.bind("<ButtonPress-1>", self._pressed)
        self.bind("<ButtonRelease-1>", self._released)
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def _draw(self) -> None:
        fill, hover, press, outline, ink = self._colours
        if not self._enabled:
            fill, outline, ink = SUNK, LINE, FAINT
        elif self._down:
            fill = press
        elif self._hover:
            fill = hover
        width = self.winfo_width() or int(self["width"])
        height = self.winfo_height() or int(self["height"])
        self.delete("all")
        shape = round_rect(
            self, 1, 1, width - 1, height - 1, self._radius, fill=fill, outline=outline
        )
        self.tag_lower(shape)
        self.create_text(
            width / 2, height / 2 + 1, text=self._text, fill=ink, font=self._font
        )

    def _entered(self, _event=None) -> None:
        self._hover = True
        self._draw()

    def _left(self, _event=None) -> None:
        self._hover = False
        self._down = False
        self._draw()

    def _pressed(self, _event=None) -> None:
        if self._enabled:
            self._down = True
            self._draw()

    def _released(self, _event=None) -> None:
        fired = self._down and self._enabled
        self._down = False
        self._draw()
        if fired and self._command is not None:
            self._command()

    # The widget is swapped in where a ttk.Button was, so it answers to the
    # same handful of options.
    def configure(self, cnf=None, **kw):  # type: ignore[override]
        options = dict(cnf or {}, **kw)
        if "state" in options:
            self._enabled = str(options.pop("state")) != "disabled"
            super().configure(cursor="hand2" if self._enabled else "arrow")
            self._draw()
        if "text" in options:
            self._text = options.pop("text")
            self._draw()
        if "command" in options:
            self._command = options.pop("command")
        if options:
            return super().configure(**options)
        return None

    config = configure

    def cget(self, key):  # type: ignore[override]
        if key == "text":
            return self._text
        if key == "state":
            return "normal" if self._enabled else "disabled"
        return super().cget(key)


class RoundField(tk.Frame):
    """A rounded text input: the shape drawn, a borderless Entry sitting in it.

    There is no border at rest. The box is a shade lighter than the strip it
    sits in, which is what marks it out as something to click, and the accent
    ring is kept for hover and focus so it means "this one is live" rather
    than outlining every box all the time.
    """

    def __init__(
        self,
        parent: tk.Misc,
        textvariable: tk.StringVar,
        *,
        ui_font: str,
        width: int = 32,
        background: str = BG_ALT,
        radius: int = R_MD,
        fill: str = PANEL_ALT,
        outline: str = "",
        ring: str = ACCENT,
        padx: int = 10,
        pady: int = 7,
        size: int = 10,
    ):
        super().__init__(parent, background=background)
        self._outline = outline
        self._ring = ring
        self._hover = False
        self._focused = False
        font = tkfont.Font(family=ui_font, size=size)
        box = font.measure("0") * width + 2 * padx
        height = font.metrics("linespace") + 2 * pady
        self.canvas = tk.Canvas(
            self, background=background, highlightthickness=0, borderwidth=0,
            width=box, height=height,
        )
        self.canvas.pack()
        self._shape = round_rect(
            self.canvas, 1, 1, box - 1, height - 1, radius, fill=fill, outline=outline
        )
        self.entry = tk.Entry(
            self.canvas, textvariable=textvariable, background=fill, foreground=FG,
            insertbackground=ACCENT, relief="flat", highlightthickness=0,
            borderwidth=0, font=font, width=width,
        )
        self.canvas.create_window(
            padx, height / 2, window=self.entry, anchor="w",
            width=box - 2 * padx, height=height - 2 * pady + 4,
        )

        self.entry.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.entry.bind("<FocusOut>", lambda _e: self._set_focus(False))
        # Tk sends Leave to the frame when the pointer crosses into the entry
        # sitting in it, so every piece is bound and the last event wins.
        for widget in (self, self.canvas, self.entry):
            widget.bind("<Enter>", lambda _e: self._set_hover(True), add="+")
            widget.bind("<Leave>", lambda _e: self._set_hover(False), add="+")

    def _set_hover(self, hover: bool) -> None:
        self._hover = hover
        self._paint()

    def _set_focus(self, focused: bool) -> None:
        self._focused = focused
        self._paint()

    def _paint(self) -> None:
        live = self._focused or self._hover
        self.canvas.itemconfigure(self._shape, outline=self._ring if live else self._outline)

    def focus_set(self) -> None:  # Ctrl+F should land in the entry, not the frame
        self.entry.focus_set()


class DarkMenu(tk.Toplevel):
    """A dropdown built out of widgets, because Windows frames the real one.

    Tk's menus here are native menus with owner-drawn entries: the colours
    passed to tk.Menu reach the entries, which is why the list is dark, but
    the frame around the popup is drawn by Windows in its own near-white and
    takes no option Tk can pass. So the menu is built the way the rest of this
    chrome is - ordinary widgets, coloured by hand - and the border is ours.

    It answers to the slice of tk.Menu the app and its self-test use:
    add_command, add_checkbutton, add_radiobutton, add_separator, delete,
    index, type, entrycget, invoke and tk_popup. tk_popup returns at once
    rather than running its own event loop, so it takes an on_close callback
    for whatever the opener wants to undo afterwards.
    """

    def __init__(
        self,
        master: tk.Misc,
        *,
        ui_font: str,
        size: int = 9,
        background: str = PANEL,
        border: str = LINE,
        highlight: str = SELECT,
        pad_x: int = 12,
        pad_y: int = 5,
    ):
        super().__init__(master, background=border)
        self.withdraw()
        self.overrideredirect(True)
        self._font = tkfont.Font(family=ui_font, size=size)
        self._background = background
        self._highlight = highlight
        self._pad_x = pad_x
        self._pad_y = pad_y
        self._items: list[dict] = []
        self._rows: list[tuple[int, tk.Frame, list[tk.Widget]]] = []
        self._active = -1
        self._on_close = None
        self._min_width = 0
        # The one pixel of the toplevel left showing around the body is the
        # border, which is the whole reason this is not a tk.Menu.
        self.body = tk.Frame(self, background=background)
        self.body.pack(fill="both", expand=True, padx=1, pady=1)
        self.bind("<Escape>", lambda _e: self.unpost())
        self.bind("<Button-1>", self._clicked)
        self.bind("<Down>", lambda _e: self._step(1))
        self.bind("<Up>", lambda _e: self._step(-1))
        self.bind("<Return>", lambda _e: self._fire_active())

    # -- building -------------------------------------------------------
    def add_command(self, *, label: str = "", accelerator: str | None = None,
                    command=None, **_ignored) -> None:
        self._items.append(
            {"kind": "command", "label": label, "accelerator": accelerator, "command": command}
        )

    def add_checkbutton(self, *, label: str = "", variable=None, command=None,
                        accelerator: str | None = None, **_ignored) -> None:
        self._items.append(
            {"kind": "checkbutton", "label": label, "accelerator": accelerator,
             "command": command, "variable": variable}
        )

    def add_radiobutton(self, *, label: str = "", value=None, variable=None,
                        command=None, accelerator: str | None = None, **_ignored) -> None:
        self._items.append(
            {"kind": "radiobutton", "label": label, "accelerator": accelerator,
             "command": command, "variable": variable,
             "value": label if value is None else value}
        )

    def add_separator(self, **_ignored) -> None:
        self._items.append({"kind": "separator", "label": None, "accelerator": None})

    def delete(self, first, last=None) -> None:
        start = self._resolve(first)
        stop = start if last is None else self._resolve(last)
        if start is None or stop is None:
            return
        del self._items[start:stop + 1]

    def set_min_width(self, width: int) -> None:
        """Keep the popup at least as wide as the control that drops it."""
        self._min_width = max(0, int(width))

    # -- the tk.Menu questions the app asks -----------------------------
    def _resolve(self, position) -> int | None:
        if position in ("end", "last"):
            return len(self._items) - 1 if self._items else None
        if position == "none":
            return None
        return int(position)

    def index(self, position="end") -> int | None:
        return self._resolve(position)

    def type(self, index) -> str:
        return self._items[self._resolve(index)]["kind"]

    def entrycget(self, index, option: str):
        item = self._items[self._resolve(index)]
        return item.get(option.lstrip("-"))

    def invoke(self, index) -> None:
        item = self._items[self._resolve(index)]
        kind = item["kind"]
        if kind == "separator":
            return
        variable = item.get("variable")
        if kind == "checkbutton" and variable is not None:
            variable.set(not variable.get())
        elif kind == "radiobutton" and variable is not None:
            variable.set(item["value"])
        if item.get("command") is not None:
            item["command"]()

    # -- drawing --------------------------------------------------------
    def _mark(self, item: dict) -> str:
        variable = item.get("variable")
        if variable is None:
            return ""
        if item["kind"] == "checkbutton":
            return "\u2713" if variable.get() else ""
        return "\u2022" if variable.get() == item["value"] else ""

    def _build(self) -> None:
        for child in self.body.winfo_children():
            child.destroy()
        self._rows = []
        self._active = -1
        for position, item in enumerate(self._items):
            if item["kind"] == "separator":
                tk.Frame(self.body, background=LINE, height=1).pack(fill="x", pady=4)
                continue
            row = tk.Frame(self.body, background=self._background)
            row.pack(fill="x")
            parts: list[tk.Widget] = [row]
            mark = tk.Label(
                row, text=self._mark(item), width=2, anchor="w", background=self._background,
                foreground=ACCENT, font=self._font,
            )
            mark.pack(side="left", padx=(self._pad_x - 4, 0), pady=self._pad_y)
            label = tk.Label(
                row, text=item["label"], anchor="w", background=self._background,
                foreground=FG, font=self._font,
            )
            label.pack(side="left")
            parts += [mark, label]
            accelerator = item.get("accelerator")
            if accelerator:
                hint = tk.Label(
                    row, text=accelerator, anchor="e", background=self._background,
                    foreground=FAINT, font=self._font,
                )
                hint.pack(side="right", padx=(28, self._pad_x))
                parts.append(hint)
            else:
                spacer = tk.Frame(row, background=self._background, width=self._pad_x)
                spacer.pack(side="right")
                parts.append(spacer)
            index = len(self._rows)
            for part in parts:
                part.bind("<Enter>", lambda _e, i=index: self._raise_row(i))
                part.bind("<Button-1>", lambda _e, i=index: self._fire(i))
            row.bind("<Leave>", lambda _e, i=index: self._lower_row(i))
            self._rows.append((position, row, parts))

    def _paint_row(self, index: int, colour: str) -> None:
        if not 0 <= index < len(self._rows):
            return
        _position, _row, parts = self._rows[index]
        for part in parts:
            part.configure(background=colour)

    def _raise_row(self, index: int) -> None:
        if self._active != index:
            self._paint_row(self._active, self._background)
        self._active = index
        self._paint_row(index, self._highlight)

    def _lower_row(self, index: int) -> None:
        self._paint_row(index, self._background)
        if self._active == index:
            self._active = -1

    def _step(self, delta: int) -> None:
        if not self._rows:
            return
        index = (self._active + delta) % len(self._rows)
        self._raise_row(index)

    # -- posting --------------------------------------------------------
    def tk_popup(self, x: int, y: int, entry=None, *, on_close=None) -> None:
        self._on_close = on_close
        self._build()
        self.update_idletasks()
        width = max(self.body.winfo_reqwidth() + 2, self._min_width)
        height = self.body.winfo_reqheight() + 2
        x = max(0, min(int(x), self.winfo_screenwidth() - width - 2))
        y = int(y)
        if y + height > self.winfo_screenheight():
            y = max(0, y - height)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        try:
            self.grab_set_global()
        except tk.TclError:
            self.grab_set()  # a global grab can be refused; a local one still closes
        # focus_set is not enough: Windows does not hand focus to a window
        # without a frame, and without focus the key bindings never fire.
        self.focus_force()

    def unpost(self) -> None:
        if not self.winfo_ismapped():
            return
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.withdraw()
        callback, self._on_close = self._on_close, None
        if callback is not None:
            callback()

    def _clicked(self, event) -> None:
        # With the grab held, a click anywhere else in the system lands here
        # rather than on what was clicked. Entries answer on their own widget,
        # so anything arriving on the toplevel itself came from outside.
        if event.widget is self:
            self.unpost()

    def _fire(self, index: int) -> None:
        if not 0 <= index < len(self._rows):
            return
        position = self._rows[index][0]
        self.unpost()  # close first: some entries open a window of their own
        self.invoke(position)

    def _fire_active(self) -> None:
        if self._active >= 0:
            self._fire(self._active)


class RoundSelect(tk.Canvas):
    """A rounded dropdown: the current value, a chevron, and a dark popup menu.

    ttk's combobox keeps square corners and a system-coloured listbox, so the
    control is drawn here and the choices come from a DarkMenu.

    Borderless at rest like RoundField, a shade lighter than the strip, with
    the accent ring on hover.
    """

    def __init__(
        self,
        parent: tk.Misc,
        variable: tk.StringVar,
        values: Iterable[str],
        *,
        ui_font: str,
        width: int = 24,
        background: str = BG_ALT,
        radius: int = R_MD,
        fill: str = PANEL_ALT,
        outline: str = "",
        ring: str = ACCENT,
        command=None,
        size: int = 10,
    ):
        self._font = tkfont.Font(family=ui_font, size=size)
        box = self._font.measure("0") * width + 38
        height = self._font.metrics("linespace") + 14
        super().__init__(
            parent, background=background, highlightthickness=0, borderwidth=0,
            width=box, height=height, cursor="hand2",
        )
        self._variable = variable
        self._values = list(values)
        self._command = command
        self._radius = radius
        self._fill = fill
        self._outline = outline
        self._ring = ring
        self._hover = False
        self._enabled = True
        self._menu = DarkMenu(self, ui_font=ui_font)
        self._fill_menu()
        variable.trace_add("write", lambda *_: self._draw())
        self.bind("<Enter>", self._entered)
        self.bind("<Leave>", self._left)
        self.bind("<Button-1>", self._post)
        self.bind("<Configure>", lambda _e: self._draw())
        self._draw()

    def _fill_menu(self) -> None:
        self._menu.delete(0, "end")
        for value in self._values:
            self._menu.add_radiobutton(
                label=value, value=value, variable=self._variable, command=self._chosen
            )

    def _chosen(self) -> None:
        self._draw()
        if self._command is not None:
            self._command()

    def _draw(self) -> None:
        width = self.winfo_width() or int(self["width"])
        height = self.winfo_height() or int(self["height"])
        self.delete("all")
        outline = self._outline
        if not self._enabled:
            text_colour = FAINT
        elif self._hover:
            outline, text_colour = self._ring, FG
        else:
            text_colour = FG
        shape = round_rect(
            self, 1, 1, width - 1, height - 1, self._radius,
            fill=self._fill, outline=outline,
        )
        self.tag_lower(shape)
        room = width - 40
        label = self._variable.get()
        if self._font.measure(label) > room:
            while label and self._font.measure(label + "...") > room:
                label = label[:-1]
            label += "..."
        self.create_text(
            12, height / 2, text=label, anchor="w", fill=text_colour, font=self._font
        )
        x, y = width - 20, height / 2 - 2
        self.create_line(
            x, y, x + 5, y + 5, x + 10, y,
            fill=MUTED if self._enabled else FAINT, width=1.6, capstyle="round",
        )

    def _entered(self, _event=None) -> None:
        self._hover = True
        self._draw()

    def _left(self, _event=None) -> None:
        self._hover = False
        self._draw()

    def _post(self, _event=None) -> None:
        if not self._enabled:
            return
        self._menu.set_min_width(self.winfo_width())
        self._menu.tk_popup(self.winfo_rootx(), self.winfo_rooty() + self.winfo_height())

    # Stands in for a ttk.Combobox, so it answers to the options the rest of
    # the app sets on one.
    def configure(self, cnf=None, **kw):  # type: ignore[override]
        options = dict(cnf or {}, **kw)
        if "values" in options:
            self._values = list(options.pop("values"))
            self._fill_menu()
            self._draw()
        if "state" in options:
            self._enabled = str(options.pop("state")) not in {"disabled"}
            super().configure(cursor="hand2" if self._enabled else "arrow")
            self._draw()
        if options:
            return super().configure(**options)
        return None

    config = configure

    def cget(self, key):  # type: ignore[override]
        if key == "values":
            return tuple(self._values)
        if key == "state":
            return "readonly" if self._enabled else "disabled"
        return super().cget(key)


class Card(tk.Frame):
    """A rounded, bordered panel that grows to fit whatever is put in it.

    tk has no rounded frames, so the shape is drawn on a canvas and the real
    content sits on top of it.
    """

    def __init__(
        self,
        parent: tk.Misc,
        *,
        padding: int = 18,
        radius: int = R_LG,
        fill: str = PANEL,
        outline: str = LINE,
        background: str = BG,
    ):
        super().__init__(parent, background=background)
        self._padding = padding
        self._radius = radius
        self._fill = fill
        self._outline = outline
        self.canvas = tk.Canvas(
            self, background=background, highlightthickness=0, borderwidth=0, height=40
        )
        self.canvas.pack(fill="both", expand=True)
        self._shape = None
        self.body = tk.Frame(self.canvas, background=fill)
        self._window = self.canvas.create_window(
            padding, padding, window=self.body, anchor="nw"
        )
        self.body.bind("<Configure>", self._fit)
        self.canvas.bind("<Configure>", self._fit)

    def _fit(self, _event=None) -> None:
        width = self.canvas.winfo_width()
        if width <= 1:
            return
        inner = max(1, width - 2 * self._padding)
        self.canvas.itemconfigure(self._window, width=inner)
        height = self.body.winfo_reqheight() + 2 * self._padding
        if self.canvas.winfo_height() != height:
            self.canvas.configure(height=height)
        if self._shape is not None:
            self.canvas.delete(self._shape)
        self._shape = round_rect(
            self.canvas, 1, 1, width - 1, height - 1, self._radius,
            fill=self._fill, outline=self._outline,
        )
        self.canvas.tag_lower(self._shape)


class Chip(tk.Frame):
    """A small stat box: tiny uppercase label over a bold value."""

    def __init__(
        self,
        parent: tk.Misc,
        label: str,
        value: str,
        *,
        ui_font: str,
        colour: str = FG,
        background: str = BG,
    ):
        super().__init__(parent, background=background)
        self.canvas = tk.Canvas(
            self, background=background, highlightthickness=0, borderwidth=0,
            width=132, height=58,
        )
        self.canvas.pack()
        round_rect(self.canvas, 1, 1, 131, 57, R_MD, fill=PANEL, outline=LINE)
        self.canvas.create_text(
            14, 16, text=label.upper(), anchor="w", fill=FAINT, font=(ui_font, 8, "bold")
        )
        self.canvas.create_text(
            14, 38, text=value, anchor="w", fill=colour, font=(ui_font, 14, "bold")
        )


def pill(canvas: tk.Canvas, x: int, y: int, text: str, colour: str, ui_font: str) -> int:
    """A rounded severity badge; returns its width."""
    width = max(52, 13 + 7 * len(text))
    round_rect(canvas, x, y, x + width, y + 19, R_SM, fill="", outline=colour)
    canvas.create_text(
        x + width / 2, y + 10, text=text, fill=colour, font=(ui_font, 8, "bold")
    )
    return width


class ScrollArea(ttk.Frame):
    """A vertically scrolling container for the card stack."""

    def __init__(self, parent: tk.Misc, background: str = BG):
        super().__init__(parent)
        self.canvas = tk.Canvas(
            self, background=background, highlightthickness=0, borderwidth=0
        )
        self.scroll = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.scroll.pack(side="right", fill="y")
        self.inner = tk.Frame(self.canvas, background=background)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind(
            "<Configure>",
            lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind(
            "<Configure>", lambda e: self.canvas.itemconfigure(self._window, width=e.width)
        )
        # Windows hands <MouseWheel> to the focused widget, not the one under
        # the pointer, and the cards cover the canvas anyway - so a binding on
        # the canvas alone never fires. One all-binding, dispatched by what
        # the pointer is over, covers every card and label and survives the
        # overview being rebuilt.
        self.bind_all("<MouseWheel>", self._wheel, add="+")

    def _wheel(self, event) -> str | None:
        # The event belongs to whichever window has focus, so the window it
        # arrived at has to be this one - otherwise a wheel inside the Bypass
        # Check window would scroll the overview behind it.
        on = getattr(event, "widget", None)
        if not isinstance(on, tk.Misc) or on.winfo_toplevel() is not self.winfo_toplevel():
            return None
        if not self._over_area(event.x_root, event.y_root):
            return None  # let the trees keep their own wheel
        self.canvas.yview_scroll(-1 * (event.delta // 120), "units")
        return "break"

    def _over_area(self, x_root: int, y_root: int) -> bool:
        """Is that screen point inside this area's rectangle?

        The cards cover the canvas, so asking which widget is under the
        pointer would mean winfo_containing - and on Windows that is a real
        screen hit-test, answering None whenever another program's window
        covers the point. The rectangle is the same answer without the
        stacking, because the whole area scrolls as one.
        """
        left, top = self.canvas.winfo_rootx(), self.canvas.winfo_rooty()
        return (
            left <= x_root < left + self.canvas.winfo_width()
            and top <= y_root < top + self.canvas.winfo_height()
        )

    def clear(self) -> None:
        for child in self.inner.winfo_children():
            child.destroy()
        self.canvas.yview_moveto(0)


def pick_mono(root: tk.Misc) -> str:
    available = set(tkfont.families(root))
    for name in ("JetBrains Mono", "Cascadia Mono", "Consolas", "DejaVu Sans Mono", "Courier New"):
        if name in available:
            return name
    return "TkFixedFont"


def pick_ui(root: tk.Misc) -> str:
    available = set(tkfont.families(root))
    for name in ("Inter", "Segoe UI Variable Text", "Segoe UI", "Helvetica Neue"):
        if name in available:
            return name
    return "TkDefaultFont"


# =====================================================================
# The window
# =====================================================================


class LogViewer(tk.Tk):
    """Browse, filter and inspect Roblox client logs."""

    POLL_MS = 1200

    def __init__(self, directory: Path | None = None):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1280x800")
        self.minsize(960, 600)
        self.configure(bg=BG)

        self.directory = Path(directory) if directory else default_log_dir()
        self.files: list[Path] = []
        self.session: Session | None = None
        self.visible: list[Entry] = []
        self.row_entries: dict[str, Entry] = {}
        self._cache: dict[str, tuple[tuple[float, int], Session]] = {}
        self._filter_job: str | None = None
        self._follow_stamp: tuple[float, int] | None = None
        self._place_links: dict[str, str] = {}
        self._wrap_labels: list[tk.Label] = []
        self._scan_thread = None
        self._scan_queue: list[tuple] = []
        self._stop_flag = False

        self.mono = pick_mono(self)
        self.ui_font = pick_ui(self)
        self._build_style()
        self._build_widgets()
        self._bind_keys()
        # Only list the sessions. Opening the newest one unasked parses a log
        # nobody chose, and the one you want is rarely the last one written.
        self.refresh_sessions()
        # Nothing above draws anything. The window is painted for the first
        # time when the main loop runs it, by which point every widget is in
        # its final place: paint midway through building and the toolbar is
        # laid out twice, once a pixel wide and once stretched, which leaves a
        # second copy of the right-hand controls inside the search box.
        self.after(0, self._dress_frame)
        self.after(self.POLL_MS, self._poll)

    # -- chrome ---------------------------------------------------------
    def _build_style(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        ui = (self.ui_font, 10)
        # clam draws every border and bevel from these three colours; left at
        # their defaults they put light grey outlines on a black window.
        style.configure(
            ".",
            background=BG,
            foreground=FG,
            font=ui,
            borderwidth=0,
            bordercolor=LINE,
            lightcolor=PANEL,
            darkcolor=PANEL,
            troughcolor=SUNK,
            focuscolor=ACCENT,
        )
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=BG_ALT)
        style.configure("Toolbar.TFrame", background=BG_ALT)
        style.configure("Toolbar.TLabel", background=BG_ALT, foreground=FAINT, font=(self.ui_font, 9))
        style.configure("TLabel", background=BG, foreground=MUTED, font=ui)
        style.configure("Head.TLabel", background=BG_ALT, foreground=FAINT, font=(self.ui_font, 9))
        style.configure("Status.TLabel", background=BG_ALT, foreground=MUTED, font=(self.ui_font, 9))
        style.configure(
            "TButton",
            background=ACCENT,
            foreground=INK,
            padding=(18, 7),
            relief="flat",
            font=(self.ui_font, 10, "bold"),
            bordercolor=ACCENT,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            focuscolor=ACCENT,
        )
        style.map(
            "TButton",
            background=[("disabled", PANEL_ALT), ("pressed", ACCENT_PRESS), ("active", ACCENT_SOFT)],
            foreground=[("disabled", FAINT)],
            bordercolor=[("active", ACCENT_SOFT)],
            lightcolor=[("active", ACCENT_SOFT)],
            darkcolor=[("active", ACCENT_SOFT)],
        )
        style.configure(
            "TCheckbutton", background=BG, foreground=MUTED, focuscolor=BG, font=(self.ui_font, 9)
        )
        style.map(
            "TCheckbutton",
            background=[("active", BG)],
            foreground=[("active", FG), ("selected", FG)],
            indicatorcolor=[("selected", ACCENT), ("!selected", PANEL)],
        )
        style.configure(
            "TEntry",
            fieldbackground=SUNK,
            foreground=FG,
            insertcolor=FG,
            bordercolor=LINE,
            lightcolor=LINE,
            darkcolor=LINE,
            padding=5,
        )
        style.configure(
            "TCombobox",
            fieldbackground=SUNK,
            background=SUNK,
            foreground=FG,
            arrowcolor=MUTED,
            bordercolor=LINE,
            lightcolor=LINE,
            darkcolor=LINE,
            padding=4,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", SUNK)],
            foreground=[("readonly", FG)],
            background=[("active", HOVER)],
        )
        self.option_add("*TCombobox*Listbox*Background", PANEL)
        self.option_add("*TCombobox*Listbox*Foreground", FG)
        self.option_add("*TCombobox*Listbox*selectBackground", SELECT)
        self.option_add("*TCombobox*Listbox*selectForeground", FG)
        self.option_add("*TCombobox*Listbox*font", (self.ui_font, 10))

        style.configure(
            "Treeview",
            background=PANEL,
            fieldbackground=PANEL,
            foreground=FG,
            bordercolor=LINE,
            lightcolor=PANEL,
            darkcolor=PANEL,
            borderwidth=0,
            rowheight=22,
        )
        style.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", FG)])
        style.configure(
            "Treeview.Heading",
            background=BG_ALT,
            foreground=FAINT,
            relief="flat",
            padding=(6, 5),
            font=(self.ui_font, 9),
        )
        style.map("Treeview.Heading", background=[("active", LINE)])
        style.configure("Log.Treeview", font=(self.mono, 9), rowheight=19)
        style.configure("Sessions.Treeview", font=(self.ui_font, 9), rowheight=24)
        style.configure(
            "TNotebook",
            background=BG,
            borderwidth=0,
            bordercolor=LINE,
            lightcolor=BG,
            darkcolor=BG,
            tabmargins=(8, 6, 0, 0),
        )
        # clam draws the tab's bevel from its own light grey whatever the
        # borderwidth is, which puts a white outline round each tab, so the
        # three bevel colours are pinned to the surface the tab sits on.
        style.configure(
            "TNotebook.Tab",
            background=BG,
            foreground=FAINT,
            padding=(16, 7),
            borderwidth=0,
            bordercolor=BG,
            lightcolor=BG,
            darkcolor=BG,
            font=ui,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", PANEL)],
            bordercolor=[("selected", PANEL)],
            lightcolor=[("selected", PANEL)],
            darkcolor=[("selected", PANEL)],
            foreground=[("selected", FG), ("active", MUTED)],
        )
        for orient in ("Vertical", "Horizontal"):
            style.configure(
                f"{orient}.TScrollbar",
                background=PANEL_ALT,
                troughcolor=BG_ALT,
                bordercolor=BG_ALT,
                lightcolor=PANEL_ALT,
                darkcolor=PANEL_ALT,
                arrowcolor=MUTED,
                gripcount=0,
                relief="flat",
                arrowsize=13,
            )
            style.map(
                f"{orient}.TScrollbar",
                background=[("pressed", ACCENT_PRESS), ("active", HOVER)],
                arrowcolor=[("pressed", BG), ("active", ACCENT)],
            )
        style.configure("TPanedwindow", background=BG)
        style.configure("Sash", sashthickness=6, gripcount=0, background=BG)
        style.configure(
            "TProgressbar",
            background=ACCENT,
            troughcolor=PANEL,
            bordercolor=LINE,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            thickness=10,
        )

    def _dress_frame(self, window: tk.Misc | None = None) -> None:
        """Colour the title bar to match the window, and take the icon off it.

        Dark mode alone leaves Windows' own near-black caption, which is a
        different black from the chrome below it, so the caption, its border
        and its text are set to the app's own colours. The icon is Tk's
        feather; clearing it outright gets the generic Windows placeholder
        instead, so the caption is given an icon that is all mask and no
        colour and draws nothing at all.
        """
        if os.name != "nt":
            return
        window = window or self
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            window.update_idletasks()
            handle = user32.GetParent(window.winfo_id()) or window.winfo_id()

            def colourref(colour: str) -> int:
                # DWM wants 0x00BBGGRR, the reverse of an #RRGGBB string.
                return int(colour[5:7] + colour[3:5] + colour[1:3], 16)

            def attribute(which: int, value: int) -> int:
                packed = ctypes.c_int(value)
                return ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    handle, which, ctypes.byref(packed), ctypes.sizeof(packed)
                )

            for dark in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE, pre-20H1 value
                if attribute(dark, 1) == 0:
                    break
            attribute(35, colourref(BG_ALT))  # DWMWA_CAPTION_COLOR
            attribute(34, colourref(LINE))    # DWMWA_BORDER_COLOR
            attribute(36, colourref(FG))      # DWMWA_TEXT_COLOR

            set_class = getattr(user32, "SetClassLongPtrW", user32.SetClassLongW)
            set_class.restype = ctypes.c_void_p
            set_class.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
            for which in (-14, -34):  # GCLP_HICON, GCLP_HICONSM
                set_class(handle, which, None)
            blank = user32.CreateIcon(None, 16, 16, 1, 1, bytes([0xFF]) * 32, bytes(32))
            for small_or_big in (0, 1):  # WM_SETICON: ICON_SMALL, ICON_BIG
                user32.SendMessageW(handle, 0x0080, small_or_big, blank)
            user32.SetWindowPos(  # NOMOVE | NOSIZE | NOZORDER | FRAMECHANGED
                handle, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020
            )
        except Exception:
            pass  # cosmetic only

    def _build_widgets(self) -> None:
        self._build_toolbar()

        tk.Frame(self, background=LINE, height=1).pack(fill="x", side="top")

        outer = ttk.PanedWindow(self, orient="horizontal")
        outer.pack(fill="both", expand=True, padx=10, pady=(10, 8))

        self._build_sessions_panel(outer)
        self._build_main_panel(outer)

        strip = ttk.Frame(self, style="Panel.TFrame")
        strip.pack(fill="x")
        self.status = ttk.Label(
            strip, text="", style="Status.TLabel", anchor="w", padding=(12, 6)
        )
        self.status.pack(side="left", fill="x", expand=True)
        # Elevation is settled at launch, so the window can say which it got
        # rather than letting you find out when the check is pressed.
        admin = is_admin()
        self.admin_label = ttk.Label(
            strip,
            text="administrator" if admin else "not administrator - Bypass Check unavailable",
            style="Status.TLabel",
            anchor="e",
            padding=(12, 6),
            foreground=FAINT if admin else CAUTION,
        )
        self.admin_label.pack(side="right")

    def _menu(self, label: str) -> DarkMenu:
        """A section of the one dropdown behind the menu button.

        Windows draws a real window menubar itself and ignores the colours Tk
        passes, which puts a white strip across the top of a dark window. So
        the menu is ordinary widgets, coloured by hand - and there is one of
        it, opened from a button in the filter row, rather than a strip of
        five titles taking a row of its own. Every section shares the one
        popup; the name is kept as a key so callers and the self-test can
        still ask for "View" or "Filter".
        """
        if self.mainmenu._items:
            self.mainmenu.add_separator()
        self._menus[label] = self.mainmenu
        return self.mainmenu

    def _build_toolbar(self) -> None:
        # One dropdown built from widgets, not a Windows menubar.
        self._menus: dict[str, DarkMenu] = {}
        # self.menu is the log tree's right-click menu; this is the window's.
        self.mainmenu = DarkMenu(self, ui_font=self.ui_font)

        self.follow_var = tk.BooleanVar(value=False)
        self.noise_var = tk.BooleanVar(value=False)
        self.script_var = tk.BooleanVar(value=False)
        self.regex_var = tk.BooleanVar(value=False)
        self.level_var = tk.StringVar(value=LEVEL_FILTERS[0][0])

        logs = self._menu("Logs")
        logs.add_command(label="Refresh", accelerator="F5", command=self.refresh_sessions)
        logs.add_command(label="Open log folder", command=self._open_folder)
        logs.add_command(label="Choose folder...", command=self._choose_folder)
        logs.add_separator()
        logs.add_checkbutton(
            label="Follow live session", variable=self.follow_var, command=self._follow_toggled
        )
        logs.add_separator()
        logs.add_command(label="Exit", command=self.destroy)

        view = self._menu("View")
        view.add_command(label="Overview", command=lambda: self.notebook.select(0))
        view.add_command(label="Log", command=lambda: self.notebook.select(1))
        view.add_command(label="Bypass Check", command=self._open_bypass_window)
        view.add_separator()
        view.add_checkbutton(
            label="Show engine noise", variable=self.noise_var, command=self._apply_filters
        )
        view.add_checkbutton(
            label="Game scripts only", variable=self.script_var, command=self._apply_filters
        )

        filter_menu = self._menu("Filter")
        for label, _level in LEVEL_FILTERS:
            filter_menu.add_radiobutton(
                label=label,
                value=label,
                variable=self.level_var,
                command=self._apply_filters,
            )
        filter_menu.add_separator()
        filter_menu.add_checkbutton(
            label="Search with regex", variable=self.regex_var, command=self._apply_filters
        )
        filter_menu.add_command(
            label="Focus search", accelerator="Ctrl+F", command=lambda: self.search_entry.focus_set()
        )
        filter_menu.add_command(label="Clear filters", command=self._clear_filters)

        tools = self._menu("Tools")
        tools.add_command(label="Run Bypass Check", command=self._bypass_button_pressed)
        tools.add_command(label="Stop scan", command=self._stop_bypass_check)
        tools.add_separator()
        tools.add_command(label="Restart as administrator", command=self._restart_as_admin)
        tools.add_separator()
        tools.add_command(label="Save shown lines...", accelerator="Ctrl+S", command=self._save_view)
        tools.add_command(label="Copy shown lines", command=self._copy_all)

        info = self._menu("Information")
        info.add_command(label="About", command=self._show_about)

        # One row of chrome: the menu button, the filters, and the headline
        # action against the right edge.
        #
        # The action is pinned with place() rather than by packing it against
        # the edge. Tk lays this chrome out once at its natural width and
        # again when the window stretches, and a widget packed to the right is
        # drawn at both positions - the first one leaving a copy of itself
        # over the search box that no repaint, restack or resize shifts. A
        # placed widget does not do that, and neither does a left-aligned one,
        # so everything else here is left-aligned.
        filters = ttk.Frame(self, padding=(12, 8, 12, 10), style="Toolbar.TFrame")
        filters.pack(fill="x")

        self.menu_button = RoundButton(
            filters, "☰", self._post_menu, ui_font=self.ui_font,
            kind="quiet", background=BG_ALT, padx=11,
        )
        self.menu_button.pack(side="left", padx=(0, 12))

        self.bypass_button = RoundButton(
            filters, "Bypass Check", self._bypass_button_pressed,
            ui_font=self.ui_font, background=BG_ALT,
        )
        self.bypass_button.place(relx=1.0, rely=0.5, anchor="e")

        ttk.Label(filters, text="Search", style="Toolbar.TLabel").pack(side="left", padx=(2, 6))
        self.search_var = tk.StringVar()
        self.search_field = RoundField(
            filters, self.search_var, ui_font=self.ui_font, width=36, background=BG_ALT
        )
        self.search_field.pack(side="left")
        self.search_entry = self.search_field.entry
        self.search_var.trace_add("write", lambda *_: self._schedule_filter())

        # The executable picker, in the spirit of JournalTrace's "previous
        # journals" dropdown. It drives the Bypass Check window.
    def _post_menu(self) -> None:
        """Drop the one menu under its button."""
        self.mainmenu.tk_popup(
            self.menu_button.winfo_rootx(),
            self.menu_button.winfo_rooty() + self.menu_button.winfo_height() + 4,
        )

    def _build_sessions_panel(self, parent: ttk.PanedWindow) -> None:
        panel = RoundPanel(parent, fill=BG_ALT, inset=10, width=286, height=520)
        parent.add(panel, weight=0)
        wrap = panel.body
        tk.Label(
            wrap, text="SESSIONS", background=BG_ALT, foreground=FAINT,
            font=(self.ui_font, 9), anchor="w", pady=2,
        ).pack(fill="x")

        holder = tk.Frame(wrap, background=BG_ALT)
        holder.pack(fill="both", expand=True, pady=(4, 0))

        columns = ("when", "dur", "problems")
        self.session_tree = ttk.Treeview(
            holder, columns=columns, show="headings", style="Sessions.Treeview", selectmode="browse"
        )
        self.session_tree.heading("when", text="started")
        self.session_tree.heading("dur", text="length")
        self.session_tree.heading("problems", text="errors")
        self.session_tree.column("when", width=132, anchor="w", stretch=True)
        self.session_tree.column("dur", width=62, anchor="e", stretch=False)
        self.session_tree.column("problems", width=56, anchor="e", stretch=False)
        self.session_tree.tag_configure("errors", foreground=CAUTION)
        self.session_tree.tag_configure("clean", foreground=MUTED)
        self.session_tree.tag_configure("crash", foreground=FAINT)

        scroll = ttk.Scrollbar(holder, orient="vertical", command=self.session_tree.yview)
        self.session_tree.configure(yscrollcommand=scroll.set)
        self.session_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.session_tree.bind("<<TreeviewSelect>>", self._session_selected)

    def _build_main_panel(self, parent: ttk.PanedWindow) -> None:
        self.notebook = ttk.Notebook(parent)
        self.notebook.enable_traversal()  # Ctrl+Tab moves between Overview and Log
        parent.add(self.notebook, weight=1)

        # --- Overview tab: a stack of cards, detect.ac style
        overview = ttk.Frame(self.notebook)
        self.notebook.add(overview, text="Overview")
        self.overview = ScrollArea(overview)
        self.overview.pack(fill="both", expand=True)
        self.overview.canvas.bind("<Configure>", self._rewrap, add="+")

        # --- Log tab
        log_tab = ttk.Frame(self.notebook)
        self.notebook.add(log_tab, text="Log")
        split = ttk.PanedWindow(log_tab, orient="vertical")
        split.pack(fill="both", expand=True)

        table_panel = RoundPanel(split, fill=PANEL, inset=10, width=900, height=460)
        split.add(table_panel, weight=4)
        table_wrap = table_panel.body
        columns = ("time", "message")
        self.log_tree = ttk.Treeview(
            table_wrap, columns=columns, show="headings", style="Log.Treeview", selectmode="extended"
        )
        for key, text, width, stretch in (
            ("time", "time", 96, False),
            ("message", "message", 1100, True),
        ):
            self.log_tree.heading(key, text=text, anchor="w")
            self.log_tree.column(key, width=width, anchor="w", stretch=stretch, minwidth=48)
        for level, color in LEVEL_FG.items():
            self.log_tree.tag_configure(level, foreground=color)
        self.log_tree.tag_configure("script", foreground=SCRIPT)
        self.log_tree.tag_configure("benign", foreground=LEVEL_FG["DEBUG"])
        self.log_tree.tag_configure("odd", background=PANEL_ALT)

        v_scroll = ttk.Scrollbar(table_wrap, orient="vertical", command=self.log_tree.yview)
        h_scroll = ttk.Scrollbar(table_wrap, orient="horizontal", command=self.log_tree.xview)
        self.log_tree.configure(yscrollcommand=v_scroll.set, xscrollcommand=h_scroll.set)
        self.log_tree.grid(row=0, column=0, sticky="nsew")
        v_scroll.grid(row=0, column=1, sticky="ns")
        h_scroll.grid(row=1, column=0, sticky="ew")
        table_wrap.rowconfigure(0, weight=1)
        table_wrap.columnconfigure(0, weight=1)
        self.log_tree.bind("<<TreeviewSelect>>", self._row_selected)
        self.log_tree.bind("<Button-3>", self._show_context_menu)

        detail_panel = RoundPanel(split, fill=BG_ALT, inset=10, width=900, height=180)
        split.add(detail_panel, weight=1)
        detail_wrap = detail_panel.body
        self.detail = tk.Text(
            detail_wrap,
            wrap="word",
            height=8,
            background=BG_ALT,
            foreground=FG,
            insertbackground=FG,
            relief="flat",
            padx=14,
            pady=10,
            font=(self.mono, 9),
        )
        d_scroll = ttk.Scrollbar(detail_wrap, orient="vertical", command=self.detail.yview)
        self.detail.configure(yscrollcommand=d_scroll.set, state="disabled")
        self.detail.pack(side="left", fill="both", expand=True)
        d_scroll.pack(side="right", fill="y")
        self.detail.tag_configure("key", foreground=FAINT)
        self.detail.tag_configure("body", foreground=FG)
        for level, color in LEVEL_FG.items():
            self.detail.tag_configure(f"lv-{level}", foreground=color)


        self.menu = DarkMenu(self, ui_font=self.ui_font)
        self.menu.add_command(label="Copy message", command=lambda: self._copy(raw=False))
        self.menu.add_command(label="Copy raw line", command=lambda: self._copy(raw=True))
        self.menu.add_separator()
        self.menu.add_command(label="Copy everything shown", command=self._copy_all)

    def _open_bypass_window(self) -> "tk.Toplevel":
        """The Bypass Check lives in its own window, scan-report style.

        Each check is one row that reads PASSED or FAILED, with the journal
        records it drew that from in the table underneath.
        """
        existing = getattr(self, "bypass_window", None)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            existing.focus_force()
            return existing

        win = tk.Toplevel(self)
        self.bypass_window = win
        win.title(f"Bypass Check - {APP_NAME}")
        win.configure(background=BG)
        win.geometry("720x420")
        win.minsize(560, 320)
        win.transient(self)
        win.protocol("WM_DELETE_WINDOW", self._close_bypass_window)
        win.after(0, lambda: self._dress_frame(win))

        head = ttk.Frame(win, padding=(10, 8, 10, 6), style="Toolbar.TFrame")
        head.pack(fill="x")

        volumes = ntfs_volumes() or ["C:"]
        if not hasattr(self, "volume_var"):
            self.volume_var = tk.StringVar(value=volumes[0])
        # One NTFS volume is the common case, and then the picker is a control
        # with nothing to decide - the one volume is named in the facts line
        # under the banner either way.
        if len(volumes) > 1:
            ttk.Label(head, text="Volume", style="Toolbar.TLabel").pack(side="left", padx=(0, 6))
            self.volume_box = RoundSelect(
                head, self.volume_var, volumes, ui_font=self.ui_font, width=4, background=BG_ALT
            )
            self.volume_box.pack(side="left", padx=(0, 12))

        self.scan_button = RoundButton(
            head, "Run check", self._run_bypass_check, ui_font=self.ui_font,
            background=BG_ALT, padx=14, pady=6,
        )
        self.scan_button.pack(side="left")
        self.stop_button = RoundButton(
            head, "Stop", self._stop_bypass_check, ui_font=self.ui_font, kind="quiet",
            background=BG_ALT, padx=14, pady=6,
        )
        self.stop_button.configure(state="disabled")
        self.stop_button.pack(side="left", padx=(6, 0))

        self.bypass_progress = ttk.Progressbar(head, mode="determinate", length=120)
        self.bypass_progress.pack(side="left", padx=(14, 0))
        self.bypass_status = ttk.Label(head, text="", style="Status.TLabel")
        self.bypass_status.pack(side="left", padx=(12, 0))

        # The one-word verdict, and the journal facts it rests on.
        banner = ttk.Frame(win, padding=(12, 8, 12, 4))
        banner.pack(fill="x")
        self.bypass_banner = tk.Label(
            banner, text="NOT RUN", background=BG, foreground=FAINT,
            font=(self.ui_font, 12, "bold"), anchor="w",
        )
        self.bypass_banner.pack(fill="x")
        self.bypass_facts = tk.Label(
            banner, text="", background=BG, foreground=FAINT,
            font=(self.mono, 8), anchor="w", justify="left",
        )
        self.bypass_facts.pack(fill="x", pady=(4, 0))

        split = ttk.PanedWindow(win, orient="vertical")
        split.pack(fill="both", expand=True, padx=10, pady=(4, 10))

        # Findings, one row each, PASSED or FAILED.
        result_panel = RoundPanel(split, fill=PANEL, inset=10, width=700, height=150)
        split.add(result_panel, weight=2)
        result_wrap = result_panel.body
        self.result_tree = ttk.Treeview(
            result_wrap, columns=("check", "result", "detail"), show="headings",
            style="Log.Treeview", selectmode="browse",
        )
        for key, text, width, stretch in (
            ("check", "check", 230, False),
            ("result", "result", 68, False),
            ("detail", "what it means", 400, True),
        ):
            self.result_tree.heading(key, text=text, anchor="w")
            self.result_tree.column(key, width=width, anchor="w", stretch=stretch, minwidth=56)
        self.result_tree.tag_configure("pass", foreground=OK_GREEN)
        self.result_tree.tag_configure("fail", foreground=DANGER)
        # A FAILED row still reads FAILED; the amber says it is the milder kind.
        self.result_tree.tag_configure("softfail", foreground=CAUTION)
        self.result_tree.tag_configure("odd", background=PANEL_ALT)
        r_scroll = ttk.Scrollbar(result_wrap, orient="vertical", command=self.result_tree.yview)
        self.result_tree.configure(yscrollcommand=r_scroll.set)
        self.result_tree.grid(row=0, column=0, sticky="nsew")
        r_scroll.grid(row=0, column=1, sticky="ns")
        result_wrap.rowconfigure(0, weight=1)
        result_wrap.columnconfigure(0, weight=1)

        # The journal records behind the verdict.
        grid_panel = RoundPanel(split, fill=PANEL, inset=10, width=700, height=220)
        split.add(grid_panel, weight=3)
        grid_wrap = grid_panel.body
        columns = ("when", "file", "reasons", "usn")
        self.usn_tree = ttk.Treeview(
            grid_wrap, columns=columns, show="headings", style="Log.Treeview", selectmode="extended"
        )
        for key, text, width, stretch in (
            ("when", "changed", 132, False),
            ("file", "file", 168, False),
            ("reasons", "usn reasons", 300, True),
            ("usn", "usn", 78, False),
        ):
            self.usn_tree.heading(key, text=text, anchor="w")
            self.usn_tree.column(key, width=width, anchor="w", stretch=stretch, minwidth=52)
        self.usn_tree.tag_configure("alert", foreground=DANGER)
        self.usn_tree.tag_configure("warn", foreground=CAUTION)
        self.usn_tree.tag_configure("plain", foreground=MUTED)
        self.usn_tree.tag_configure("odd", background=PANEL_ALT)

        u_scroll = ttk.Scrollbar(grid_wrap, orient="vertical", command=self.usn_tree.yview)
        u_hscroll = ttk.Scrollbar(grid_wrap, orient="horizontal", command=self.usn_tree.xview)
        self.usn_tree.configure(yscrollcommand=u_scroll.set, xscrollcommand=u_hscroll.set)
        self.usn_tree.grid(row=0, column=0, sticky="nsew")
        u_scroll.grid(row=0, column=1, sticky="ns")
        u_hscroll.grid(row=1, column=0, sticky="ew")
        grid_wrap.rowconfigure(0, weight=1)
        grid_wrap.columnconfigure(0, weight=1)

        self._reset_bypass_view()
        return win

    def _close_bypass_window(self) -> None:
        """Stop any running scan before the window holding its widgets goes."""
        self._stop_flag = True
        win = getattr(self, "bypass_window", None)
        self.bypass_window = None
        if win is not None and win.winfo_exists():
            win.destroy()

    def _bypass_button_pressed(self) -> None:
        """Open the window, then start the scan."""
        self._open_bypass_window()
        self._run_bypass_check()

    def _reset_bypass_view(self) -> None:
        if not self._bypass_live():
            return
        tree = self.result_tree
        tree.delete(*tree.get_children())
        self.bypass_facts.configure(
            text="Reads the NTFS USN journal for the Roblox executables and log files."
        )
        if os.name != "nt":
            self._set_banner("UNAVAILABLE", FAINT)
            tree.insert("", "end", values=("windows only", "FAILED", "The USN journal only exists on Windows."), tags=("fail",))
        elif not is_admin():
            self._set_banner("NEEDS ADMINISTRATOR", CAUTION)
            tree.insert(
                "", "end",
                values=("administrator rights", "FAILED",
                        "Reading the journal opens the raw volume, which Windows only allows "
                        "an elevated process. Elevation is asked for at launch; "
                        "Tools > Restart as administrator asks again."),
                tags=("softfail",),
            )
        else:
            self._set_banner("NOT RUN", FAINT)
            tree.insert("", "end", values=("ready", "", "Press Run check."), tags=("pass",))

    def _set_banner(self, text: str, colour: str) -> None:
        if self._bypass_live():
            self.bypass_banner.configure(text=text, foreground=colour)

    def _bypass_live(self) -> bool:
        """True when the window and its widgets still exist."""
        win = getattr(self, "bypass_window", None)
        return win is not None and win.winfo_exists()

    def _exe_targets(self) -> list[str]:
        """Which executables the check reports on: the defaults, plus any the
        loaded log names itself."""
        names = list(DEFAULT_TARGETS)
        for name in executables_in(self.session):
            if name not in names:
                names.append(name)
        return names

    # -- the scan -------------------------------------------------------
    def _run_bypass_check(self) -> None:
        if self._scan_thread is not None and self._scan_thread.is_alive():
            return
        self._open_bypass_window()
        if os.name != "nt":
            messagebox.showinfo(APP_NAME, "The USN journal only exists on Windows.")
            return
        if not is_admin():
            # Elevation is asked for once, at launch. Pressing a button is not
            # the moment to throw a UAC prompt in front of the window and
            # restart the session, so the check just reports why it cannot run.
            self._set_banner("FAILED  -  not running as administrator", DANGER)
            if self._bypass_live():
                tree = self.result_tree
                tree.delete(*tree.get_children())
                tree.insert(
                    "", "end",
                    values=(
                        "administrator rights", "FAILED",
                        "The USN journal can only be read by an elevated process, and this "
                        "one is not. Tools > Restart as administrator, or start the program "
                        "again and accept the prompt.",
                    ),
                    tags=("fail",),
                )
            return

        targets = self._exe_targets()
        wanted = {name.lower() for name in targets}
        # The logs are always checked, whichever executable is picked: wiping
        # a session log is the cheapest way to hide what the log would say.
        keep = lambda name: name in wanted or is_roblox_log_name(name)
        volume = self.volume_var.get()

        self._stop_flag = False
        self.scan_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.bypass_progress.configure(value=0, maximum=1000)
        self.bypass_status.configure(text="starting...")

        def worker() -> None:
            try:
                info = query_journal(volume)
                records = read_journal(
                    volume,
                    name_filter=keep,
                    progress=lambda scanned, done: self._scan_queue.append(("progress", scanned, done)),
                    should_stop=lambda: self._stop_flag,
                )
            except UsnError as exc:
                self._scan_queue.append(("error", str(exc), exc.needs_admin))
                return
            except Exception as exc:  # pragma: no cover - defensive
                self._scan_queue.append(("error", f"{type(exc).__name__}: {exc}", False))
                return
            self._scan_queue.append(("done", info, records, targets))

        import threading

        self._scan_thread = threading.Thread(target=worker, daemon=True)
        self._scan_thread.start()
        self.after(120, self._drain_scan_queue)

    def _stop_bypass_check(self) -> None:
        if self._scan_thread is not None and self._scan_thread.is_alive():
            self._stop_flag = True
            if self._bypass_live():
                self.bypass_status.configure(text="stopping...")

    def _drain_scan_queue(self) -> None:
        """Move results from the scan thread onto the UI thread."""

        def drain() -> tuple[tuple | None, bool]:
            progress = None
            done = False
            while self._scan_queue:
                message = self._scan_queue.pop(0)
                if message[0] == "progress":
                    progress = message
                elif message[0] == "error":
                    self._scan_finished()
                    if self._bypass_live():
                        self.bypass_status.configure(text="failed")
                    messagebox.showerror(APP_NAME, message[1])
                    done = True
                elif message[0] == "done":
                    _, info, records, targets = message
                    self._scan_finished()
                    self._show_bypass_results(info, records, targets)
                    done = True
            return progress, done

        latest_progress, finished = drain()
        if finished:
            return
        if latest_progress is not None and self._bypass_live():
            _, scanned, fraction = latest_progress
            self.bypass_progress.configure(value=int(fraction * 1000))
            self.bypass_status.configure(text=f"{scanned:,} journal records read")
        alive = self._scan_thread is not None and self._scan_thread.is_alive()
        if alive:
            self.after(120, self._drain_scan_queue)
            return
        # The thread may have posted its result between the drain above and
        # is_alive() returning False, so look once more before giving up.
        _, finished = drain()
        if not finished:
            self._scan_finished()
            if self._bypass_live():
                self.bypass_status.configure(text="stopped")

    def _scan_finished(self) -> None:
        if not self._bypass_live():
            return
        self.scan_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.bypass_progress.configure(value=0)

    def _show_bypass_results(
        self, info: dict, records: list[UsnRecord], targets: list[str]
    ) -> None:
        findings = analyze_journal(info, records, targets)
        alerts = sum(1 for f in findings if f.level == "ALERT")
        warns = sum(1 for f in findings if f.level == "WARN")
        if not self._bypass_live():
            return

        if alerts:
            self._set_banner(f"FAILED  -  {alerts} tampering indicator(s)", DANGER)
        elif warns:
            self._set_banner(f"FAILED  -  {warns} thing(s) worth a look", CAUTION)
        else:
            self._set_banner("PASSED  -  nothing touched these files", OK_GREEN)

        stamps = [r.timestamp for r in records if r.timestamp]
        facts = [
            f"volume {info['volume']}",
            f"journal {info['journal_id']:#x}",
            f"usn {info['first_usn']:,}-{info['next_usn']:,}",
            f"size {fmt_bytes(info['max_size'])}",
            f"{len(records):,} record(s) for {len(targets)} executable(s) + the log folder",
        ]
        if stamps:
            facts.append(
                f"history {fmt_time(min(stamps), with_date=True)} to "
                f"{fmt_time(max(stamps), with_date=True)}"
            )
        self.bypass_facts.configure(text="   ".join(facts))

        # One row per check: PASSED in green, FAILED in red (amber when it is
        # the milder "worth a look" kind rather than a hard indicator).
        tree = self.result_tree
        tree.delete(*tree.get_children())
        for n, finding in enumerate(findings):
            if finding.level == "ALERT":
                result, tag = "FAILED", "fail"
            elif finding.level == "WARN":
                result, tag = "FAILED", "softfail"
            else:
                result, tag = "PASSED", "pass"
            tags = [tag] + (["odd"] if n % 2 else [])
            tree.insert(
                "", "end", iid=f"fnd{n}",
                values=(finding.title, result, finding.detail),
                tags=tuple(tags),
            )
        if not records:
            tree.insert(
                "", "end", iid="fndnone",
                values=(
                    "journal mentions these files",
                    "PASSED",
                    "No journal records mention these executables or any Roblox log. That "
                    "is normal if they were installed, and the logs written, before the "
                    "journal's history begins.",
                ),
                tags=("pass",),
            )

        usn = self.usn_tree
        usn.delete(*usn.get_children())
        ordered = sorted(
            records, key=lambda r: (r.timestamp or datetime.min.replace(tzinfo=timezone.utc)), reverse=True
        )
        for n, record in enumerate(ordered[:5000]):
            if record.reason & (REASON_GONE | 0x00000004):
                tag = "alert"
            elif record.suspect:
                tag = "warn"
            else:
                tag = "plain"
            tags = [tag] + (["odd"] if n % 2 else [])
            usn.insert(
                "",
                "end",
                iid=f"usn{n}",
                values=(
                    fmt_time(record.timestamp, with_date=True),
                    record.name,
                    ", ".join(record.reasons) or "-",
                    f"{record.usn:,}",
                ),
                tags=tuple(tags),
            )
        self.bypass_status.configure(
            text=f"{len(records):,} records  -  {alerts} alert(s), {warns} warning(s)"
        )

    def _restart_as_admin(self) -> None:
        """Ask for elevation now - the one UAC prompt a session can raise.

        The program already asked at launch; this is for when that was turned
        down and the Bypass Check is wanted after all.
        """
        if os.name != "nt":
            messagebox.showinfo(APP_NAME, "Administrator only means something on Windows.")
            return
        if is_admin():
            messagebox.showinfo(APP_NAME, "Already running as administrator.")
            return
        if relaunch_as_admin(["--no-admin"]):
            self.destroy()
            return
        messagebox.showwarning(
            APP_NAME, "Windows turned the elevation request down, so nothing changed."
        )

    def _show_about(self) -> None:
        messagebox.showinfo(
            APP_NAME,
            f"{APP_NAME} {VERSION}\n\n"
            "Reads Roblox client logs and the NTFS USN journal.\n\n"
            "Log folder:\n"
            f"{self.directory}\n\n"
            f"Running as administrator: {'yes' if is_admin() else 'no'}",
        )

    def _clear_filters(self) -> None:
        self.search_var.set("")
        self.regex_var.set(False)
        self.level_var.set(LEVEL_FILTERS[0][0])
        self.script_var.set(False)
        self.noise_var.set(False)
        self._apply_filters()

    def _bind_keys(self) -> None:
        self.bind("<F5>", lambda _e: self.refresh_sessions())
        self.bind("<Control-f>", lambda _e: (self.search_entry.focus_set(), "break")[1])
        self.bind("<Control-s>", lambda _e: self._save_view())
        self.bind("<Control-c>", lambda _e: self._copy(raw=False))
        self.bind("<Escape>", lambda _e: self.search_var.set(""))

    # -- session list ---------------------------------------------------
    def refresh_sessions(self) -> None:
        keep = self._selected_path()
        self.files = find_logs(self.directory, include_crash_handler=True)
        self.session_tree.delete(*self.session_tree.get_children())
        if not self.files:
            self._set_status(f"No .log files in {self.directory}")
            self._show_empty_overview()
            return

        for path in self.files:
            session = self._session_for(path)
            if session is None:
                continue
            tags: list[str] = []
            if session.kind == "CrashHandler":
                tags.append("crash")
            elif session.error_count:
                tags.append("errors")
            else:
                tags.append("clean")
            when = session.start_time
            label = fmt_time(when, with_date=True, millis=False) if when else path.name[:19]
            if session.kind == "CrashHandler":
                label += "  (crash handler)"
            self.session_tree.insert(
                "",
                "end",
                iid=str(path),
                values=(
                    label,
                    fmt_duration(session.duration),
                    session.error_count or "",
                ),
                tags=tuple(tags),
            )

        target = keep if (keep and keep in {str(p) for p in self.files}) else None
        if target is None:
            # Nothing chosen yet, or what was chosen is gone: an empty pane,
            # not a card telling you to choose.
            self.overview.clear()
            self._wrap_labels = []
            self._set_status(f"{len(self.files)} session(s)")
            return
        self.session_tree.selection_set(target)
        self.session_tree.see(target)

    def _selected_path(self) -> str | None:
        selection = self.session_tree.selection()
        return selection[0] if selection else None

    def _session_selected(self, _event=None) -> None:
        path = self._selected_path()
        if not path:
            return
        self.load_session(Path(path))

    # -- loading --------------------------------------------------------
    def _session_for(self, path: Path) -> Session | None:
        """Parse *path*, reusing the last parse while the file is unchanged."""
        try:
            stat = path.stat()
        except OSError:
            return None
        stamp = (stat.st_mtime, stat.st_size)
        cached = self._cache.get(str(path))
        if cached is not None and cached[0] == stamp:
            return cached[1]
        try:
            session = Session.load(path)
        except OSError:
            return None
        if len(self._cache) > 60:
            self._cache.clear()
        self._cache[str(path)] = (stamp, session)
        return session

    def load_session(self, path: Path, keep_view: bool = False) -> None:
        session = self._session_for(path)
        if session is None:
            messagebox.showerror(APP_NAME, f"Could not read {path.name}.")
            return
        self.session = session
        self._follow_stamp = self._cache.get(str(path), (None, None))[0]


        self._render_overview(session)
        self._apply_filters(keep_view=keep_view)
        self.title(f"{APP_NAME} - {path.name}")

    # -- overview -------------------------------------------------------
    def _show_empty_overview(self) -> None:
        self.overview.clear()
        self._wrap_labels = []
        card = Card(self.overview.inner, padding=22)
        card.pack(fill="x", padx=18, pady=18)
        tk.Label(
            card.body,
            text="No Roblox logs found",
            background=PANEL,
            foreground=FG,
            font=(self.ui_font, 15, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            card.body,
            text=str(self.directory),
            background=PANEL,
            foreground=MUTED,
            font=(self.mono, 9),
            anchor="w",
        ).pack(fill="x", pady=(8, 12))
        tk.Label(
            card.body,
            text=(
                "Roblox writes a log each time it launches and keeps only the most recent "
                "ones. Play once and press Refresh, or pick another folder."
            ),
            background=PANEL,
            foreground=MUTED,
            font=(self.ui_font, 10),
            anchor="w",
            justify="left",
            wraplength=560,
        ).pack(fill="x")

    # -- overview building blocks ---------------------------------------
    def _card(self, title: str = "") -> Card:
        """A titled panel in the overview stack."""
        card = Card(self.overview.inner)
        card.pack(fill="x", padx=18, pady=(0, 14))
        if title:
            tk.Label(
                card.body,
                text=title.upper(),
                background=PANEL,
                foreground=FAINT,
                font=(self.ui_font, 8, "bold"),
                anchor="w",
            ).pack(fill="x", pady=(0, 12))
        return card

    def _wrapping_label(self, parent: tk.Misc, text: str, **kwargs) -> tk.Label:
        """A label that re-wraps when the window is resized."""
        label = tk.Label(
            parent,
            text=text,
            background=PANEL,
            anchor="w",
            justify="left",
            wraplength=self._wrap_width(),
            **kwargs,
        )
        self._wrap_labels.append(label)
        return label

    def _wrap_width(self) -> int:
        width = self.overview.canvas.winfo_width()
        return max(280, (width or 900) - 190)

    def _rewrap(self, _event=None) -> None:
        width = self._wrap_width()
        for label in list(self._wrap_labels):
            try:
                label.configure(wraplength=width)
            except tk.TclError:  # destroyed on the next render
                self._wrap_labels.remove(label)

    def _kv(self, parent: tk.Misc, label: str, value: str, colour: str = FG, mono: bool = False):
        if not value:
            return
        row = tk.Frame(parent, background=PANEL)
        row.pack(fill="x", pady=2)
        tk.Label(
            row,
            text=label,
            background=PANEL,
            foreground=FAINT,
            font=(self.ui_font, 9),
            width=15,
            anchor="w",
        ).pack(side="left", anchor="n")
        self._wrapping_label(
            row, value, foreground=colour, font=(self.mono, 9) if mono else (self.ui_font, 10)
        ).pack(side="left", fill="x", expand=True)

    def _render_overview(self, session: Session) -> None:
        self.overview.clear()
        self._wrap_labels = []
        host = self.overview.inner

        # Title block.
        head = tk.Frame(host, background=BG)
        head.pack(fill="x", padx=18, pady=(18, 14))
        tk.Label(
            head,
            text=f"{session.kind} session",
            background=BG,
            foreground=FG,
            font=(self.ui_font, 17, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            head,
            text=session.path.name,
            background=BG,
            foreground=FAINT,
            font=(self.mono, 9),
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        # Stat chips, the row of boxes detect.ac puts under its headings.
        chips = tk.Frame(host, background=BG)
        chips.pack(fill="x", padx=18, pady=(0, 16))
        stats = [
            ("duration", fmt_duration(session.duration), FG),
            ("lines", f"{len(session.entries):,}", FG),
            ("errors", str(session.error_count), DANGER if session.error_count else FG),
            ("warnings", str(session.warn_count), CAUTION if session.warn_count else FG),
            ("joined", str(len(session.joins)), ACCENT if session.joins else FG),
        ]
        for label, value, colour in stats:
            Chip(chips, label, value, ui_font=self.ui_font, colour=colour).pack(
                side="left", padx=(0, 10)
            )

        # Session card.
        card = self._card("session")
        self._kv(card.body, "started", fmt_time(session.start_time, with_date=True) + "  local")
        self._kv(card.body, "client", session.version, mono=True)
        who = session.player_label
        if session.user_id:
            who = f"{who}   id {session.user_id}" if who else f"id {session.user_id}"
        self._kv(card.body, "player", who)
        hardware = session.gpu
        if session.vram_mb:
            hardware = (
                f"{hardware}   {session.vram_mb} MB VRAM" if hardware else f"{session.vram_mb} MB VRAM"
            )
        if session.ram_mb:
            hardware = f"{hardware}   {session.ram_mb} MB RAM"
        self._kv(card.body, "gpu", hardware)
        self._kv(card.body, "cpu", session.cpu)
        self._kv(card.body, "window", session.resolution, mono=True)
        self._kv(card.body, "peak memory", fmt_bytes(session.peak_memory_bytes))
        self._kv(
            card.body,
            "file",
            f"{fmt_bytes(session.path.stat().st_size if session.path.exists() else 0)}",
        )
        self._kv(card.body, "fsm history", session.session_history, mono=True)
        if not session.torn_down and session.kind != "CrashHandler":
            warn = tk.Frame(card.body, background=PANEL)
            warn.pack(fill="x", pady=(12, 0))
            badge = tk.Canvas(warn, width=74, height=20, background=PANEL, highlightthickness=0)
            badge.pack(side="left", anchor="n")
            pill(badge, 1, 0, "NO EXIT", CAUTION, self.ui_font)
            self._wrapping_label(
                warn,
                "No clean shutdown in this log - a crash, a kill, or still running.",
                foreground=CAUTION,
                font=(self.ui_font, 10),
            ).pack(side="left", fill="x", expand=True, padx=(10, 0))

        # Experiences joined.
        if session.joins:
            card = self._card(f"experiences joined ({len(session.joins)})")
            for n, join in enumerate(session.joins, start=1):
                row = tk.Frame(card.body, background=PANEL)
                row.pack(fill="x", pady=(0, 12) if n < len(session.joins) else 0)
                top = tk.Frame(row, background=PANEL)
                top.pack(fill="x")
                tk.Label(
                    top,
                    text=f"{n}.",
                    background=PANEL,
                    foreground=FAINT,
                    font=(self.mono, 9),
                    width=3,
                    anchor="w",
                ).pack(side="left")
                tk.Label(
                    top,
                    text=fmt_time(join.joined_at),
                    background=PANEL,
                    foreground=MUTED,
                    font=(self.mono, 9),
                ).pack(side="left", padx=(0, 12))
                if join.place_id:
                    link = tk.Label(
                        top,
                        text=join.place_id,
                        background=PANEL,
                        foreground=ACCENT,
                        font=(self.ui_font, 10, "bold"),
                        cursor="hand2",
                    )
                    link.pack(side="left")
                    url = join.place_url
                    link.bind("<Button-1>", lambda _e, u=url: webbrowser.open(u))
                    link.bind("<Enter>", lambda e: e.widget.configure(foreground=ACCENT_SOFT))
                    link.bind("<Leave>", lambda e: e.widget.configure(foreground=ACCENT))
                tk.Label(
                    top,
                    text=f"   {fmt_duration(join.duration)}",
                    background=PANEL,
                    foreground=FG,
                    font=(self.ui_font, 10),
                ).pack(side="left")
                if join.leave_reason:
                    tk.Label(
                        top,
                        text=f"   {join.leave_reason}",
                        background=PANEL,
                        foreground=FAINT,
                        font=(self.ui_font, 9),
                    ).pack(side="left")
                detail = []
                if join.server_ip:
                    detail.append(
                        f"server {join.server_ip}" + (f":{join.port}" if join.port else "")
                    )
                if join.udmux_ip:
                    detail.append(f"udmux {join.udmux_ip}")
                if join.join_time:
                    detail.append(f"join {join.join_time:.2f}s")
                if join.referral:
                    detail.append(f"via {join.referral}")
                if join.universe_id:
                    detail.append(f"universe {join.universe_id}")
                if join.job_id:
                    detail.append(f"job {join.job_id}")
                if detail:
                    self._wrapping_label(
                        row,
                        "   ".join(detail),
                        foreground=FAINT,
                        font=(self.mono, 8),
                    ).pack(fill="x", padx=(24, 0), pady=(3, 0))

        # Problems.
        problems = session.problems("WARN")
        groups = session.rollup(problems) if problems else []
        card = self._card(
            f"problems ({len(problems)} lines, {len(groups)} distinct)" if groups else "problems"
        )
        if not groups:
            tk.Label(
                card.body,
                text="Nothing above warning level.",
                background=PANEL,
                foreground=LEVEL_FG["INFO"],
                font=(self.ui_font, 10),
                anchor="w",
            ).pack(fill="x")
        for group in groups[:25]:
            example: Entry = group["example"]
            colour = LEVEL_FG.get(group["severity"], FG)
            row = tk.Frame(card.body, background=PANEL)
            row.pack(fill="x", pady=(0, 11))
            badge = tk.Canvas(row, width=62, height=20, background=PANEL, highlightthickness=0)
            badge.pack(side="left", anchor="n")
            pill(badge, 1, 0, group["severity"], colour, self.ui_font)
            body = tk.Frame(row, background=PANEL)
            body.pack(side="left", fill="x", expand=True, padx=(10, 0))
            meta = tk.Frame(body, background=PANEL)
            meta.pack(fill="x")
            if group["count"] > 1:
                tk.Label(
                    meta,
                    text=f"x{group['count']}",
                    background=PANEL,
                    foreground=FAINT,
                    font=(self.mono, 9),
                ).pack(side="left", padx=(0, 10))
            tk.Label(
                meta,
                text=group["channel"],
                background=PANEL,
                foreground=SCRIPT if example.is_script else MUTED,
                font=(self.ui_font, 9),
            ).pack(side="left")
            self._wrapping_label(
                body, example.one_line, foreground=FG, font=(self.ui_font, 10)
            ).pack(fill="x", pady=(2, 0))
        if len(groups) > 25:
            tk.Label(
                card.body,
                text=f"and {len(groups) - 25} more distinct problems - the Log tab has them all.",
                background=PANEL,
                foreground=FAINT,
                font=(self.ui_font, 9),
                anchor="w",
            ).pack(fill="x")
        if session.benign_warn_count:
            tk.Label(
                card.body,
                text=(
                    f"{session.benign_warn_count} routine startup warnings "
                    "(RobloxStarter, Systray, flag fetching) are not counted here."
                ),
                background=PANEL,
                foreground=FAINT,
                font=(self.ui_font, 9),
                anchor="w",
            ).pack(fill="x", pady=(8, 0))

        tk.Frame(host, background=BG, height=10).pack(fill="x")
        self._rewrap()

    # -- filtering ------------------------------------------------------
    def _schedule_filter(self) -> None:
        if self._filter_job is not None:
            self.after_cancel(self._filter_job)
        self._filter_job = self.after(180, self._apply_filters)

    def _min_rank(self) -> int:
        label = self.level_var.get()
        for name, level in LEVEL_FILTERS:
            if name == label:
                return LEVEL_RANK[level]
        return 0

    def _apply_filters(self, keep_view: bool = False) -> None:
        self._filter_job = None
        if self.session is None:
            return
        needle = self.search_var.get().strip()
        pattern = None
        if needle and self.regex_var.get():
            try:
                pattern = re.compile(needle, re.IGNORECASE)
            except re.error as exc:
                self._set_status(f"Bad regex: {exc}")
                return
        lowered = needle.lower()
        want = self._min_rank()
        show_noise = self.noise_var.get()
        scripts_only = self.script_var.get()

        visible, hidden_noise = filter_entries(
            self.session.entries,
            min_rank=want,
            needle=lowered,
            pattern=pattern,
            show_noise=show_noise,
            scripts_only=scripts_only,
        )
        self.visible = visible
        self._fill_log_tree(keep_view=keep_view)

        errors = sum(1 for e in visible if e.rank >= LEVEL_RANK["ERROR"])
        warns = sum(1 for e in visible if e.severity == "WARN")
        bits = [
            f"{len(visible):,} of {len(self.session.entries):,} lines",
            f"{errors} errors",
            f"{warns} warnings",
        ]
        if hidden_noise and not show_noise:
            bits.append(f"{hidden_noise} engine-noise lines hidden")
        self._set_status("     ".join(bits))

    def _fill_log_tree(self, keep_view: bool = False) -> None:
        tree = self.log_tree
        first = tree.yview()[0] if keep_view else 0.0
        tree.delete(*tree.get_children())
        self.row_entries.clear()
        for n, entry in enumerate(self.visible):
            tags = [entry.severity]
            if is_benign_warning(entry):
                # Roblox logs its whole startup at Warning level. Colouring
                # those yellow turns the screen yellow and makes real warnings
                # disappear, so they are dimmed. The severity column still
                # reads "warn" - nothing is re-levelled.
                tags = ["benign"]
            elif entry.is_script and entry.rank < LEVEL_RANK["WARN"]:
                tags = ["script"]
            if n % 2:
                tags.append("odd")
            iid = str(entry.index)
            tree.insert(
                "",
                "end",
                iid=iid,
                values=(
                    fmt_time(entry.timestamp),
                    entry.one_line,
                ),
                tags=tuple(tags),
            )
            self.row_entries[iid] = entry
        if keep_view:
            tree.yview_moveto(first)
        self._clear_detail()

    # -- detail pane ----------------------------------------------------
    def _clear_detail(self) -> None:
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", "Select a line to see it in full.", "key")
        self.detail.configure(state="disabled")

    def _row_selected(self, _event=None) -> None:
        selection = self.log_tree.selection()
        if not selection:
            return
        entry = self.row_entries.get(selection[0])
        if entry is None:
            return
        self.detail.configure(state="normal")
        self.detail.delete("1.0", "end")
        self.detail.insert("end", f"{entry.severity}", f"lv-{entry.severity}")
        self.detail.insert("end", f"   {entry.channel or '-'}", "key")
        when = fmt_time(entry.timestamp, with_date=True)
        if when:
            self.detail.insert("end", f"   {when}", "key")
        if entry.uptime is not None:
            self.detail.insert("end", f"   +{entry.uptime:.3f}s", "key")
        if entry.thread:
            self.detail.insert("end", f"   thread {entry.thread}", "key")
        self.detail.insert("end", f"   line {entry.line_no}\n\n", "key")
        self.detail.insert("end", entry.text, "body")
        self.detail.configure(state="disabled")
        self.detail.yview_moveto(0)

    # -- actions --------------------------------------------------------
    def _selected_entries(self) -> list[Entry]:
        return [self.row_entries[iid] for iid in self.log_tree.selection() if iid in self.row_entries]

    def _copy(self, raw: bool) -> None:
        entries = self._selected_entries()
        if not entries:
            return
        payload = "\n".join(e.raw if raw else e.text for e in entries)
        self.clipboard_clear()
        self.clipboard_append(payload)
        self._set_status(f"Copied {len(entries)} line(s) to the clipboard")

    def _copy_all(self) -> None:
        if not self.visible:
            return
        self.clipboard_clear()
        self.clipboard_append(self._render_visible())
        self._set_status(f"Copied {len(self.visible):,} line(s) to the clipboard")

    def _show_context_menu(self, event) -> None:
        row = self.log_tree.identify_row(event.y)
        if row and row not in self.log_tree.selection():
            self.log_tree.selection_set(row)
        self.menu.tk_popup(event.x_root, event.y_root)

    def _render_visible(self) -> str:
        lines = []
        for entry in self.visible:
            when = fmt_time(entry.timestamp) or "            "
            lines.append(
                f"{when}  {entry.severity:<5}  {(entry.channel_short or '-'):<24}  {entry.one_line}"
            )
        return "\n".join(lines)

    def _save_view(self) -> None:
        if not self.visible or self.session is None:
            return
        suggested = f"{self.session.path.stem}-filtered.txt"
        target = filedialog.asksaveasfilename(
            parent=self,
            title="Save the lines currently shown",
            initialfile=suggested,
            defaultextension=".txt",
            filetypes=[("Text file", "*.txt"), ("Log file", "*.log"), ("All files", "*.*")],
        )
        if not target:
            return
        try:
            Path(target).write_text(self._render_visible() + "\n", encoding="utf-8")
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Could not save:\n{exc}")
            return
        self._set_status(f"Saved {len(self.visible):,} lines to {target}")

    def _open_folder(self) -> None:
        if not self.directory.is_dir():
            messagebox.showinfo(APP_NAME, f"{self.directory} does not exist yet.")
            return
        try:
            if sys.platform == "win32":
                os.startfile(self.directory)  # noqa: S606 - opening a folder for the user
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(self.directory)])
            else:
                subprocess.Popen(["xdg-open", str(self.directory)])
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Could not open the folder:\n{exc}")

    def _choose_folder(self) -> None:
        chosen = filedialog.askdirectory(
            parent=self, title="Folder holding Roblox logs", initialdir=str(self.directory)
        )
        if not chosen:
            return
        self.directory = Path(chosen)
        self.refresh_sessions()

    # -- live follow ----------------------------------------------------
    def _follow_toggled(self) -> None:
        if self.follow_var.get():
            newest = find_logs(self.directory, include_crash_handler=False)
            if newest:
                self.session_tree.selection_set(str(newest[0]))
            self._set_status("Following the newest session - new lines appear as Roblox writes them")

    def _poll(self) -> None:
        try:
            if self.follow_var.get():
                self._poll_once()
        finally:
            self.after(self.POLL_MS, self._poll)

    def _poll_once(self) -> None:
        candidates = find_logs(self.directory, include_crash_handler=False)
        if not candidates:
            return
        newest = candidates[0]
        if self.session is None or newest != self.session.path:
            self.refresh_sessions()
            self.session_tree.selection_set(str(newest))
            return
        try:
            stat = newest.stat()
        except OSError:
            return
        stamp = (stat.st_mtime, stat.st_size)
        if stamp == self._follow_stamp:
            return
        at_bottom = self.log_tree.yview()[1] > 0.999
        self.load_session(newest, keep_view=True)
        if at_bottom:
            children = self.log_tree.get_children()
            if children:
                self.log_tree.see(children[-1])

    # -- misc -----------------------------------------------------------
    def _set_status(self, text: str) -> None:
        self.status.configure(text=text)


def filter_entries(
    entries: Iterable[Entry],
    *,
    min_rank: int = 0,
    needle: str = "",
    pattern: re.Pattern[str] | None = None,
    channel: str | None = None,
    show_noise: bool = False,
    scripts_only: bool = False,
) -> tuple[list[Entry], int]:
    """Apply the toolbar's filters.

    Returns the entries to show and how many were dropped as engine noise, so
    the status bar can say what is being held back. *needle* is matched
    case-insensitively and is ignored when *pattern* is given.
    """
    visible: list[Entry] = []
    hidden_noise = 0
    for entry in entries:
        if entry.rank < min_rank:
            continue
        if scripts_only and not entry.is_script:
            continue
        if channel and (entry.channel_short or "-") != channel:
            continue
        if not show_noise and is_noise(entry):
            hidden_noise += 1
            continue
        if pattern is not None:
            if not pattern.search(entry.text) and not pattern.search(entry.channel):
                continue
        elif needle:
            if needle not in entry.text.lower() and needle not in entry.channel.lower():
                continue
        visible.append(entry)
    return visible, hidden_noise


def _shorten(text: str, room: int, tail: int = 34) -> str:
    """Shorten text but keep the end, where Roblox puts the failure reason."""
    if len(text) <= room:
        return text
    budget = room - 3
    head = budget - tail
    if head < 12:
        return text[:budget] + "..."
    return text[:head] + "..." + text[-tail:]


# =====================================================================
# Entry point
# =====================================================================


def _selftest(app: LogViewer) -> None:
    """Drive the window once so a build can be smoke-tested without a human."""
    report: list[str] = []

    def step_done(message: str) -> None:
        report.append(message)

    def run() -> None:
        # Nothing opens a session on its own now, so the test picks one - the
        # newest real gameplay log, the way follow mode does. The tree reports
        # the selection through a virtual event, so the queue has to be pumped
        # before the session is there to look at.
        players = [p for p in app.files if "crashhandler" not in p.name.lower()]
        if app.files:
            app.session_tree.selection_set(str((players or app.files)[0]))
        app.update()
        sessions = app.session_tree.get_children()
        step_done(f"sessions listed: {len(sessions)}")
        if sessions and app.session is not None:
            step_done(f"loaded: {app.session.path.name} ({len(app.session.entries)} entries)")
            step_done(f"rows shown: {len(app.log_tree.get_children())}")
            app.level_var.set("Errors only")
            app._apply_filters()
            step_done(f"errors only: {len(app.visible)} lines")
            app.level_var.set("Everything")
            app.search_var.set("Joining game")
            app._apply_filters()
            step_done(f"search 'Joining game': {len(app.visible)} lines")
            app.search_var.set("")
            app.regex_var.set(True)
            app.search_var.set(r"place \d+")
            app._apply_filters()
            step_done(f"regex 'place \\d+': {len(app.visible)} lines")
            app.regex_var.set(False)
            app.search_var.set("")
            app._apply_filters()
            rows = app.log_tree.get_children()
            if rows:
                app.log_tree.selection_set(rows[0])
                app._row_selected()
                step_done("detail pane filled: " + str(bool(app.detail.get("1.0", "end").strip())))
            app.notebook.select(0)
            app.update_idletasks()
            cards = [w for w in app.overview.inner.winfo_children()]
            step_done(f"overview blocks: {len(cards)}, wrapping labels: {len(app._wrap_labels)}")
            # A collapsed card would be a layout bug the eye would catch; check
            # the drawn shapes have real height and the rounded rect exists.
            sizes = [
                (type(c).__name__, c.canvas.winfo_reqheight())
                for c in cards
                if isinstance(c, Card)
            ]
            step_done(f"card heights: {sizes}")
            shapes = [c._shape is not None for c in cards if isinstance(c, Card)]
            step_done(f"cards with a drawn panel: {sum(shapes)}/{len(shapes)}")
            chips = [c for c in cards if isinstance(c, tk.Frame) and not isinstance(c, Card)]
            step_done(f"non-card blocks (title, chips, spacer): {len(chips)}")
            # The wheel is dispatched by pointer position, so aim at a card.
            app.notebook.select(0)
            app.update_idletasks()
            # A short log fills less than the window, so stretch the scroll
            # region and start mid-way to give the wheel somewhere to go. No
            # update_idletasks until it has been read: the card stack's own
            # <Configure> puts the real region back.
            app.overview.canvas.configure(scrollregion=(0, 0, 0, 4000))
            app.overview.canvas.yview_moveto(0.5)
            # Aim inside the viewport, where a card - not the bare canvas - is
            # what the pointer is actually over.
            wheel = type("E", (), {
                "delta": -120,
                "widget": app.log_tree,  # focus is elsewhere in the same window
                "x_root": app.overview.canvas.winfo_rootx() + 40,
                "y_root": app.overview.canvas.winfo_rooty() + 40,
            })()
            hit = app.overview._over_area(wheel.x_root, wheel.y_root)
            before = app.overview.canvas.yview()[0]
            app.overview._wheel(wheel)
            after = app.overview.canvas.yview()[0]
            step_done(
                f"overview wheel over a card: hit={hit}, {before:.3f} -> {after:.3f} "
                f"(moved: {after > before})"
            )
            app.update_idletasks()
            app.notebook.select(1)
            app.noise_var.set(True)
            app._apply_filters()
            step_done(f"with noise: {len(app.visible)} lines")
            step_done(f"menu sections: {list(app._menus)}")
            # Exercise the menu wiring without posting anything: entries that
            # open a dialog would block, so only the safe ones are invoked.
            def entry_index(menu_name: str, label: str) -> int:
                """Real menu index of *label* - separators occupy indices too."""
                menu = app._menus[menu_name]
                for i in range(menu.index("end") + 1):
                    if menu.type(i) != "separator" and menu.entrycget(i, "label") == label:
                        return i
                raise KeyError(f"{menu_name} has no entry {label!r}")

            step_done(f"menu entries: {app.mainmenu.index('end') + 1} in one dropdown")
            app._menus["View"].invoke(entry_index("View", "Log"))
            step_done(f"View > Log selected tab {app.notebook.index(app.notebook.select())}")
            app._menus["View"].invoke(entry_index("View", "Bypass Check"))
            app.update_idletasks()
            step_done(f"View > Bypass Check opened a window: {app._bypass_live()}")
            app.search_var.set("zzz")
            app._apply_filters()
            blanked = len(app.visible)
            app._menus["Filter"].invoke(entry_index("Filter", "Clear filters"))
            step_done(f"Filter > Clear filters: {blanked} lines -> {len(app.visible)}")
            app._post_menu()
            app.update_idletasks()
            step_done(f"menu button opens the dropdown: {app.mainmenu.winfo_viewable()}")
            app.mainmenu.unpost()
            tabs = [app.notebook.tab(t, "text") for t in app.notebook.tabs()]
            step_done(f"tabs: {', '.join(tabs)}")
            cols = [app.log_tree.heading(c, "text") for c in app.log_tree.cget("columns")]
            step_done(f"log columns: {cols}")
            step_done(f"volume picker shown: {hasattr(app, 'volume_box')} for {ntfs_volumes()}")
            step_done(f"bypass targets: {len(app._exe_targets())}")
            app._open_bypass_window()
            app.update_idletasks()
            banner = app.bypass_banner.cget("text")
            rows = [app.result_tree.item(i, "values") for i in app.result_tree.get_children()]
            step_done(f"bypass window: banner {banner!r}, {len(rows)} result row(s)")
            step_done(f"result columns: {[app.result_tree.heading(c, 'text') for c in ('check', 'result', 'detail')]}")
            app._close_bypass_window()
            step_done(f"bypass window closed: {not app._bypass_live()}")
            step_done(
                f"admin: {is_admin()} | elevation declined: {ELEVATION_DECLINED}"
                f" | ntfs volumes: {ntfs_volumes()}"
            )
            spot = app.bypass_button.place_info()
            step_done(
                f"bypass button placed at relx {spot.get('relx')} ({spot.get('anchor')}), "
                f"x={app.bypass_button.winfo_x()} of {app.bypass_button.master.winfo_width()}"
            )
            def count_panels(widget: tk.Misc) -> int:
                found = 1 if isinstance(widget, RoundPanel) else 0
                for child in widget.winfo_children():
                    found += count_panels(child)
                return found

            step_done(
                f"rounded panels: {count_panels(app)}, "
                f"search field rounded: {isinstance(app.search_field, RoundField)}, "
                f"buttons rounded: {isinstance(app.bypass_button, RoundButton)}"
            )
            app.notebook.select(1)
            if len(sessions) > 1:
                app.session_tree.selection_set(sessions[1])
                app._session_selected()
                step_done(f"second session: {app.session.path.name}")
        print("SELFTEST")
        for line in report:
            print("  -", line)
        app.destroy()

    app.after(400, run)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    directory: Path | None = None
    selftest = False
    no_admin = False
    tab = None
    tabs = {"overview": 0, "log": 1, "bypass": "bypass"}
    while argv:
        arg = argv.pop(0)
        if arg in {"--dir", "--folder"} and argv:
            directory = Path(argv.pop(0))
        elif arg == "--tab" and argv:
            name = argv.pop(0).lower()
            if name not in tabs:
                print(f"--tab must be one of: {', '.join(tabs)}")
                return 2
            tab = tabs[name]
        elif arg == "--selftest":
            selftest = True
        elif arg in {"--no-admin", "--no-elevate"}:
            no_admin = True
        elif arg in {"-h", "--help"}:
            print(__doc__)
            return 0
        elif arg in {"-v", "--version"}:
            print(f"{APP_NAME} {VERSION}")
            return 0
        else:
            print(f"Unknown argument: {arg}\n")
            print(__doc__)
            return 2

    if not selftest:
        hide_own_console()  # keep stdout for --selftest and the CLI flags
        if not no_admin and ensure_admin() == "relaunched":
            return 0  # the elevated copy carries on; this one is done
    app = LogViewer(directory)
    if tab is not None:
        if tab == "bypass":
            app.after(0, app._open_bypass_window)
        else:
            app.notebook.select(tab)
    if selftest:
        _selftest(app)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
