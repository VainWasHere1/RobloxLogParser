"""Self-contained, filterable HTML report for a parsed Roblox log."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

from .parser import Entry, Session
from .render import fmt_bytes, fmt_duration

_CSS = """
*,*::before,*::after{box-sizing:border-box}
:root{
  --bg:#0f1115; --bg2:#161922; --bg3:#1d2130; --line:#272c3a;
  --fg:#e6e8ee; --muted:#9aa3b5; --faint:#6b7488;
  --trace:#8b93a7; --debug:#6fa8dc; --info:#4da3ff; --warn:#f0a93b; --error:#ff6b6b;
  --accent:#7c9cff; --script:#b794f6;
}
@media (prefers-color-scheme: light){
  :root{--bg:#f7f8fa;--bg2:#fff;--bg3:#eceef3;--line:#dcdfe7;--fg:#1a1d24;
  --muted:#5b6376;--faint:#868da0;--trace:#767d8e;--debug:#1f6fbf;--info:#0b63c5;
  --warn:#9a5b00;--error:#c62828;--accent:#2f5bd7;--script:#6b3fa0}
}
html,body{margin:0;padding:0;background:var(--bg);color:var(--fg)}
body{font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
header{padding:18px 22px 12px;border-bottom:1px solid var(--line);background:var(--bg2)}
h1{margin:0 0 2px;font-size:17px;font-weight:650;letter-spacing:-.01em}
h1 span{color:var(--faint);font-weight:400}
.meta{color:var(--muted);font-size:12.5px}
.cards{display:flex;flex-wrap:wrap;gap:10px;padding:14px 22px;background:var(--bg2);
  border-bottom:1px solid var(--line)}
.card{background:var(--bg3);border:1px solid var(--line);border-radius:9px;padding:9px 13px;min-width:120px}
.card .k{font-size:10.5px;text-transform:uppercase;letter-spacing:.07em;color:var(--faint)}
.card .v{font-size:15px;font-weight:600;margin-top:2px;word-break:break-word}
.card.err .v{color:var(--error)} .card.warn .v{color:var(--warn)}
section{padding:16px 22px;border-bottom:1px solid var(--line)}
h2{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--faint);
  margin:0 0 10px;font-weight:650}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:6px 10px 6px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--faint);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.06em}
tr:last-child td{border-bottom:none}
code,.mono{font-family:ui-monospace,SFMono-Regular,"Cascadia Mono",Consolas,monospace}
a{color:var(--accent)}
.bar{position:sticky;top:0;z-index:5;display:flex;flex-wrap:wrap;gap:8px;align-items:center;
  padding:11px 22px;background:color-mix(in srgb,var(--bg2) 94%,transparent);
  backdrop-filter:blur(8px);border-bottom:1px solid var(--line)}
input[type=search],select{background:var(--bg3);color:var(--fg);border:1px solid var(--line);
  border-radius:7px;padding:6px 10px;font:inherit;font-size:13px}
input[type=search]{flex:1;min-width:180px}
input[type=search]:focus,select:focus{outline:2px solid var(--accent);outline-offset:-1px}
.chips{display:flex;gap:5px}
.chip{border:1px solid var(--line);background:var(--bg3);color:var(--muted);border-radius:999px;
  padding:5px 11px;font-size:12px;cursor:pointer;user-select:none;font-weight:600}
.chip[aria-pressed=true]{color:var(--bg);background:var(--muted);border-color:transparent}
.chip.warn[aria-pressed=true]{background:var(--warn)} .chip.error[aria-pressed=true]{background:var(--error)}
.chip.info[aria-pressed=true]{background:var(--info)} .chip.debug[aria-pressed=true]{background:var(--debug)}
.chip.trace[aria-pressed=true]{background:var(--trace)}
.count{color:var(--faint);font-size:12px;white-space:nowrap}
#log{font-family:ui-monospace,SFMono-Regular,"Cascadia Mono",Consolas,monospace;font-size:12.5px;
  padding:4px 0 40px}
.row{display:grid;grid-template-columns:92px 54px 170px 1fr;gap:10px;padding:2px 22px;
  align-items:start;border-left:3px solid transparent}
