"""html renderer: one renderer for the live service and the static
fallback, so both surfaces show the same shape from the same data.

panes: days / trips / patterns / import. lowercase display typography.
mode, conflict, and estimate states carry shape + label encodings, never
color alone.

auth_state: None for the open synthetic demo / static fallback (no
auth controls at all), "private" for a logged-in private session
(enroll passkey + log out in the chrome, passcode field absent).
the logged-out private surface is render_login alone.
"""

import html

from .boot import BOOT_SNIPPET

OFFERED_THEMES = "hub,phosphor,terminal,bbs,classic,midnight,paper,studio"
OFFERED_FONTS = "gohu,mononoki,bigblueterm,lekton,daddytimemono,hack,system"

MODE_GLYPHS = {
    "walk": "●", "run": "▲", "cycle": "◐", "bus": "▬", "vehicle": "■",
    "train": "▭", "subway": "▭", "tram": "▭", "flight": "✈",
    "boat": "≈", "still": "○", "unknown": "◌",
}

IDENTITY = {
    "title": "wanderlust — walking telemetry",
    "description": "a self-hostable walking-telemetry log: health samples and "
                   "timeline segments joined into legs and journeys.",
    "canonical_url": "https://wanderlust.casuconsulto.click/",
    "image": "https://wanderlust.casuconsulto.click/assets/og.png",
    "image_alt": "wanderlust wordmark over a dotted walking route",
    "theme_color": "#0b0f0c",
}


def esc(value):
    return html.escape(str(value), quote=True)


def fmt_m(m):
    if m is None:
        return "—"
    if m >= 1000:
        return f"{m / 1000:.2f} km"
    return f"{round(m)} m"


def fmt_duration(s):
    s = int(s)
    if s >= 3600:
        return f"{s // 3600}h {s % 3600 // 60:02d}m"
    return f"{s // 60}m {s % 60:02d}s" if s < 600 else f"{s // 60} min"


def fmt_speed(v):
    return "—" if v is None else f"{v:.2f} m/s"


def head(pane):
    i = IDENTITY
    return f"""<!doctype html>
<html lang="en" data-theme="phosphor" data-palette="green" data-font="mono">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(i['title'])}</title>
<meta name="description" content="{esc(i['description'])}">
<link rel="canonical" href="{esc(i['canonical_url'])}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="wanderlust">
<meta property="og:title" content="{esc(i['title'])}">
<meta property="og:description" content="{esc(i['description'])}">
<meta property="og:url" content="{esc(i['canonical_url'])}">
<meta property="og:image" content="{esc(i['image'])}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="{esc(i['image_alt'])}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(i['title'])}">
<meta name="twitter:description" content="{esc(i['description'])}">
<meta name="twitter:image" content="{esc(i['image'])}">
<meta name="theme-color" content="{esc(i['theme_color'])}">
<link rel="icon" href="/assets/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/assets/icon-192.png">
<link rel="manifest" href="/assets/manifest.webmanifest">
<link rel="stylesheet" href="/themes.css">
<link rel="stylesheet" href="/material.css">
<link rel="stylesheet" href="/fonts.css">
<link rel="stylesheet" href="/style.css">
<script data-host="wanderlust" data-default-theme="phosphor" data-themes="{OFFERED_THEMES}" data-fonts="{OFFERED_FONTS}">{BOOT_SNIPPET}</script>
<script src="https://themes.casuconsulto.click/v1/selector.js" defer data-casu-selector data-host="wanderlust" data-default-theme="phosphor" data-themes="{OFFERED_THEMES}" data-fonts="{OFFERED_FONTS}"></script>
</head>
<body>
"""


