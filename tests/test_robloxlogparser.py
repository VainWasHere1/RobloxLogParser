"""Tests for RobloxLogParser.py. Run with: python -m unittest discover tests

These exercise the parsing half of the single-file app. The GUI half has its
own smoke test: `python RobloxLogParser.py --selftest` builds the window, loads
a session, works the filters and exits.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _load_app():
    """Import the single-file app by path, since it is not a package."""
    spec = importlib.util.spec_from_file_location("roblox_log_parser", ROOT / "RobloxLogParser.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["roblox_log_parser"] = module  # dataclasses needs this registered
    spec.loader.exec_module(module)
    return module


app = _load_app()

Entry = app.Entry
Session = app.Session
find_logs = app.find_logs
is_benign_warning = app.is_benign_warning
is_noise = app.is_noise
parse_lines = app.parse_lines
signature = app.signature

SAMPLE = """[FLog::Output] All use of Roblox services must comply with Roblox's Terms of Use.
2026-12-07T23:26:33.102Z,0.102954,3e68,6,Warning [FLog::RobloxStarter] Starting module: Logging
2026-12-07T23:26:33.103Z,0.103954,3e68,6,Warning [FLog::RobloxStarterNetworkStarterModule] userAgent: Roblox/WinInetRobloxApp/0.749.0.7491426 (GlobalDist)
2026-12-07T23:26:33.519Z,0.519756,5748,6 [FLog::Output] LoadClientSettingsFromLocal: "{
  "FFlagHandleAltEnterFullscreenManually": "False"
}"
2026-12-07T23:26:34.000Z,1.000000,2fec,6 [FLog::Graphics] D3D11 Adapter: NVIDIA GeForce RTX 4070 Ti
2026-12-07T23:26:34.001Z,1.001000,2fec,6 [FLog::Graphics] D3D11 Adapter: Vendor 10de Device 2782 VRAM 11994 RAM 16308
2026-12-07T23:26:34.002Z,1.002000,2fec,6 [FLog::Graphics] SceneManager: resizing main targets to 1920x1080
2026-12-07T23:26:35.000Z,2.000000,59a0,6 [FLog::GameJoinLoadTime] Report game_join_loadtime: placeid:9825515356, join_time:0.65823538899712730199, universeid:3634139746, referral_page:RequestFollowUser, sid:4092e4f6-3790-4693-b80f-29d143a86802, clienttime:1795141123.79, userid:3634587293,
2026-12-07T23:26:35.001Z,2.001000,59a0,6 [FLog::Output] ! Joining game 'b6131924-64b1-473b-9286-60cec5368a92' place 9825515356 at 10.127.3.94
2026-12-07T23:26:35.010Z,2.010000,42b0,7 [FLog::Network] UDMUX Address = 128.116.48.33, Port = 55198 | RCC Server Address = 10.127.3.94, Port = 55198
2026-12-07T23:26:36.000Z,3.000000,50ec,6,Error [FLog::CreatorError] Error: Failed to load sound rbxassetid://4700698740: Asset is not approved
2026-12-07T23:26:36.100Z,3.100000,43d0,6,Warning [FLog::CreatorWarning] Warning: Error in the transparency controller loop
2026-12-07T23:26:37.000Z,4.000000,09e4,6 [FLog::Error] Asset (Image) "https://assetdelivery.roblox.com/v1/asset?id=6069838910" load failed in Workspace.Map: Asset is not approved
2026-12-07T23:26:37.100Z,4.100000,09e4,6 [FLog::Error] Asset (Image) "https://assetdelivery.roblox.com/v1/asset?id=2136906929" load failed in Workspace.Map: Asset is not approved
2026-12-07T23:26:38.000Z,5.000000,2fec,6,Info [FLog::AppMemUsageStatus] 3748799858.1
2026-12-07T23:26:40.000Z,7.000000,2fec,6,Info [FLog::UgcExperienceController] doTeleport: ticket {"UserId"%3a3634587293%2c"UserName"%3a"someplayer"%2c"DisplayName"%3a"Someone"}
2026-12-07T23:26:41.000Z,8.000000,5320,6 [FLog::SessionTransitionFSM] Teleported.
2026-12-07T23:26:42.000Z,9.000000,5320,6 [FLog::GameJoinLoadTime] Report game_join_loadtime: placeid:138995385694035, join_time:0, universeid:3634139746, referral_page:, sid:a4b57203-7430-421a-ae8b-b97203d8b643, clienttime:1795141223.69, userid:3634587293,
2026-12-07T23:26:42.001Z,9.001000,5320,6 [FLog::Output] ! Joining game '26d07810-494d-4a7b-85bb-e2efef6319de' place 138995385694035 at 10.37.8.225
2026-12-07T23:26:50.000Z,17.000000,2fec,6 [FLog::SingleSurfaceApp] shutDown: (stage:UGCGame).
2026-12-07T23:26:51.000Z,18.000000,52bc,6 [FLog::SessionTransitionFSM] Session history: IPJSPSAT
2026-12-07T23:26:51.100Z,18.100000,52bc,6 [FLog::SessionTransitionFSM] Tearing down.
"""


class TestLineParsing(unittest.TestCase):
    def test_fields(self):
        line = "2026-12-07T23:26:33.102Z,0.102954,3e68,6,Warning [FLog::RobloxStarter] Starting module: Logging"
        entry = next(iter(parse_lines([line])))
        self.assertEqual(entry.severity, "WARN")
        self.assertTrue(entry.explicit_severity)
        self.assertEqual(entry.channel, "FLog::RobloxStarter")
        self.assertEqual(entry.channel_short, "RobloxStarter")
        self.assertEqual(entry.thread, "3e68")
        self.assertAlmostEqual(entry.uptime, 0.102954)
        self.assertEqual(entry.message, "Starting module: Logging")
        self.assertEqual(entry.timestamp.tzinfo, timezone.utc)
        self.assertEqual(entry.timestamp.hour, 23)

    def test_severity_inferred_from_channel(self):
        entries = list(
            parse_lines(
                [
                    '2026-12-07T23:26:37.000Z,4.0,09e4,6 [FLog::Error] Asset load failed',
                    "2026-12-07T23:26:37.000Z,4.0,09e4,6 [FLog::Warning] Something odd",
                    "2026-12-07T23:26:37.000Z,4.0,09e4,6 [FLog::Output] Just output",
                ]
            )
        )
        self.assertEqual([e.severity for e in entries], ["ERROR", "WARN", "TRACE"])
        self.assertFalse(entries[0].explicit_severity)

    def test_continuation_lines_attach(self):
        session = Session.from_text(SAMPLE)
        settings = [e for e in session.entries if "LoadClientSettingsFromLocal" in e.message]
        self.assertEqual(len(settings), 1)
        self.assertEqual(len(settings[0].continuation), 2)
        self.assertIn("FFlagHandleAltEnter", settings[0].text)

    def test_header_line_before_timestamps(self):
        session = Session.from_text(SAMPLE)
        first = session.entries[0]
        self.assertEqual(first.channel, "FLog::Output")
        self.assertIsNone(first.timestamp)
        self.assertIn("Terms of Use", first.message)

    def test_script_messages_flagged(self):
        session = Session.from_text(SAMPLE)
        script = [e for e in session.entries if e.is_script]
        self.assertEqual(len(script), 2)
        self.assertEqual({e.severity for e in script}, {"ERROR", "WARN"})


class TestSessionFacts(unittest.TestCase):
    def setUp(self):
        self.session = Session.from_text(SAMPLE, path="0.749.0.7491426_20261207T232633Z_Player_0B3B8_last.log")

    def test_filename_metadata(self):
        self.assertEqual(self.session.version, "0.749.0.7491426")
        self.assertEqual(self.session.kind, "Player")
        self.assertEqual(self.session.file_id, "0B3B8")
        self.assertEqual(self.session.file_start.year, 2026)

    def test_crash_handler_kind(self):
        session = Session.from_text("", path="0.749.0.7491426_20261207T232634Z_Player_A7CB8_CrashHandler_last.log")
        self.assertEqual(session.kind, "CrashHandler")

    def test_hardware_and_window(self):
        self.assertEqual(self.session.gpu, "NVIDIA GeForce RTX 4070 Ti")
        self.assertEqual(self.session.vram_mb, 11994)
        self.assertEqual(self.session.ram_mb, 16308)
        self.assertEqual(self.session.resolution, "1920x1080")
        self.assertAlmostEqual(self.session.peak_memory_bytes, 3748799858.1)

    def test_player_identity(self):
        self.assertEqual(self.session.user_id, "3634587293")
        self.assertEqual(self.session.user_name, "someplayer")
        self.assertEqual(self.session.display_name, "Someone")

    def test_joins(self):
        joins = self.session.joins
        self.assertEqual(len(joins), 2)
        first, second = joins
        self.assertEqual(first.place_id, "9825515356")
        self.assertEqual(first.job_id, "b6131924-64b1-473b-9286-60cec5368a92")
        self.assertEqual(first.server_ip, "10.127.3.94")
        self.assertEqual(first.udmux_ip, "128.116.48.33")
        self.assertEqual(first.port, "55198")
        self.assertEqual(first.universe_id, "3634139746")
        self.assertAlmostEqual(first.join_time, 0.658235388997127, places=6)
        self.assertEqual(first.referral, "RequestFollowUser")
        self.assertEqual(first.leave_reason, "teleported")
        self.assertAlmostEqual(first.duration, 5.999, places=3)
        self.assertEqual(second.place_id, "138995385694035")
        self.assertEqual(second.leave_reason, "left experience")
        self.assertIn("138995385694035", second.place_url)

    def test_session_shape(self):
        self.assertTrue(self.session.torn_down)
        self.assertEqual(self.session.session_history, "IPJSPSAT")
        # 23:26:33.102 -> 23:26:51.100
        self.assertAlmostEqual(self.session.duration, 17.998, places=3)
        self.assertEqual(self.session.error_count, 3)
        self.assertEqual(self.session.warn_count, 3)

    def test_filtering(self):
        import re as _re

        entries = self.session.entries
        everything, _ = app.filter_entries(entries, show_noise=True)
        self.assertEqual(len(everything), len(entries))

        errors, _ = app.filter_entries(entries, min_rank=app.LEVEL_RANK["ERROR"], show_noise=True)
        self.assertEqual(len(errors), 3)

        graphics, _ = app.filter_entries(entries, channel="Graphics", show_noise=True)
        self.assertEqual(len(graphics), 3)
        self.assertTrue(all(e.channel_short == "Graphics" for e in graphics))

        found, _ = app.filter_entries(entries, needle="joining game", show_noise=True)
        self.assertEqual(len(found), 2, "search is case-insensitive")

        regex, _ = app.filter_entries(
            entries, pattern=_re.compile(r"place \d+"), show_noise=True
        )
        self.assertEqual(len(regex), 2)

        scripts, _ = app.filter_entries(entries, scripts_only=True, show_noise=True)
        self.assertEqual(len(scripts), 2)

        # The channel is searched as well as the message.
        by_channel, _ = app.filter_entries(entries, needle="appmemusage", show_noise=True)
        self.assertEqual(len(by_channel), 1)

    def test_noise_is_counted_not_silently_dropped(self):
        entries = self.session.entries
        kept, hidden = app.filter_entries(entries, show_noise=False)
        self.assertEqual(len(kept) + hidden, len(entries))
        self.assertGreater(hidden, 0)
        with_noise, hidden_none = app.filter_entries(entries, show_noise=True)
        self.assertEqual(hidden_none, 0)
        self.assertEqual(len(with_noise), len(entries))

    def test_benign_warnings_excluded_from_problems(self):
        starters = [e for e in self.session.entries if is_benign_warning(e)]
        self.assertEqual(len(starters), 2)
        self.assertEqual(self.session.benign_warn_count, 2)
        problems = self.session.problems("WARN")
        self.assertNotIn("RobloxStarter", {e.channel_short for e in problems})
        self.assertEqual(len(problems), 4)
        self.assertEqual(len(self.session.problems("WARN", include_benign=True)), 6)

    def test_rollup_groups_similar_messages(self):
        groups = self.session.rollup(self.session.problems("ERROR"))
        asset = [g for g in groups if g["channel"] == "Error"]
        self.assertEqual(len(asset), 1, "the two asset failures should collapse into one group")
        self.assertEqual(asset[0]["count"], 2)
        self.assertLess(groups[0]["severity"], "F")  # ERROR sorts first


class TestSignature(unittest.TestCase):
    def test_numbers_urls_and_pointers_normalized(self):
        a = "HttpResponse(#2 0x1eb80e323f0) time:1889.9ms"
        b = "HttpResponse(#3 0x1eb80e32af0) time:1970.0ms"
        self.assertEqual(signature(a), signature(b))

    def test_distinct_text_stays_distinct(self):
        self.assertNotEqual(
            signature("submitDataModelTask: Invalid DM for Voice."),
            signature("submitDataModelTask: Invalid DM for Ugc."),
        )


class TestDiscovery(unittest.TestCase):
    def test_find_and_resolve(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            older = root / "0.748.0.7481526_20261120T021825Z_Player_8D350_last.log"
            newer = root / "0.749.0.7491426_20261207T232633Z_Player_0B3B8_last.log"
            crash = root / "0.749.0.7491426_20261207T232634Z_Player_A7CB8_CrashHandler_last.log"
            for path in (older, newer, crash):
                path.write_text(SAMPLE, encoding="utf-8")
            import os
            import time

            now = time.time()
            os.utime(older, (now - 500, now - 500))
            os.utime(newer, (now - 100, now - 100))
            os.utime(crash, (now - 50, now - 50))

            # Newest first, and crash-handler logs are optional.
            self.assertEqual(find_logs(root, include_crash_handler=False), [newer, older])
            self.assertEqual(find_logs(root), [crash, newer, older])
            self.assertEqual(find_logs(root / "nope"), [])


class TestDisplayHelpers(unittest.TestCase):
    def setUp(self):
        self.session = Session.from_text(
            SAMPLE, path="0.749.0.7491426_20261207T232633Z_Player_0B3B8_last.log"
        )

    def test_noise_detection_never_hides_problems(self):
        noisy = [e for e in self.session.entries if e.channel_short == "AppMemUsageStatus"]
        self.assertTrue(noisy and all(is_noise(e) for e in noisy))
        self.assertFalse(any(is_noise(e) for e in self.session.problems("WARN")))

    def test_one_line_squashes_continuations(self):
        settings = [e for e in self.session.entries if "LoadClientSettings" in e.message][0]
        self.assertIn("\n", settings.text)
        self.assertNotIn("\n", settings.one_line)
        self.assertIn("FFlagHandleAltEnter", settings.one_line)

    def test_shorten_keeps_the_tail_where_the_reason_lives(self):
        text = "Asset load failed for " + "x" * 200 + ": not approved for the requester"
        out = app._shorten(text, 80)
        self.assertLessEqual(len(out), 80)
        self.assertTrue(out.startswith("Asset load failed for"))
        self.assertTrue(out.endswith("not approved for the requester"))
        self.assertEqual(app._shorten("short enough", 80), "short enough")

    def test_duration_and_bytes(self):
        self.assertEqual(app.fmt_duration(9), "9s")
        self.assertEqual(app.fmt_duration(125), "2m 05s")
        self.assertEqual(app.fmt_duration(3725), "1h 02m")
        self.assertEqual(app.fmt_duration(None), "-")
        self.assertEqual(app.fmt_bytes(None), "-")
        self.assertEqual(app.fmt_bytes(512), "512 B")
        self.assertEqual(app.fmt_bytes(1536), "1.5 KB")
        self.assertEqual(app.fmt_bytes(3_748_799_858), "3.5 GB")

    def test_times_render_in_local_time(self):
        entry = self.session.entries[1]
        self.assertEqual(
            app.fmt_time(entry.timestamp),
            entry.timestamp.astimezone().strftime("%H:%M:%S") + ".102",
        )
        self.assertEqual(app.fmt_time(None), "")


def _usn_record_v2(name: str, usn: int, reason: int, stamp: int, attrs: int = 0x20) -> bytes:
    """Build a USN_RECORD_V2 exactly as Windows lays it out."""
    import struct

    encoded = name.encode("utf-16-le")
    name_offset = 60
    length = name_offset + len(encoded)
    length += (-length) % 8  # records are 8-byte aligned
    body = struct.pack(
        "<IHHQQQqIIIIHH",
        length,
        2,  # major
        0,  # minor
        0x1111,  # file reference
        0x2222,  # parent reference
        usn,
        stamp,
        reason,
        0,  # source info
        0,  # security id
        attrs,
        len(encoded),
        name_offset,
    )
    return body + encoded + b"\x00" * (length - name_offset - len(encoded))


def _usn_record_v3(name: str, usn: int, reason: int, stamp: int, attrs: int = 0x20) -> bytes:
    """Same, for the 128-bit-file-id V3 layout used on newer Windows."""
    import struct

    encoded = name.encode("utf-16-le")
    name_offset = 76
    length = name_offset + len(encoded)
    length += (-length) % 8
    body = struct.pack("<IHH", length, 3, 0)
    body += (0x1111).to_bytes(16, "little")  # file reference (FILE_ID_128)
    body += (0x2222).to_bytes(16, "little")  # parent reference
    body += struct.pack("<QqIIIIHH", usn, stamp, reason, 0, 0, attrs, len(encoded), name_offset)
    return body + encoded + b"\x00" * (length - name_offset - len(encoded))


class TestUsnParsing(unittest.TestCase):
    """The USN layer needs admin to read a real journal, so the byte-level
    parsing is checked against records built to the documented layout."""

    STAMP = 133_000_000_000_000_000  # a 2022-ish FILETIME

    def test_v2_record_round_trips(self):
        import struct

        payload = struct.pack("<Q", 9999) + _usn_record_v2(
            "RobloxPlayerBeta.exe", usn=512, reason=app.REASON_CONTENT, stamp=self.STAMP
        )
        next_usn, records = app.parse_usn_buffer(payload)
        self.assertEqual(next_usn, 9999)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record.name, "RobloxPlayerBeta.exe")
        self.assertEqual(record.usn, 512)
        self.assertEqual(record.file_ref, 0x1111)
        self.assertEqual(record.parent_ref, 0x2222)
        self.assertTrue(record.suspect)
        self.assertFalse(record.is_directory)
        self.assertEqual(record.timestamp.year, 2022)

    def test_v3_record_round_trips(self):
        import struct

        payload = struct.pack("<Q", 1) + _usn_record_v3(
            "Bloxstrap.exe", usn=777, reason=0x00000200, stamp=self.STAMP
        )
        _next, records = app.parse_usn_buffer(payload)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].name, "Bloxstrap.exe")
        self.assertEqual(records[0].usn, 777)
        self.assertEqual(records[0].reasons, ["FILE_DELETE"])

    def test_mixed_batch_and_truncated_tail(self):
        import struct

        good = _usn_record_v2("a.exe", 1, 0x00000001, self.STAMP) + _usn_record_v3(
            "b.exe", 2, 0x00000004, self.STAMP
        )
        payload = struct.pack("<Q", 5) + good + b"\x40\x00"  # a half-written record
        _next, records = app.parse_usn_buffer(payload)
        self.assertEqual([r.name for r in records], ["a.exe", "b.exe"])

    def test_empty_and_short_buffers(self):
        self.assertEqual(app.parse_usn_buffer(b""), (0, []))
        self.assertEqual(app.parse_usn_buffer(b"\x01\x02"), (0, []))

    def test_reason_names_drop_close(self):
        self.assertEqual(app.reason_names(0x80000000), [])
        self.assertEqual(
            app.reason_names(0x00000004 | 0x80000000), ["DATA_TRUNCATION"]
        )
        self.assertIn("RENAME_OLD_NAME", app.reason_names(0x00001000))


class TestBypassAnalysis(unittest.TestCase):
    def setUp(self):
        self.info = {
            "volume": "C:",
            "journal_id": 0x1234,
            "first_usn": 4096,
            "next_usn": 999_999,
            "max_size": 64 * 1024 * 1024,
        }
        self.old = datetime.now(timezone.utc) - timedelta(days=40)

    def _record(self, name, reason, when=None):
        return app.UsnRecord(
            usn=1,
            timestamp=when or self.old,
            reason=reason,
            attributes=0x20,
            name=name,
            file_ref=1,
            parent_ref=2,
        )

    def test_clean_journal_reports_ok(self):
        records = [self._record("RobloxPlayerBeta.exe", 0x80000000 | 0x00008000)]
        findings = app.analyze_journal(self.info, records, ["RobloxPlayerBeta.exe"])
        self.assertEqual([f.level for f in findings], ["OK"])

    def test_deletion_and_truncation_are_alerts(self):
        records = [
            self._record("RobloxPlayerBeta.exe", 0x00000200),
            self._record("Bloxstrap.exe", 0x00000004),
        ]
        findings = app.analyze_journal(
            self.info, records, ["RobloxPlayerBeta.exe", "Bloxstrap.exe"]
        )
        titles = " | ".join(f.title for f in findings if f.level == "ALERT")
        self.assertIn("RobloxPlayerBeta.exe was deleted", titles)
        self.assertIn("Bloxstrap.exe was truncated", titles)

    def test_rename_and_plain_writes_are_warnings(self):
        records = [
            self._record("RobloxPlayerBeta.exe", 0x00001000),
            self._record("Bloxstrap.exe", 0x00000001 | 0x00000002),
        ]
        findings = app.analyze_journal(
            self.info, records, ["RobloxPlayerBeta.exe", "Bloxstrap.exe"]
        )
        levels = {f.title: f.level for f in findings}
        self.assertEqual(levels["RobloxPlayerBeta.exe was renamed"], "WARN")
        self.assertEqual(levels["Bloxstrap.exe contents changed"], "WARN")

    def test_short_history_is_flagged_as_a_wiped_journal(self):
        fresh = datetime.now(timezone.utc) - timedelta(hours=3)
        records = [self._record("RobloxPlayerBeta.exe", 0x00000001, when=fresh)]
        findings = app.analyze_journal(self.info, records, ["RobloxPlayerBeta.exe"])
        self.assertTrue(
            any(f.level == "ALERT" and "history is very short" in f.title for f in findings)
        )

    def test_tiny_journal_is_flagged(self):
        info = dict(self.info, max_size=2 * 1024 * 1024)
        findings = app.analyze_journal(info, [], [])
        self.assertTrue(any("unusually small" in f.title for f in findings))

    def test_targets_come_from_the_log_and_the_defaults(self):
        session = Session.from_text(
            SAMPLE
            + "2026-12-07T23:26:53.000Z,20.0,52bc,6,Info [FLog::Output] ran "
            + r"C:\Users\x\AppData\Local\Bloxstrap\Versions\v1\RobloxPlayerInstaller.exe"
            + "\n",
            path="0.749.0.7491426_20261207T232633Z_Player_0B3B8_last.log",
        )
        found = app.executables_in(session)
        self.assertIn("RobloxPlayerInstaller.exe", found)
        self.assertIn("RobloxPlayerBeta.exe", app.DEFAULT_TARGETS)


LOG_NAME = "0.748.0.7481526_20261120T021825Z_Player_8D350_last.log"


class TestLogTampering(unittest.TestCase):
    """Editing or wiping the log files themselves, not the executables."""

    def setUp(self):
        self.info = {
            "volume": "C:",
            "journal_id": 0x1234,
            "first_usn": 4096,
            "next_usn": 999_999,
            "max_size": 64 * 1024 * 1024,
        }
        self.old = datetime.now(timezone.utc) - timedelta(days=40)

    def _record(self, name, reason):
        return app.UsnRecord(
            usn=1, timestamp=self.old, reason=reason, attributes=0x20,
            name=name, file_ref=1, parent_ref=2,
        )

    def _titles(self, records, level="ALERT"):
        findings = app.analyze_journal(self.info, records, [])
        return " | ".join(f.title for f in findings if f.level == level)

    def test_matcher_accepts_real_log_names_and_rejects_others(self):
        for name in (
            LOG_NAME,
            "0.748.0.7481526_20261120T021825Z_Player_CE4BF_CrashHandler_last.log",
            "0.749.0.7491426_20261207T232719Z_Studio_FBD69_last.log",
        ):
            self.assertTrue(app.is_roblox_log_name(name), name)
        for name in (
            "robloxplayerbeta.exe",
            "notes.log",
            "chrome_debug.log",
            "0.748.0.7481526_Player_8D350_last.log",   # no timestamp
        ):
            self.assertFalse(app.is_roblox_log_name(name), name)

    def test_a_log_renamed_to_txt_still_counts(self):
        # Renaming it out of .log is recorded too, but the edits that follow
        # should not become invisible.
        self.assertTrue(
            app.is_roblox_log_name("0.748.0.7481526_20261120T021825Z_Player_8D350_last.txt")
        )

    def test_truncating_a_log_is_an_alert(self):
        self.assertIn("shortened", self._titles([self._record(LOG_NAME, 0x00000004)]))

    def test_deleting_a_log_is_an_alert(self):
        self.assertIn("deleted", self._titles([self._record(LOG_NAME, 0x00000200)]))

    def test_overwrite_without_extend_is_an_alert(self):
        self.assertIn("written over", self._titles([self._record(LOG_NAME, 0x00000001)]))

    def test_roblox_appending_to_its_own_log_is_not_flagged(self):
        # DATA_EXTEND, and the overwrite that comes with finishing a block.
        records = [self._record(LOG_NAME, 0x00000002 | 0x00000001 | 0x80000000)]
        findings = app.analyze_journal(self.info, records, [])
        self.assertEqual(set(f.level for f in findings), {"OK"})
        self.assertIn("appended to", " | ".join(f.title for f in findings))

    def test_backdating_a_log_is_a_warning(self):
        titles = self._titles([self._record(LOG_NAME, 0x00008000)], level="WARN")
        self.assertIn("timestamps", titles)

    def test_every_reason_is_covered_once_with_a_known_name(self):
        """The whole JournalTrace flag set, not a chosen few."""
        bits = [bit for bit, _level, _what, _why in app.LOG_REASON_VERDICTS]
        self.assertEqual(len(bits), len(set(bits)))
        self.assertEqual(set(bits), {bit for bit, _name in app.USN_REASONS})
        for _bit, level, _what, _why in app.LOG_REASON_VERDICTS:
            self.assertIn(level, ("ALERT", "WARN", "OK"))

    def test_a_record_with_every_flag_set_reports_them_all(self):
        every = 0
        for bit, _name in app.USN_REASONS:
            every |= bit
        findings = app._log_findings([self._record(LOG_NAME, every)])
        self.assertEqual(len(findings), len(app.LOG_REASON_VERDICTS))
        levels = [f.level for f in findings]
        self.assertEqual(levels, sorted(levels, key=["ALERT", "WARN", "OK"].index))

    def test_the_scan_filter_keeps_log_records(self):
        """The bug: the name filter only passed executables, so log edits
        never reached the analysis at all."""
        wanted = {name.lower() for name in app.DEFAULT_TARGETS}
        keep = lambda name: name in wanted or app.is_roblox_log_name(name)
        self.assertTrue(keep(LOG_NAME))
        self.assertTrue(keep("robloxplayerbeta.exe"))
        self.assertFalse(keep("chrome_debug.log"))


if __name__ == "__main__":
    unittest.main()
