"""Command line interface: rlp."""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .html_report import write_report
from .parser import (
    LEVELS,
    Entry,
    Session,
    default_log_dir,
    find_logs,
    parse_lines,
    resolve_session,
)
from .render import (
    Painter,
    heading,
    is_noise,
    render_entries,
    render_entry,
    render_list,
    render_rollup,
    render_summary,
    supports_color,
    term_width,
)

_DURATION_RE = re.compile(r"^(?P<value>\d+(?:\.\d+)?)(?P<unit>[smhd])$")


def _parse_moment(text: str) -> datetime:
    """Accept ``10m``/``2h`` (ago) or an ISO timestamp."""
    match = _DURATION_RE.match(text.strip().lower())
    if match:
        value = float(match.group("value"))
        unit = match.group("unit")
        seconds = value * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
        return datetime.now(timezone.utc) - timedelta(seconds=seconds)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a duration like 10m or an ISO timestamp"
        ) from exc
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "session",
        nargs="?",
        help="log file path, index from `rlp list`, name fragment, or 'latest' (default)",
    )
    parser.add_argument("--dir", dest="directory", help="log directory (default: Roblox's own)")
    parser.add_argument("--utc", action="store_true", help="show timestamps in UTC, not local time")
    parser.add_argument("--no-color", dest="color", action="store_false", default=None, help="disable ANSI color")


def _add_filters(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-l",
        "--level",
        default="TRACE",
        choices=[level.lower() for level in LEVELS] + list(LEVELS),
        help="minimum severity to show (default: trace)",
    )
    parser.add_argument("-c", "--channel", action="append", default=[], help="only this channel (repeatable, substring ok)")
    parser.add_argument("-x", "--exclude", action="append", default=[], help="drop this channel (repeatable)")
    parser.add_argument("-g", "--grep", help="only lines matching this regex")
    parser.add_argument("-i", "--ignore-case", action="store_true", help="make --grep case-insensitive")
    parser.add_argument("--script", action="store_true", help="only messages from the experience's Lua scripts")
    parser.add_argument("--since", type=_parse_moment, help="only lines after this (e.g. 10m, 2h, ISO time)")
    parser.add_argument("--until", type=_parse_moment, help="only lines before this")


def _painter(args: argparse.Namespace) -> Painter:
    return Painter(supports_color(args.color))


def _load(args: argparse.Namespace) -> Session:
    """Resolve the session selector the same way `rlp list` numbers them."""
    path = resolve_session(args.session, args.directory, include_crash_handler=False)
    return Session.load(path)


def _filtered(session: Session, args: argparse.Namespace) -> list[Entry]:
    pattern = None
    if args.grep:
        pattern = re.compile(args.grep, re.IGNORECASE if args.ignore_case else 0)
    return session.filter(
        min_level=args.level.upper(),
        channels=args.channel,
        exclude_channels=args.exclude,
        pattern=pattern,
        script_only=args.script,
        since=args.since,
        until=args.until,
    )


def cmd_list(args: argparse.Namespace) -> int:
    paint = _painter(args)
    files = find_logs(args.directory, include_crash_handler=args.crash_handler)
    if not files:
        base = Path(args.directory) if args.directory else default_log_dir()
        print(f"No .log files in {base}")
        return 1
    files = files[: args.limit] if args.limit else files
    sessions = [(i, Session.load(path)) for i, path in enumerate(files, start=1)]
    print(render_list(sessions, paint, utc=args.utc))
    base = Path(args.directory) if args.directory else default_log_dir()
    print(paint(f"\n  {len(sessions)} log(s) in {base}", "\033[2m"))
    print(paint("  rlp summary 1   rlp show 1   rlp errors 1   rlp html 1 --open", "\033[2m"))
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    paint = _painter(args)
    session = _load(args)
    print(render_summary(session, paint, utc=args.utc))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    paint = _painter(args)
    session = _load(args)
    entries = _filtered(session, args)
    hidden = 0
    if not args.all:
        kept = [e for e in entries if not is_noise(e)]
        hidden = len(entries) - len(kept)
        entries = kept
    if args.tail:
        entries = entries[-args.tail :]
    if args.head:
        entries = entries[: args.head]
    if args.raw:
        for entry in entries:
            print(entry.raw)
            for line in entry.continuation:
                print(line)
        return 0
    if not args.bare:
        print(heading(f"  {session.path.name}", paint))
        print(paint(f"  {len(entries)} of {len(session.entries)} lines", "\033[2m"))
        print()
    print(
        render_entries(
            entries,
            paint,
            utc=args.utc,
            wrap=not args.no_wrap,
            show_thread=args.thread,
            show_continuation=not args.no_wrap,
        )
    )
    if hidden and not args.bare:
        print(paint(f"\n  {hidden} routine engine lines hidden - pass --all to include them", "\033[2m"))
    return 0


def cmd_errors(args: argparse.Namespace) -> int:
    paint = _painter(args)
    session = _load(args)
    level = "ERROR" if args.only_errors else "WARN"
    print(
        render_rollup(
            session,
            paint,
            min_level=level,
            limit=args.limit,
            utc=args.utc,
            include_benign=args.include_benign,
        )
    )
    return 0