def chrome(pane, demo, body, stamp=None, auth_state=None):
    tabs = [("days", "/", "days"), ("trips", "/trips", "trips"),
            ("patterns", "/patterns", "patterns"), ("import", "/import", "import")]
    tab_html = "".join(
        f'<a class="tab{" tab-on" if key == pane else ""}" href="{href}"'
        f'{" aria-current=\"page\"" if key == pane else ""}>{label}</a>'
        for key, href, label in tabs
    )
    badge = '<span class="badge" title="this deployment shows synthetic data only">synthetic data</span>' if demo else ""
    stamp_html = f'<p class="stamp">{esc(stamp)}</p>' if stamp else ""
    auth_html = ""
    if auth_state == "private":
        # logged in: enroll-this-device + log out always, passcode
        # field absent entirely (casu auth ui shape).
        auth_html = """<section class="auth-controls" aria-label="auth">
<p class="auth-status" id="auth-status" role="status" aria-live="polite">● logged in</p>
<div class="auth-actions">
<button id="auth-passkey-enroll" type="button">◆ enroll passkey on this device</button>
<button id="auth-logout" type="button">◆ log out</button>
</div>
</section>
"""
    return f"""{head(pane)}
<div class="wrap">
<header class="top">
  <h1><span aria-hidden="true">●─●─◆</span> wanderlust</h1> {badge}
</header>
<p class="tagline">walking telemetry, joined from health samples and timeline segments.</p>
{auth_html}<nav class="tabs" aria-label="wanderlust sections">{tab_html}</nav>
<main>
{body}
</main>
<footer>
  <p><a href="/api/export/json">export json</a> ·
  <a href="/api/export/fhir">export fhir</a> ·
  <a href="/api/export/healthkit">export healthkit</a> ·
  <a href="https://github.com/casuconsulto/wanderlust">source</a></p>
  {stamp_html}
</footer>
</div>
<script src="/app.js" defer></script>
</body>
</html>
"""


def render_days(day_rows, demo, stamp=None, auth_state=None):
    if not day_rows:
        body = '<p class="empty">no telemetry yet. <a href="/import">import a file</a> to begin.</p>'
        return chrome("days", demo, body, stamp, auth_state)
    rows = []
    for d in day_rows:
        conflict = (
            f'<span class="conflict" title="{d["conflicts"]} leg(s) where mode and evidence disagree">◆ {d["conflicts"]}</span>'
            if d.get("conflicts") else ""
        )
        rows.append(
            "<tr>"
            f'<td class="date"><a href="/day/{esc(d["date"])}">{esc(d["date"])}</a></td>'
            f'<td class="num">{int(d.get("steps", 0)):,}</td>'
            f'<td class="num">{fmt_m(d.get("distance_m"))}</td>'
            f'<td class="num">{fmt_m(d.get("walk_m"))}</td>'
            f'<td class="num">{fmt_speed(d.get("walking_speed_mps"))}</td>'
            f'<td class="num">{int(d.get("flights", 0))}</td>'
            f'<td>{conflict}</td>'
            "</tr>"
        )
    body = f"""<h1>days</h1>
<div class="table-wrap"><table>
<thead><tr><th>date</th><th class="num">steps</th><th class="num">distance</th>
<th class="num">walked legs</th><th class="num">avg speed</th><th class="num">flights</th><th></th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<p class="note">◆ marks days with a leg where the recorded mode and the health evidence disagree. the disagreement is kept, not resolved.</p>"""
    return chrome("days", demo, body, stamp, auth_state)


def _leg_row(leg):
    glyph = MODE_GLYPHS.get(leg["mode"], "◌")
    moving = ""
    if leg["moving_speed_mps"] is not None:
        moving = (
            f' <span class="estimate" title="{esc(leg["moving_basis"] or "")}">'
            f'≈ {fmt_speed(leg["moving_speed_mps"])} moving est.</span>'
        )
    conflict = ""
    if leg["conflict"]:
        conflict = f'<div class="conflict-line">◆ conflict — {esc(leg["conflict"])}</div>'
    cadence = leg["evidence"].get("cadence_spm")
    evidence = f' · {cadence} steps/min' if cadence else ""
    return f"""<li class="leg">
  <span class="glyph" aria-hidden="true">{glyph}</span>
  <span class="mode">{esc(leg['mode'])}</span>
  <span class="when">{esc(leg['start'])}–{esc(leg['end'])}</span>
  <span class="nums">{fmt_duration(leg['duration_s'])} · {fmt_m(leg['distance_m'])} · {fmt_speed(leg['raw_speed_mps'])} raw{moving}{evidence}</span>
  {conflict}
</li>"""


