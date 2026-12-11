"""Parsing of Roblox client log files into structured entries and sessions."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

__all__ = [
    "LEVELS",
    "LEVEL_RANK",
    "Entry",
    "GameJoin",
    "Session",
    "default_log_dir",
    "find_logs",
    "resolve_session",
    "is_benign_warning",
    "signature",
]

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


def default_log_dir() -> Path:
    """The Roblox client log directory for the current user."""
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
        """Channel without its ``FLog::`` / ``DFLog::`` prefix."""
        return self.channel.split("::")[-1] if self.channel else ""

    @property
    def rank(self) -> int:
        return LEVEL_RANK.get(self.severity, 0)

    @property
    def is_script(self) -> bool:
        """True for messages produced by the experience's own Lua scripts."""
        return self.channel_short.startswith("Creator")

    @property
    def text(self) -> str:
        """Message plus continuation lines, joined with newlines."""
        if not self.continuation:
            return self.message
        return "\n".join([self.message, *self.continuation])

    @property
    def local_time(self) -> datetime | None:
        return self.timestamp.astimezone() if self.timestamp else None


# Channels that log routine startup chatter at Warning level. Their warnings are
# kept in the raw view but left out of problem rollups, where they drown out
# anything real.
BENIGN_WARN_CHANNELS = {
    "AppRemoteCheckStarterModule",
    "DataModelStarterModule",
    "FlagFetchingStarterModule",
    "RobloxStarter",
    "RobloxStarterNetworkStarterModule",
    "Systray",
    "UpdateController",
}


def is_benign_warning(entry: "Entry") -> bool:
    """True for a Warning-level line that is just engine bookkeeping."""
    return entry.severity == "WARN" and entry.channel_short in BENIGN_WARN_CHANNELS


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
    """Turn raw log lines into :class:`Entry` records.

    Lines that do not start with a timestamp are continuations of the record
    before them (Roblox embeds JSON blobs and command lines that way).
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
            # Header lines before the first timestamped record.
            channel = ""
            message = raw
            head = re.match(r"^\[(?P<channel>[^\]]*)\][ \t]?(?P<message>.*)$", raw)
            if head:
                channel = head.group("channel")
                message = head.group("message")
            index += 1
            current = Entry(
                index=index,
                line_no=line_no,
                raw=raw,
                channel=channel,
                severity="TRACE",
                message=message,
            )
            yield current
            continue

        if current is not None:
            pass  # already yielded; continuations were appended in place
        index += 1
        channel = match.group("channel") or ""
        severity, explicit = _severity_for(match.group("severity"), channel)
        message = match.group("message") or ""
        if match.group("severity") and not explicit:
            # Not a severity word after all (rare) - put it back on the message.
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

    # -- construction ---------------------------------------------------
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
        stamp = match.group("stamp")
        try:
            self.file_start = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            self.file_start = None

    # -- derived facts --------------------------------------------------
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
            self.joins[-1].leave_reason = "session ended" if self.torn_down else "still open / crashed"

    # -- summary helpers ------------------------------------------------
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

    def filter(
        self,
        *,
        min_level: str = "TRACE",
        channels: Iterable[str] = (),
        exclude_channels: Iterable[str] = (),
        pattern: re.Pattern[str] | None = None,
        script_only: bool = False,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[Entry]:
        want = LEVEL_RANK.get(min_level.upper(), 0)
        keep_channels = {c.lower() for c in channels}
        drop_channels = {c.lower() for c in exclude_channels}
        out: list[Entry] = []
        for entry in self.entries:
            if entry.rank < want:
                continue
            if script_only and not entry.is_script:
                continue
            short = entry.channel_short.lower()
            full = entry.channel.lower()
            if keep_channels and not any(c in short or c in full for c in keep_channels):
                continue
            if drop_channels and any(c == short or c == full for c in drop_channels):
                continue
            if pattern and not pattern.search(entry.text):
                continue
            if since and entry.timestamp and entry.timestamp < since:
                continue
            if until and entry.timestamp and entry.timestamp > until:
                continue
            out.append(entry)
        return out

    def problems(self, min_level: str = "WARN", *, include_benign: bool = False) -> list[Entry]:
        """Warnings and errors worth a human's attention."""
        entries = self.filter(min_level=min_level)
        if include_benign:
            return entries
        return [e for e in entries if not is_benign_warning(e)]

    @property
    def benign_warn_count(self) -> int:
        return sum(1 for e in self.entries if is_benign_warning(e))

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
        ordered = sorted(
            groups.values(),
            key=lambda g: (-LEVEL_RANK.get(g["severity"], 0), -g["count"]),
        )
        return ordered


_SIG_SUBS = (
    (re.compile(r"https?://\S+"), "<url>"),
    (re.compile(r"rbxassetid://\d+"), "rbxassetid://<id>"),
    (re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"), "<guid>"),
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
    directory: str | os.PathLike[str] | None = None,
    *,
    include_crash_handler: bool = True,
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


def resolve_session(
    selector: str | None,
    directory: str | os.PathLike[str] | None = None,
    *,
    include_crash_handler: bool = False,
) -> Path:
    """Turn a user-supplied selector into a log path.

    Accepts a path, ``latest``, a 1-based index from :func:`find_logs`, or a
    substring of the file name.
    """
    if selector:
        candidate = Path(selector)
        if candidate.is_file():
            return candidate
    files = find_logs(directory, include_crash_handler=include_crash_handler)
    if not files:
        base = Path(directory) if directory else default_log_dir()
        raise FileNotFoundError(f"no .log files found in {base}")
    if not selector or selector.lower() in {"latest", "last", "newest"}:
        return files[0]
    if selector.isdigit():
        index = int(selector)
        if 1 <= index <= len(files):
            return files[index - 1]
        raise FileNotFoundError(f"session {index} is out of range (1-{len(files)})")
    needle = selector.lower()
    matches = [p for p in files if needle in p.name.lower()]
    if not matches:
        all_files = find_logs(directory, include_crash_handler=True)
        matches = [p for p in all_files if needle in p.name.lower()]
    if not matches:
        raise FileNotFoundError(f"no log file matching {selector!r}")
    return matches[0]