def cmd_html(args: argparse.Namespace) -> int:
    session = _load(args)
    if args.output:
        out = Path(args.output)
    else:
        out = Path(os.environ.get("TEMP", ".")) / f"rlp-{session.path.stem}.html"
    write_report(session, out, utc=args.utc)
    print(f"Wrote {out}")
    if args.open:
        webbrowser.open(out.resolve().as_uri())
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    paint = _painter(args)
    directory = Path(args.directory) if args.directory else default_log_dir()
    width = term_width()
    pattern = re.compile(args.grep, re.IGNORECASE if args.ignore_case else 0) if args.grep else None
    want = args.level.upper()

    def newest() -> Path | None:
        files = find_logs(directory, include_crash_handler=False)
        return files[0] if files else None

    # An explicit selector pins the file; otherwise follow whatever is newest
    # and hop to the next session when Roblox starts one.
    explicit = bool(args.session)
    current = (
        resolve_session(args.session, args.directory, include_crash_handler=False)
        if explicit
        else newest()
    )
    if current is None:
        print(f"No logs yet in {directory} - start Roblox and this will pick it up.")
    handle = None
    pending = ""
    last_check = 0.0
    try:
        while True:
            if current is not None and handle is None:
                print(heading(f"  watching {current.name}", paint))
                handle = open(current, "r", encoding="utf-8", errors="replace")
                if not args.from_start:
                    handle.seek(0, os.SEEK_END)
            if handle is not None:
                chunk = handle.read()
                if chunk:
                    pending += chunk
                    lines = pending.split("\n")
                    pending = lines.pop()
                    for entry in parse_lines(lines):
                        if entry.rank < (LEVELS.index(want) if want in LEVELS else 0):
                            continue
                        if not args.all and is_noise(entry):
                            continue
                        if pattern and not pattern.search(entry.text):
                            continue
                        print(
                            render_entry(
                                entry,
                                paint,
                                width=width,
                                utc=args.utc,
                                wrap=True,
                                show_thread=args.thread,
                            ),
                            flush=True,
                        )
            now = time.time()
            if not explicit and now - last_check > 3:
                last_check = now
                candidate = newest()
                if candidate is not None and candidate != current:
                    if handle is not None:
                        handle.close()
                    handle = None
                    pending = ""
                    current = candidate
                    args.from_start = True  # a brand new session: show it all
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print()
        return 0
    finally:
        if handle is not None:
            handle.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rlp",
        description="Read Roblox client logs without going cross-eyed.",
        epilog="Run `rlp list` first; most commands take a session number from it.",
    )
    parser.add_argument("--version", action="version", version=f"rlp {__version__}")
    subs = parser.add_subparsers(dest="command")

    p_list = subs.add_parser("list", aliases=["ls"], help="list recent log files, newest first")
    p_list.add_argument("--dir", dest="directory", help="log directory")
    p_list.add_argument("-n", "--limit", type=int, default=25, help="how many to show (0 = all)")
    p_list.add_argument("--crash-handler", action="store_true", help="include CrashHandler logs")
    p_list.add_argument("--utc", action="store_true")
    p_list.add_argument("--no-color", dest="color", action="store_false", default=None)
    p_list.set_defaults(func=cmd_list, session=None)

    p_sum = subs.add_parser("summary", aliases=["info"], help="one-screen overview of a session")
    _add_common(p_sum)
    p_sum.set_defaults(func=cmd_summary)

    p_show = subs.add_parser("show", aliases=["cat"], help="pretty-print log lines with filters")
    _add_common(p_show)
    _add_filters(p_show)
    p_show.add_argument("-a", "--all", action="store_true", help="include routine engine noise")
    p_show.add_argument("-t", "--tail", type=int, help="only the last N matching lines")
    p_show.add_argument("--head", type=int, help="only the first N matching lines")
    p_show.add_argument("--thread", action="store_true", help="show thread ids")
    p_show.add_argument("--no-wrap", action="store_true", help="one line per entry, truncated")
    p_show.add_argument("--raw", action="store_true", help="print the original lines, unformatted")
    p_show.add_argument("--bare", action="store_true", help="no header or footer (pipe-friendly)")
    p_show.set_defaults(func=cmd_show)

    p_err = subs.add_parser("errors", aliases=["problems"], help="warnings and errors, grouped and counted")
    _add_common(p_err)
    p_err.add_argument("-e", "--only-errors", action="store_true", help="skip warnings")
    p_err.add_argument("-n", "--limit", type=int, default=0, help="max groups to show (0 = all)")
    p_err.add_argument(
        "-b",
        "--include-benign",
        action="store_true",
        help="also include routine startup warnings (RobloxStarter, Systray, ...)",
    )
    p_err.set_defaults(func=cmd_errors)

    p_html = subs.add_parser("html", aliases=["report"], help="write a filterable HTML report")
    _add_common(p_html)
    p_html.add_argument("-o", "--output", help="output path (default: a file in %%TEMP%%)")
    p_html.add_argument("--open", action="store_true", help="open it in the browser when done")
    p_html.set_defaults(func=cmd_html)

    p_watch = subs.add_parser("watch", aliases=["tail"], help="follow the live session as it is written")
    _add_common(p_watch)
    p_watch.add_argument("-l", "--level", default="TRACE", help="minimum severity")
    p_watch.add_argument("-g", "--grep", help="only lines matching this regex")
    p_watch.add_argument("-i", "--ignore-case", action="store_true")
    p_watch.add_argument("-a", "--all", action="store_true", help="include routine engine noise")
    p_watch.add_argument("--thread", action="store_true")
    p_watch.add_argument("--from-start", action="store_true", help="replay the file before following")
    p_watch.add_argument("--interval", type=float, default=0.4, help="poll interval in seconds")
    p_watch.set_defaults(func=cmd_watch)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        # No subcommand: the summary of the newest session is the useful default.
        args = parser.parse_args(["summary", *(argv or [])])
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        print(f"rlp: {exc}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except Exception:
            pass
        return 0
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
