# RobloxLogParser

A log viewer for Roblox. It reads the files Roblox writes to

```
C:\Users\<you>\AppData\Local\Roblox\logs
```

and turns them into something you can actually read: a session list, an
overview of what happened, and a filterable, colour-coded log table.

Everything lives in **`RobloxLogParser.py`** — one file, standard library only
(tkinter for the window), no pip installs.

## Run it

```powershell
python RobloxLogParser.py
```

Double-clicking the `.py` works too: it hides the console window python.exe
opens behind it. A console belonging to a terminal you launched from is left
alone, and `--selftest`, `--version` and `--help` keep their output. The built
exe never shows one.

**It asks for administrator at launch.** Reading the NTFS journal, which the
Bypass Check does, is only allowed to an elevated process, so the question is
settled the moment you start the program rather than in the middle of a
session: Windows shows its UAC prompt once, at the click that launched it, and
the app restarts itself elevated. Nothing you press afterwards raises another
prompt. Decline it and the app still opens — the status bar says *not
administrator* and the Bypass Check reports FAILED instead of failing
silently. **Tools → Restart as administrator** asks again if you change your
mind. `--no-admin` starts without asking at all; `--selftest`, `--version` and
`--help` never ask.

It opens on your newest gameplay session. Options: `--dir <folder>` to read logs
from somewhere else, `--tab overview|log` to open on a given tab (`--tab bypass` opens the Bypass
Check window),
`--no-admin` to skip the elevation prompt,
`--selftest` to build the window, exercise it and exit (handy for checking a
build), `--version`, `--help`.

The look is taken from detect.ac: the palette, radius and type scales in the
`Theme` section of `RobloxLogParser.py` are its own CSS custom properties
(`--bg`, `--surface`, `--accent`, `--r-sm`…) copied across, so the ground is a
near-black is tinted to match the accent. Corners are rounded where detect.ac
rounds them, which tk will not do on its own: the button, the search box, the
executable picker, the session list, the log table and the detail pane are
drawn on a canvas (`RoundButton`, `RoundField`, `RoundSelect`, `RoundPanel`)
instead of being left as clam's square-cornered widgets. The accent is blue (`#47a6f5`,
detect.ac's own `--info`) rather than its signal green; green survives only as
the Bypass Check's PASSED colour. Corners are tight (5/7/10px) rather than the
12px+ of a generic dark dashboard, text on the accent is near-black, and the
fonts prefer
Inter and JetBrains Mono, falling back to Segoe UI and Cascadia/Consolas when
those are not installed.

**Bypass Check** gets a row of its own under the menu strip, centred in the
window — it is the one control up there that is not a filter. Search and the
executable picker sit on the row below it. Everything in that lower row is
left-aligned on purpose: tk lays the strip out once at its natural width and
again stretched, and a widget aligned to the right is drawn at both positions,
leaving a copy of itself over the search box that no repaint shifts.

The menu strip is JournalTrace-style: **Logs**, **View**, **Filter**, **Tools**,
**Information**. It is drawn from ordinary widgets rather than a Windows
menubar, which ignores Tk's colours and would put a white band across the top of
a dark window.

Blue is chrome only - red means error, amber means caution, green means a
passed check, and Roblox's routine startup warnings are dimmed so the amber
that remains is worth reading.

## Build the exe

```powershell
pip install pyinstaller
pyinstaller --onefile --windowed --uac-admin --name RobloxLogParser RobloxLogParser.py
```

The exe lands in `dist\RobloxLogParser.exe`, about 10 MB, and needs nothing
installed on the machine that runs it. Verified working from a build on this
repo.

- `--windowed` keeps a console window from opening behind the app. Drop it if
  you want to see tracebacks while debugging.
- `--uac-admin` embeds a `requireAdministrator` manifest, so the exe starts
  elevated and the Bypass Check never has to restart itself mid-session.
  Windows shows its UAC consent prompt once, at launch. That prompt is the OS's
  and cannot be suppressed by the app.
- `--onefile` unpacks into a temp folder at launch, so the first start takes a
  second or two. Leave it off for an instant-start folder build.
- `--icon app.ico` if you add an icon.
- Windows SmartScreen will warn about an unsigned exe the first time. "More
  info" then "Run anyway", or sign it.

## Using it

**Sessions** (left) lists every log file, newest first, with how long the
session ran and how many errors it hit. Crash-handler logs are marked as such.
Click one to load it.

**Overview** tab: a stack of cards. A row of stat chips (duration, lines,
errors, warnings, joined), then a **session** card (client, player, GPU and
VRAM, CPU, window size, peak memory, clean-shutdown check), an **experiences
joined** card (place id as a clickable link, universe and job ids, server
address, time in, how you left) and a **problems** card where each entry gets a
severity pill and repeats collapse — 92 copies of the same asset failure are one
row instead of 92.