def render_day(detail, demo, stamp=None, auth_state=None):
    """one day at hour grain: hourly telemetry, every leg, places."""
    d = detail["summary"]
    hours = detail["hours"]
    max_steps = max((h.get("steps", 0) for h in hours), default=0) or 1
    hour_rows = []
    for h in hours:
        steps = h.get("steps")
        bar = ""
        if steps:
            bar = (f'<span class="bar-track"><span class="bar" '
                   f'style="width:{round(steps / max_steps * 100)}%"></span></span>')
        hour_rows.append(
            "<tr>"
            f'<td class="date">{h["hour"]:02d}:00</td>'
            f'<td class="num">{int(steps):,}</td>' if steps is not None
            else f'<td class="date">{h["hour"]:02d}:00</td><td class="num">—</td>'
        )
        hour_rows[-1] += (
            f'<td class="hour-bar">{bar}</td>'
            f'<td class="num">{fmt_m(h.get("distance_m"))}</td>'
            f'<td class="num">{fmt_speed(h.get("walking_speed_mps"))}</td>'
            f'<td class="num">{int(h["flights"]) if h.get("flights") is not None else "—"}</td>'
            "</tr>"
        )
    legs = "".join(_leg_row(leg) for leg in detail["legs"])
    places = "".join(
        f'<li class="place"><span class="glyph" aria-hidden="true">◎</span> '
        f'{esc(p["label"] or "place")} <span class="when">{esc(p["start"])}–{esc(p["end"])}</span></li>'
        for p in detail["places"]
    )
    trips = (f'<h2>legs</h2><ul class="legs">{legs}{places}</ul>' if legs or places
             else '<p class="empty">no legs recorded this day.</p>')
    body = f"""<h1>{esc(detail["date"])}</h1>
<section class="headlines">
  <div><strong>{int(d.get("steps", 0)):,}</strong> <span>steps</span></div>
  <div><strong>{fmt_m(d.get("distance_m"))}</strong> <span>distance</span></div>
  <div><strong>{fmt_m(d.get("walk_m"))}</strong> <span>walked in legs</span></div>
  <div><strong>{fmt_speed(d.get("walking_speed_mps"))}</strong> <span>avg speed</span></div>
  <div><strong>{int(d.get("flights", 0))}</strong> <span>flights</span></div>
</section>
<h2>by hour</h2>
<div class="table-wrap"><table>
<thead><tr><th>hour</th><th class="num">steps</th><th></th><th class="num">distance</th>
<th class="num">avg speed</th><th class="num">flights</th></tr></thead>
<tbody>{''.join(hour_rows)}</tbody></table></div>
{trips}
<p class="note"><a href="/">← all days</a></p>"""
    return chrome("days", demo, body, stamp, auth_state)


def render_trips(journey_rows, demo, stamp=None, auth_state=None):
    if not journey_rows:
        body = '<p class="empty">no trips yet. <a href="/import">import a timeline file</a> to begin.</p>'
        return chrome("trips", demo, body, stamp, auth_state)
    blocks = []
    for j in journey_rows:
        places = "".join(
            f'<li class="place"><span class="glyph" aria-hidden="true">◎</span> '
            f'{esc(p["label"] or "place")} <span class="when">{esc(p["start"])}–{esc(p["end"])}</span></li>'
            for p in j["places"]
        )
        legs = "".join(_leg_row(leg) for leg in j["legs"])
        blocks.append(f"""<section class="journey">
<h2>{esc(j['date'])} <span class="when">{esc(j['start'])}–{esc(j['end'])}</span>
<span class="journey-meta">{j['leg_count']} leg{'s' if j['leg_count'] != 1 else ''} · {fmt_m(j['distance_m'])}</span></h2>
<ul class="legs">{legs}{places}</ul>
</section>""")
    body = "<h1>trips</h1>" + "".join(blocks) + (
        '<p class="note">a leg is one continuous segment in one mode; legs chain into a '
        'journey across short gaps and brief stops. raw speed is distance over elapsed '
        'time; moving speed is an estimate from walking-speed samples, labeled as one.</p>'
    )
    return chrome("trips", demo, body, stamp, auth_state)