.row:hover{background:var(--bg2)}
.row.lv-ERROR{border-left-color:var(--error)} .row.lv-WARN{border-left-color:var(--warn)}
.row.lv-FATAL{border-left-color:var(--error);background:color-mix(in srgb,var(--error) 12%,transparent)}
.t{color:var(--faint)} .lv{font-weight:700;font-size:11px;padding-top:1px}
.lv-ERROR .lv,.lv-FATAL .lv{color:var(--error)} .lv-WARN .lv{color:var(--warn)}
.lv-INFO .lv{color:var(--info)} .lv-DEBUG .lv{color:var(--debug)} .lv-TRACE .lv{color:var(--trace)}
.ch{color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ch.script{color:var(--script)}
.msg{white-space:pre-wrap;word-break:break-word}
.msg mark{background:var(--warn);color:#0f1115;border-radius:2px}
.empty{padding:40px 22px;color:var(--faint);text-align:center}
.more{display:block;margin:16px auto;padding:8px 18px;background:var(--bg3);color:var(--fg);
  border:1px solid var(--line);border-radius:8px;font:inherit;cursor:pointer}
.pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:700;
  background:var(--bg3);color:var(--muted)}
.pill.error{color:var(--error)} .pill.warn{color:var(--warn)}
footer{padding:18px 22px;color:var(--faint);font-size:12px}
"""

_JS = """
const DATA = window.__RLP__;
const state = {q:"", levels:new Set(DATA.defaultLevels), channel:"", shown:0};
const PAGE = 500;
const log = document.getElementById('log');
const countEl = document.getElementById('count');
const search = document.getElementById('q');
const chanSel = document.getElementById('channel');

function matches(e){
  if(!state.levels.has(e.l)) return false;
  if(state.channel && e.c !== state.channel) return false;
  if(state.q){
    const q = state.q.toLowerCase();
    if(!(e.m.toLowerCase().includes(q) || e.c.toLowerCase().includes(q))) return false;
  }
  return true;
}
function esc(s){return s.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));}
function highlight(s){
  const safe = esc(s);
  if(!state.q) return safe;
  const needle = state.q.replace(/[.*+?^${}()|[\\]\\\\]/g,'\\\\$&');
  return safe.replace(new RegExp(needle,'gi'), m=>'<mark>'+m+'</mark>');
}
let filtered = [];
function render(reset){
  if(reset){ filtered = DATA.entries.filter(matches); state.shown = 0; log.innerHTML=''; }
  const slice = filtered.slice(state.shown, state.shown + PAGE);
  const frag = document.createDocumentFragment();
  for(const e of slice){
    const row = document.createElement('div');
    row.className = 'row lv-' + e.l;
    row.innerHTML = '<span class="t">'+e.t+'</span>'
      + '<span class="lv">'+e.l+'</span>'
      + '<span class="ch'+(e.s?' script':'')+'" title="'+esc(e.c)+'">'+esc(e.c)+'</span>'
      + '<span class="msg">'+highlight(e.m)+'</span>';
    frag.appendChild(row);
  }
  log.appendChild(frag);
  state.shown += slice.length;
  const old = document.getElementById('more'); if(old) old.remove();
  if(state.shown < filtered.length){
    const btn = document.createElement('button');
    btn.id='more'; btn.className='more';
    btn.textContent = 'Show '+Math.min(PAGE, filtered.length-state.shown)+' more of '
      + (filtered.length-state.shown)+' remaining';
    btn.onclick = ()=>render(false);
    log.appendChild(btn);
  }
  if(!filtered.length){
    const none = document.createElement('div');
    none.className='empty'; none.textContent='No lines match these filters.';
    log.appendChild(none);
  }
  countEl.textContent = filtered.length.toLocaleString() + ' of '
    + DATA.entries.length.toLocaleString() + ' lines';
}
search.addEventListener('input', ()=>{ state.q = search.value.trim(); render(true); });
chanSel.addEventListener('change', ()=>{ state.channel = chanSel.value; render(true); });
for(const chip of document.querySelectorAll('.chip')){
  chip.addEventListener('click', ()=>{
    const lv = chip.dataset.level;
    const on = chip.getAttribute('aria-pressed') === 'true';
    chip.setAttribute('aria-pressed', String(!on));
    if(on) state.levels.delete(lv); else state.levels.add(lv);
    render(true);
  });
}
document.addEventListener('keydown', ev=>{
  if(ev.key === '/' && document.activeElement !== search){ ev.preventDefault(); search.focus(); }
  if(ev.key === 'Escape' && document.activeElement === search){ search.value=''; state.q=''; search.blur(); render(true); }
});
render(true);
"""


def _safe_json(payload: object) -> str:
    """JSON for embedding in a <script> block.

    Log text is arbitrary: a line containing ``</script>`` would otherwise end
    the element early. Escaping the three HTML-significant characters (plus the
    two line separators JS treats as newlines) keeps the parsed values identical.
    """
    text = json.dumps(payload, ensure_ascii=False)
    for char, escape in (
        ("<", "\\u003c"),
        (">", "\\u003e"),
        ("&", "\\u0026"),
        (" ", "\\u2028"),
        (" ", "\\u2029"),
    ):
        text = text.replace(char, escape)
    return text


def _entry_payload(entry: Entry, utc: bool) -> dict:
    moment = entry.timestamp
    if moment and not utc:
        moment = moment.astimezone()
    return {
        "t": moment.strftime("%H:%M:%S.%f")[:-3] if moment else "",
        "l": entry.severity,
        "c": entry.channel_short or "-",
        "s": 1 if entry.is_script else 0,
        "m": entry.text,
    }


def build_report(session: Session, *, utc: bool = False, default_levels: list[str] | None = None) -> str:
    """Render *session* as one standalone HTML document."""
    entries = [_entry_payload(e, utc) for e in session.entries]
    levels = default_levels or ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
    channels = sorted({e["c"] for e in entries})
    payload = {"entries": entries, "defaultLevels": levels}

    def esc(value: object) -> str:
        return html.escape(str(value), quote=True)

    who = session.display_name or session.user_name or "-"
    if session.user_name and session.display_name and session.user_name != session.display_name:
        who = f"{session.display_name} (@{session.user_name})"
    elif session.user_name:
        who = f"@{session.user_name}"

    cards = [
        ("started", (session.start_time.astimezone() if session.start_time and not utc else session.start_time).strftime("%b %d, %H:%M:%S") if session.start_time else "-", ""),
        ("duration", fmt_duration(session.duration), ""),
        ("client", session.version or "-", ""),
        ("errors", str(session.error_count), "err"),
        ("warnings", str(session.warn_count), "warn"),
        ("lines", f"{len(session.entries):,}", ""),
        ("player", who, ""),
        ("gpu", session.gpu or "-", ""),
        ("window", session.resolution or "-", ""),
        ("peak memory", fmt_bytes(session.peak_memory_bytes), ""),
    ]
    card_html = "\n".join(
        f'<div class="card {cls}"><div class="k">{esc(k)}</div><div class="v">{esc(v)}</div></div>'
        for k, v, cls in cards
        if v and v != "-"
    )

    join_rows = []
    for n, join in enumerate(session.joins, start=1):
        when = join.joined_at.astimezone() if join.joined_at and not utc else join.joined_at
        join_rows.append(
            "<tr>"
            f"<td>{n}</td>"
            f'<td class="mono">{esc(when.strftime("%H:%M:%S") if when else "-")}</td>'
            f'<td><a href="{esc(join.place_url)}" target="_blank" rel="noreferrer noopener">'
            f'{esc(join.place_id or "?")}</a></td>'
            f"<td>{esc(fmt_duration(join.duration))}</td>"
            f"<td>{esc(join.leave_reason or '-')}</td>"
            f'<td class="mono">{esc(join.server_ip or "-")}</td>'
            f'<td class="mono">{esc(join.job_id or "-")}</td>'
            "</tr>"
        )
    joins_html = ""
    if join_rows:
        joins_html = (
            "<section><h2>Experiences joined</h2><table><thead><tr>"
            "<th>#</th><th>joined</th><th>place</th><th>time in</th><th>left by</th>"
            "<th>server</th><th>job id</th></tr></thead><tbody>"
            + "".join(join_rows)
            + "</tbody></table></section>"
        )

    groups = session.rollup(session.problems("WARN"))
    problem_rows = []
    for group in groups[:40]:
        example: Entry = group["example"]
        first = group["first"]
        if first and not utc:
            first = first.astimezone()
        cls = "error" if group["severity"] in {"ERROR", "FATAL"} else "warn"
        problem_rows.append(
            "<tr>"
            f'<td><span class="pill {cls}">{esc(group["severity"])}</span></td>'
            f"<td>{group['count']}</td>"
            f'<td class="mono">{esc(first.strftime("%H:%M:%S") if first else "-")}</td>'
            f"<td>{esc(group['channel'])}</td>"
            f'<td class="msg">{esc(example.message[:600])}</td>'
            "</tr>"
        )
    problems_html = ""
    if problem_rows:
        extra = (
            f"<p class='meta'>Showing the 40 most significant of {len(groups)} distinct problems.</p>"
            if len(groups) > 40
            else ""
        )
        problems_html = (
            f"<section><h2>Problems &mdash; {len(groups)} distinct</h2><table><thead><tr>"
            "<th>level</th><th>count</th><th>first</th><th>channel</th><th>message</th>"
            "</tr></thead><tbody>"
            + "".join(problem_rows)
            + "</tbody></table>"
            + extra
            + "</section>"
        )

    chips = "".join(
        f'<button class="chip {lv.lower()}" data-level="{lv}" '
        f'aria-pressed="{"true" if lv in levels else "false"}">{lv.lower()}</button>'
        for lv in ("TRACE", "DEBUG", "INFO", "WARN", "ERROR")
    )
    options = '<option value="">all channels</option>' + "".join(
        f"<option>{esc(channel)}</option>" for channel in channels
    )
    generated = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
    zone = "UTC" if utc else "local time"

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(session.path.name)} — Roblox log</title>
<style>{_CSS}</style>
</head>
<body>
<header>
  <h1>{esc(session.kind)} session <span>· {esc(session.path.name)}</span></h1>
  <div class="meta">Times shown in {zone}. Report generated {esc(generated)}.</div>
</header>
<div class="cards">{card_html}</div>
{joins_html}
{problems_html}
<div class="bar">
  <input id="q" type="search" placeholder="Filter messages…  (press / to focus)" autocomplete="off">
  <div class="chips">{chips}</div>
  <select id="channel">{options}</select>
  <span class="count" id="count"></span>
</div>
<div id="log"></div>
<footer>Parsed from {esc(session.path)}</footer>
<script>window.__RLP__ = {_safe_json(payload)};</script>
<script>{_JS}</script>
</body>
</html>
"""


def write_report(session: Session, out_path: str | Path, *, utc: bool = False) -> Path:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_report(session, utc=utc), encoding="utf-8")
    return out