**Log** tab: the lines themselves - local timestamp and message. Severity is
carried by the row colour rather than a column, and the channel lives in the
detail pane. Click a row to see the whole thing (channel, thread, uptime and
line number) below. Right-click to copy.

**Bypass Check** is the centred button above the filters. Clicking it opens a
separate window and starts the scan immediately - there is nothing else to
press. The window is a scan report: one row per check, each reading **PASSED**
in green or **FAILED** in red, with a one-line verdict banner above. Milder
"worth a look" findings still read FAILED but in amber, so the label stays
binary while the colour keeps the severity.

It reads the NTFS USN journal and reports what happened to
the executables in the **Executable** dropdown (the equivalent of JournalTrace's
"previous journals" picker, listing Roblox executables plus any `.exe` the
loaded log mentions). It flags:

- **contents changed** — `DATA_OVERWRITE` / `DATA_EXTEND`, normal for an update,
  suspicious when nothing updated
- **truncated** — `DATA_TRUNCATION`, how a file gets wiped in place
- **deleted** — `FILE_DELETE`
- **renamed** — `RENAME_OLD_NAME` / `RENAME_NEW_NAME`, a common way to move a
  file out of the path of a check
- **alternate data stream writes** — `NAMED_DATA_*`
- **the journal itself** — history that only reaches back hours, a journal
  starting at USN 0, or an unusually small maximum size all point at a journal
  that was deleted and recreated to erase its history

Below the results table is every matching journal record — time, file, USN
reasons, USN — with deletions and truncations in red and other suspicious
reasons in amber.

> **Administrator is asked for at launch, not here.** Reading the journal
> means opening the raw volume, which Windows only permits for an elevated
> process. The built exe carries a `requireAdministrator` manifest; run from
> source, the program relaunches itself elevated as it starts, through
> `pythonw.exe` so no console appears behind it. Pressing this button never
> raises a UAC prompt of its own and never restarts your session midway: if
> the program is not elevated the check reports FAILED and says why, and
> **Tools → Restart as administrator** is there if you want it after all.
> **Windows still shows its own UAC consent prompt** at launch; that is an OS
> security control and the app does not try to get around it.

**Filters** apply to the line counts and the Log table:

| Control | Where | What it does |
| --- | --- | --- |
| Search | toolbar | Matches message or channel, case-insensitive. **Filter → Search with regex** for a pattern |
| Level | Filter menu | Everything / Info and up / Warnings and up / Errors only |
| Executable | filter row | Which exe the Bypass Check reports on |
| Show engine noise | View menu | Off by default. Hides memory pings, flag-cache chatter, per-module load timings |
| Game scripts only | View menu | Just what the experience's own Lua code printed |
| Follow live session | Logs menu | Polls the newest log and appends new lines while you play |

Shortcuts: `Ctrl+F` search, `Esc` clear it, `F5` refresh, `Ctrl+S` save what's
shown, `Ctrl+C` copy selected lines, `Ctrl+Tab` switch tabs.

## What it understands

- **Session**: client version, start, duration, clean shutdown or not, the
  engine's own session-history string
- **Player**: user id, username and display name, when the log mentions them
- **Hardware**: GPU, VRAM/RAM as D3D11 reports them, CPU (crash-handler logs),
  window size, peak process memory
- **Every experience joined**: place id, universe id, job id, server and UDMUX
  addresses, join time, time spent, and how it ended — teleported, switched
  server, left, or crashed
- **Problems**: warnings and errors, grouped by message shape with numbers,
  pointers and URLs normalised. Roblox logs routine startup chatter
  (`RobloxStarter`, `Systray`, flag fetching) at warning level, so those are
  counted separately instead of padding the list

Severity is taken from the log line when Roblox records one, and otherwise
inferred from the channel (`FLog::Error` → error). Nothing is ever re-levelled.
Multi-line records — embedded JSON, crash-handler command lines — stay attached
to the entry they belong to.

## Notes

- Logs hold your user id, usernames, server IPs and local paths. The app is
  entirely offline: place ids become links, but nothing is fetched unless you
  click one.
- Roblox keeps only recent sessions in that folder and overwrites the rest, so
  the list shows what is left, not your whole history.
- Short 1–3 second `Player` logs with no places are the launcher's second
  process; the matching `CrashHandler` log holds the crash plumbing.

## Tests

```powershell
python -m unittest discover -s tests   # parsing, filtering, formatting, USN records
python RobloxLogParser.py --selftest   # builds the UI and drives it
```

The USN layer needs administrator to read a real journal, so its tests build
USN_RECORD_V2 and V3 structures by hand and check the parser against the
documented byte layout.

`RobloxLogParser.py` is the whole app — edit it directly and rebuild. The
`robloxlogparser/` folder is the earlier terminal-only version, left in place
but no longer used by anything; delete it whenever you like.