def render_patterns(p, demo, stamp=None, auth_state=None):
    max_walk = max((h["walk_m"] for h in p["by_hour"]), default=0) or 1
    bars = "".join(
        f'<div class="bar-row"><span class="bar-label">{h["hour"]:02d}:00</span> '
        f'<span class="bar-track"><span class="bar" '
        f'style="width:{round(h["walk_m"] / max_walk * 100)}%"></span></span> '
        f'<span class="bar-value">{fmt_m(h["walk_m"])}</span></div>'
        for h in p["by_hour"]
    )
    modes = "".join(
        f'<li><span class="glyph" aria-hidden="true">{MODE_GLYPHS.get(m, "◌")}</span> '
        f'{esc(m)} — {n} leg{"s" if n != 1 else ""}</li>'
        for m, n in sorted(p["by_mode"].items(), key=lambda kv: -kv[1])
    )
    speed = p["walk_speed_mps"]
    body = f"""<h1>patterns</h1>
<section class="headlines">
  <div><strong>{p['days_recorded']}</strong> <span>days recorded</span></div>
  <div><strong>{int(p['steps_total']):,}</strong> <span>steps</span></div>
  <div><strong>{fmt_m(p['walk_distance_m'])}</strong> <span>walked in legs</span></div>
  <div><strong>{p['legs_total']}</strong> <span>legs</span></div>
  <div><strong>{p['conflicts']}</strong> <span>◆ conflicts kept</span></div>
</section>
<h2>walked distance by hour of leg start</h2>
<div class="bars">{bars}</div>
<h2>legs by mode</h2>
<ul class="modes">{modes}</ul>
<h2>walking raw speed</h2>
<p class="note">median {fmt_speed(speed['median'])} · middle half {fmt_speed(speed['p25'])}–{fmt_speed(speed['p75'])} · {speed['n']} walking legs. raw speed includes every red light; that is what it is for.</p>"""
    return chrome("patterns", demo, body, stamp, auth_state)


def render_import(demo, stamp=None, auth_state=None):
    if demo:
        body = """<h1>import</h1>
<p>this deployment runs on synthetic data, so importing is off here.
<a href="https://github.com/casuconsulto/wanderlust">run your own copy</a> and your
health and timeline files stay on your box.</p>
<h2>accepted files</h2>
<ul>
<li>apple health <code>export.xml</code> — walking quantity types</li>
<li>google takeout zip, semantic location history json, or device <code>Timeline.json</code> — activity segments and place visits; coordinates are never stored</li>
<li>wanderlust json — the export shape, re-importable</li>
</ul>
<p class="note">imports are idempotent: the same file twice changes nothing.
raw records are kept as imported; legs and journeys rebuild from them.</p>"""
    else:
        body = """<h1>import</h1>
<div id="drop" class="drop" tabindex="0">
  <p>drop health or timeline files here, or</p>
  <label class="file-label">choose files
    <input id="file-input" type="file" multiple
      accept=".xml,.json,.zip,application/json,text/xml,application/zip">
  </label>
  <p id="import-status" class="note" role="status"></p>
</div>
<h2>accepted files</h2>
<ul>
<li>apple health <code>export.xml</code> — walking quantity types</li>
<li>google takeout zip, semantic location history json, or device <code>Timeline.json</code> — activity segments and place visits; coordinates are never stored</li>
<li>wanderlust json — the export shape, re-importable</li>
</ul>
<p class="note">imports are idempotent: the same file twice changes nothing.
raw records are kept as imported; legs and journeys rebuild from them.</p>"""
    return chrome("import", demo, body, stamp, auth_state)


LOGIN_NEXT_PATHS = ("/", "/trips", "/patterns", "/import")


def safe_next_path(value):
    """post-login destination: pane paths only, never an open redirect."""
    if value in LOGIN_NEXT_PATHS:
        return value
    if (isinstance(value, str) and len(value) == 15
            and value.startswith("/day/")
            and all(c.isdigit() or c == "-" for c in value[5:])):
        return value
    return "/"


def render_login(next_path="/"):
    """the only logged-out private surface: passkey login +
    passcode fallback, no panes, no counts, no export links."""
    nxt = safe_next_path(next_path)
    body = f"""<h1>log in</h1>
<section class="auth-controls" aria-label="auth">
<p class="auth-status" id="auth-status" role="status" aria-live="polite">▲ locked</p>
<div class="auth-actions">
<button id="auth-passkey-login" type="button" data-next="{esc(nxt)}">◆ unlock with passkey</button>
</div>
<form id="auth-passcode-form" data-next="{esc(nxt)}">
<label class="auth-label" for="auth-passcode">passcode</label>
<input id="auth-passcode" name="passcode" type="password"
  autocomplete="current-password" enterkeyhint="go">
<div class="auth-actions">
<button id="auth-passcode-login" type="submit">◆ unlock with passcode</button>
</div>
</form>
</section>"""
    return f"""{head("login")}
<div class="wrap login-wrap">
<header class="top">
  <h1><span aria-hidden="true">●─●─◆</span> wanderlust</h1>
</header>
<p class="tagline">walking telemetry, joined from health samples and timeline segments.</p>
<main class="login-main">
{body}
</main>
</div>
<script src="/app.js" defer></script>
</body>
</html>
"""
