#!/usr/bin/env python3
"""Attic Radio Lab: read-only status page for a listen-only trunk-recorder setup.
Serves the page, GET /rec/<system/YYYY/M/D/file.m4a> (audio, Range supported), and small JSON APIs.
Nothing else; no writes.

Configuration (environment variables, all optional):
  HOST / PORT              bind address (default 127.0.0.1) and port (default 8088)
  RADIO_LAB_TZ             IANA time zone used for "today" and displayed times (default UTC)
  RADIO_LAB_SYSTEM         trunk-recorder shortName; recordings live under recordings/<system>/ (default system1)
  RADIO_LAB_CONTAINER      Docker container name used for the UP/DOWN indicator (default tr-recorder)
  RADIO_LAB_GROUPS         path to a groups JSON file (default web/groups.json; see groups.example.json)
"""
import csv, glob, html, json, os, re, subprocess, sys, time, collections
from datetime import datetime, date, timedelta, timezone
from zoneinfo import ZoneInfo
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

BASE = os.path.dirname(os.path.abspath(__file__))
TR = os.path.join(os.path.dirname(BASE), "trunk-recorder")
REC = os.path.realpath(os.path.join(TR, "recordings"))
CSV = os.path.join(TR, "talkgroups.csv")
LOGS = os.path.join(TR, "logs")
ENC = os.path.join(BASE, "encrypted_tgs.txt")
LOCAL_TZ = ZoneInfo(os.environ.get("RADIO_LAB_TZ", "UTC"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8088"))
SYSTEM = os.environ.get("RADIO_LAB_SYSTEM", "system1")
CONTAINER = os.environ.get("RADIO_LAB_CONTAINER", "tr-recorder")
GROUPS_FILE = os.environ.get("RADIO_LAB_GROUPS", os.path.join(BASE, "groups.json"))
AUDIO_RE = re.compile(r"^" + re.escape(SYSTEM) + r"/\d{4}/\d{1,2}/\d{1,2}/[A-Za-z0-9._\-]+\.m4a$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TG_RE = re.compile(r"^\d{1,8}$")
MAX_EXPAND = 100
MAX_RECENT = 80
KEEP_DAYS = 14
ALLOW_FILE = os.path.join(os.path.dirname(BASE), "transcribe", "allowlist.txt")
SKIP_STATUSES = {"skipped_silence", "skipped_short", "skipped_filler"}

UNKNOWN_GROUP = "Unknown \u2013 heard"
UNKNOWN_BLURB = "Heard on the air but not in the talkgroup list."

def _load_groups():
    """Display groups. With a groups JSON file: its groups, in order, plus a default group; each talkgroup-list Category is
    mapped to a group by "category_map". Without one: every Category in talkgroups.csv becomes its own group."""
    cfg = {}
    try:
        with open(GROUPS_FILE, encoding="utf-8") as f: cfg = json.load(f)
    except (OSError, ValueError):
        pass
    groups = [(g["name"], g.get("blurb", "")) for g in cfg.get("groups", []) if g.get("name")]
    cmap = dict(cfg.get("category_map", {}))
    default = cfg.get("default_group", "Other channels")
    if groups:
        if default not in dict(groups): groups.append((default, ""))
    else:
        default = None
        try:
            with open(CSV, encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    c = r.get("Category") or "Uncategorized"
                    if c not in dict(groups): groups.append((c, ""))
        except OSError:
            pass
    groups.append((UNKNOWN_GROUP, UNKNOWN_BLURB))
    return groups, cmap, default

GROUPS, CATEGORY_MAP, DEFAULT_GROUP = _load_groups()  # GROUPS = [(name, blurb)] in display order
BLURB = dict(GROUPS)

def group_for(tg, cat, tag):
    if CATEGORY_MAP.get(cat) in BLURB: return CATEGORY_MAP[cat]
    if DEFAULT_GROUP is None: return cat or "Uncategorized"
    return DEFAULT_GROUP

_cache = {}
def load_calls():
    """All trunk-recorder call JSONs, parsed once per file (they never change). Skips transcript .stt.json files."""
    out = []
    for f in glob.glob(os.path.join(REC, SYSTEM, "*", "*", "*", "*.json")):
        if f.endswith(".stt.json"): continue
        j = _cache.get(f)
        if j is None:
            try:
                d = json.load(open(f))
                j = {"tg": int(d["talkgroup"]), "t": int(d["start_time"]), "enc": int(d.get("encrypted", 0)),
                     "len": d.get("call_length_ms", 0) / 1000.0, "patched": d.get("patched_talkgroups") or [],
                     "tag": d.get("talkgroup_tag") or "", "file": os.path.relpath(f, REC)[:-5]}
            except Exception:
                j = {"bad": True}
            _cache[f] = j
        if not j.get("bad"): out.append(j)
    return out

def fmt(t, today):
    d = datetime.fromtimestamp(t, LOCAL_TZ)
    s = d.strftime("%-I:%M %p")
    z = d.strftime(" %Z")
    return s + z if d.date() == today else d.strftime("%a %b %-d, ") + s + z

def recorder_status():
    up = None
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", CONTAINER], capture_output=True, text=True, timeout=4)
        up = r.stdout.strip() == "running"
    except Exception:
        pass
    cc, rate = None, None
    try:
        fs = sorted(glob.glob(os.path.join(LOGS, "*_00.log")))
        if fs:
            with open(fs[-1], "rb") as fh:
                fh.seek(0, 2); fh.seek(max(0, fh.tell() - 200000))
                txt = fh.read().decode("utf-8", "ignore")
            m = re.findall(r"(\d+\.\d+) MHz\s+(\d+) msg/sec", txt)
            if m: cc, rate = m[-1]
            if up is None: up = (time.time() - os.path.getmtime(fs[-1])) < 120
    except Exception:
        pass
    return up, cc, rate

_tgmap = {"mt": None, "m": {}, "tag": {}}
def tg_names():
    mt = os.path.getmtime(CSV)
    if _tgmap["mt"] != mt:
        m, tags = {}, {}
        for r in csv.DictReader(open(CSV)):
            tg = int(r["Decimal"])
            m[tg] = (r["Alpha Tag"], group_for(tg, r["Category"], r["Alpha Tag"]))
            tags[tg] = r["Tag"]
        _tgmap["m"], _tgmap["tag"], _tgmap["mt"] = m, tags, mt
    return _tgmap["m"]

def tg_tag(tg):
    tg_names()
    return _tgmap["tag"].get(tg, "")

def live_js():
    js = open(os.path.join(BASE, "live.js")).read()
    js = js.replace("__GROUPS__", json.dumps([g for g, _ in GROUPS]))
    page = os.path.join(BASE, "page.js")
    if os.path.isfile(page):
        js += "\n" + open(page).read()
    return js

_ccache = {}
def api_calls(since):
    """Metadata for recordings whose m4a is complete (mtime >= 3 s old) and newer than `since` (an m4a mtime cursor)."""
    now = time.time(); ready_before = now - 3.0
    names = tg_names(); out = []
    for off in (0, 1):  # UTC date dirs: today and yesterday
        d = datetime.fromtimestamp(now - off * 86400, ZoneInfo("UTC"))
        folder = os.path.join(REC, SYSTEM, "%04d" % d.year, "%d" % d.month, "%d" % d.day)
        if not os.path.isdir(folder): folder = os.path.join(REC, SYSTEM, "%04d" % d.year, "%02d" % d.month, "%02d" % d.day)
        try: it = list(os.scandir(folder))
        except OSError: continue
        for e in it:
            if not e.name.endswith(".m4a"): continue
            try: st = e.stat()
            except OSError: continue
            if st.st_mtime <= since or st.st_mtime > ready_before or st.st_size < 500: continue
            stem = e.name[:-4]; jf = os.path.join(folder, stem + ".json")
            j = _ccache.get(jf)
            if j is None:
                try:
                    dd = json.load(open(jf)); j = {"tg": int(dd["talkgroup"]), "enc": int(dd.get("encrypted", 0)), "t": int(dd["start_time"]), "len": dd.get("call_length_ms", 0) / 1000.0}
                    _ccache[jf] = j
                except Exception: continue
            if j["enc"]: continue
            nm, grp = names.get(j["tg"], ("Unknown", "Unknown \u2013 heard"))
            out.append({"ready": st.st_mtime, "t": j["t"], "time": datetime.fromtimestamp(j["t"], LOCAL_TZ).strftime("%-I:%M:%S %p %Z"), "len": round(j["len"], 1),
                        "tg": j["tg"], "name": nm, "group": grp,
                        "url": "/rec/" + os.path.relpath(os.path.join(folder, e.name), REC)})
    out.sort(key=lambda c: c["ready"]); out = out[:40]
    cursor = out[-1]["ready"] if out else max(since, ready_before)
    return {"now": now, "cursor": cursor, "calls": out}

def parse_hide(qs, default=True):
    """hide=1 (default) hides processed silent/short/filler calls; hide=0 shows them. Any other value is ignored."""
    m = re.search(r"(?:^|&)hide=([01])(?:&|$)", qs)
    return (m.group(1) == "1") if m else default

def bad_hide(qs):
    """True when a hide= parameter is present but is not exactly 0 or 1."""
    return bool(re.search(r"(?:^|&)hide=", qs)) and not re.search(r"(?:^|&)hide=[01](?:&|$)", qs)

def parse_day(s):
    """Return a date if s is YYYY-MM-DD within the 14-day retention window (today, local time, back 14 days). Else None."""
    if not s or not DAY_RE.match(s): return None
    try: d = date.fromisoformat(s)
    except ValueError: return None
    today = datetime.now(LOCAL_TZ).date()
    if d > today or d < today - timedelta(days=KEEP_DAYS): return None
    return d

def rec_folders(day):
    """Recording dirs that may hold calls whose local calendar date is `day`. Folders are UTC and often unpadded."""
    start = datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ)
    end = start + timedelta(days=1)
    udates = {start.astimezone(timezone.utc).date(), (end - timedelta(seconds=1)).astimezone(timezone.utc).date()}
    out = []
    for d in sorted(udates):
        for mo, da in ((str(d.month), str(d.day)), ("%02d" % d.month, "%02d" % d.day)):
            p = os.path.join(REC, SYSTEM, "%04d" % d.year, mo, da)
            if os.path.isdir(p) and p not in out: out.append(p)
    return out

def read_transcript(base):
    try:
        with open(base + ".txt", encoding="utf-8", errors="replace") as f:
            return f.read(600).strip()
    except OSError:
        return ""

_stt_cache = {}   # base path -> (text, status) once a .stt.json exists (never changes after that)
PENDING_WINDOW_S = 600
def read_stt(base):
    """Return (text, status). status is None when the worker has not written a result yet."""
    hit = _stt_cache.get(base)
    if hit is not None: return hit
    try:
        with open(base + ".stt.json", encoding="utf-8") as f:
            status = (json.load(f).get("status") or "")
    except OSError:
        return read_transcript(base), None
    except ValueError:
        return read_transcript(base), None
    res = (read_transcript(base), status)
    _stt_cache[base] = res
    return res

def _call_from_json(jf, folder, stem, names):
    j = _ccache.get(jf)
    if j is None:
        try:
            dd = json.load(open(jf))
            j = {"tg": int(dd["talkgroup"]), "enc": int(dd.get("encrypted", 0)), "t": int(dd["start_time"]), "len": dd.get("call_length_ms", 0) / 1000.0}
            _ccache[jf] = j
        except Exception:
            return None
    if j.get("enc"): return None
    nm, grp = names.get(j["tg"], ("Unknown", "Unknown \u2013 heard"))
    rel = os.path.relpath(os.path.join(folder, stem + ".m4a"), REC)
    dt = datetime.fromtimestamp(j["t"], LOCAL_TZ)
    ts = dt.strftime("%-I:%M:%S %p %Z")
    if dt.date() != datetime.now(LOCAL_TZ).date():
        ts = dt.strftime("%a %b %-d, ") + ts
    base = os.path.join(folder, stem)
    text, status = read_stt(base)
    pending = status is None and not text and j["tg"] in allow_set() and (time.time() - j["t"]) < PENDING_WINDOW_S
    return {"t": j["t"], "time": ts, "day": dt.date().isoformat(),
            "len": round(j["len"], 1), "tg": j["tg"], "name": nm, "group": grp, "tag": tg_tag(j["tg"]),
            "url": "/rec/" + rel, "text": text, "status": status or "", "pending": pending}

def iter_calls_for_day(day, tg=None):
    lo = datetime(day.year, day.month, day.day, tzinfo=LOCAL_TZ).timestamp()
    hi = lo + 86400
    prefix = ("%d-" % tg) if tg is not None else None
    names = tg_names()
    for folder in rec_folders(day):
        try: it = list(os.scandir(folder))
        except OSError: continue
        for e in it:
            if not e.name.endswith(".m4a"): continue
            if prefix and not e.name.startswith(prefix): continue
            try:
                if e.stat().st_size < 500: continue
            except OSError: continue
            stem = e.name[:-4]
            rec = _call_from_json(os.path.join(folder, stem + ".json"), folder, stem, names)
            if not rec or not (lo <= rec["t"] < hi): continue
            if tg is not None and rec["tg"] != tg: continue
            yield rec

_allow = {"mt": None, "s": set()}
def allow_set():
    try: mt = os.path.getmtime(ALLOW_FILE)
    except OSError: return _allow["s"]
    if _allow["mt"] != mt:
        ids = set()
        try:
            for line in open(ALLOW_FILE):
                line = line.split("#", 1)[0].strip()
                if line.isdigit(): ids.add(int(line))
        except OSError:
            ids = set()
        _allow["s"], _allow["mt"] = ids, mt
    return _allow["s"]

FILLER_STATUSES = SKIP_STATUSES | {"skipped_encrypted"}
_TONE_STRONG = re.compile(r"^(?:b+l*e+e*p+s?|beeping|boops?|tones?|toning|bells?|buzz(?:es|ing|er)?|sirens?|music|noise|static|chirp(?:s|ing)?|"
                          r"silence|click(?:s|ing)?|hiss(?:ing)?|ding|dong|dings|blank)$")
_TONE_WEAK = re.compile(r"^(?:rings?|ringing|birds?|wailing|and|a|of|the|sound|sounds|sounding|playing|plays|out|blank_audio|audio)$")
def is_tone_text(text):
    """True when a transcript is only a non-speech caption/artifact: beeps and tones ("Beep, beep, beep."), bracketed or
    ALL-CAPS sound captions ("[BLANK_AUDIO]", "BELL RINGS", "BIRDS CHIRP"). Any real words keep the call visible."""
    t = (text or "").strip()
    if not t: return False
    if re.fullmatch(r"[\[\(\*][^\]\)\*]*[\]\)\*][\s.!]*", t): return True
    letters = re.sub(r"[^A-Za-z]", "", t)
    if len(letters) >= 5 and t.upper() == t and not re.search(r"\d", t): return True
    toks = re.findall(r"[a-z_]+", t.lower())
    if not toks or re.search(r"\d", t): return False
    return all(_TONE_STRONG.match(w) or _TONE_WEAK.match(w) for w in toks) and any(_TONE_STRONG.match(w) for w in toks)

def is_filler(c):
    """True if the call is silent/filler/tone-only: the worker processed it and it has no transcript (silence, short,
    filler, encrypted), or its transcript is only beeps/tones/sound captions. Pending calls, calls the worker has not
    reached yet, and channels that are not transcribed are not filler (we cannot tell)."""
    if c.get("pending"): return False
    if c.get("text"): return is_tone_text(c["text"])
    return (c.get("status") or "") in FILLER_STATUSES

def apply_hide(calls, hide, cap):
    hidden = sum(1 for c in calls if is_filler(c))
    vis = [c for c in calls if not is_filler(c)] if hide else list(calls)
    return vis[:cap], len(calls), hidden if hide else 0

def api_channel_calls(tg, day, hide=True):
    calls = sorted(iter_calls_for_day(day, tg), key=lambda c: -c["t"])
    shown, total, hidden = apply_hide(calls, hide, MAX_EXPAND)
    for c in shown: annotate(c)
    return {"tg": tg, "day": day.isoformat(), "total": total, "shown": len(shown), "hidden": hidden, "calls": shown}

def status_payload(calls=None, today=None, tgs_n=None, heard_n=None):
    now = datetime.now(LOCAL_TZ)
    if today is None: today = now.date()
    if calls is None: calls = load_calls()
    up, cc, rate = recorder_status()
    today_calls = [c for c in calls if not c.get("enc") and datetime.fromtimestamp(c["t"], LOCAL_TZ).date() == today]
    last = max((c["t"] for c in today_calls), default=0)
    if tgs_n is None:
        try: tgs_n = sum(1 for _ in csv.DictReader(open(CSV)))
        except OSError: tgs_n = 0
    if heard_n is None:
        heard_n = len({c["tg"] for c in calls if not c.get("enc")})
    state = "UP" if up else "DOWN" if up is False else "unknown"
    cc_txt = ("%s MHz (%s msg/sec)" % (cc, rate)) if cc else "not read yet"
    last_txt = fmt(last, today) if last else "\u2014"
    esc = html.escape
    state_html = '<span class="ok">UP</span>' if up else ('<span class="enc">DOWN</span>' if up is False else "unknown")
    html_s = ('<p><b>Listen only.</b> Recorder <b>%s</b> \u00b7 Control <b>%s</b> \u00b7 <b>%d</b> calls today \u00b7 Last call <b>%s</b></p>'
              '<p>%d of %d channels heard \u00b7 %s</p>'
              % (state_html, esc(cc_txt), len(today_calls), esc(last_txt), heard_n, tgs_n, esc(now.strftime("%a %b %-d, %-I:%M:%S %p %Z"))))
    return {"up": up, "cc": cc, "rate": rate, "today": len(today_calls), "last": last, "last_time": last_txt,
            "heard": heard_n, "channels": tgs_n, "now": now.strftime("%a %b %-d, %-I:%M:%S %p %Z"), "html": html_s,
            "state": state, "cc_txt": cc_txt}

def api_recent(day, q="", tag="", days=1, hide=True):
    calls = []
    today = datetime.now(LOCAL_TZ).date()
    for i in range(max(1, min(int(days), KEEP_DAYS))):
        d = day - timedelta(days=i)
        if d < today - timedelta(days=KEEP_DAYS):
            break
        calls.extend(iter_calls_for_day(d))
    q, tag = (q or "").strip().lower(), (tag or "").strip().lower()
    if q:
        calls = [c for c in calls if q in c["name"].lower() or q in (c.get("text") or "").lower() or q == str(c["tg"]) or q in (c.get("group") or "").lower()]
    if tag:
        def bucket(t):
            t = (t or "").lower()
            if "fire" in t: return "fire"
            if "ems" in t: return "ems"
            if "law" in t: return "law"
            return "other"
        calls = [c for c in calls if bucket(c.get("tag")) == tag]
    calls.sort(key=lambda c: -c["t"])
    st = status_payload()
    shown, total, hidden = apply_hide(calls, hide, MAX_RECENT)
    return {"day": day.isoformat(), "total": total, "shown": len(shown), "hidden": hidden, "calls": shown, "status": st}

STREETS = r"St|Street|Ave|Avenue|Dr|Drive|Rd|Road|Blvd|Boulevard|Cir|Circle|Ln|Lane|Hwy|Highway|Ct|Court|Way|Pkwy|Parkway"
ADDR_RE = re.compile(r"(?<![\d-])\b\d{2,5}\s+(?:(?:[A-Za-z][A-Za-z']*|\d{1,3}(?:st|nd|rd|th))\s+){1,3}?(?:%s)\b" % STREETS, re.I)
KEYWORDS = ["structure fire", "working fire", "fully involved", "smoke", "accident", "collision", "wreck", "rollover",
            "entrapment", "medical", "cardiac", "chest pain", "unresponsive", "not breathing", "gunshot", "shooting",
            "pursuit", "officer down", "shots fired", "fire alarm", "hazmat", "drowning"]
KW_RE = re.compile(r"\b(?:%s)\b" % "|".join(sorted((re.escape(k) for k in KEYWORDS), key=len, reverse=True)), re.I)

def analyze(text):
    """Return (parts, hits). parts = [[text, 0|1], ...] with 1 = matched span; hits = unique lowercase matches (max 8).
    parts is None when nothing matched."""
    if not text: return None, []
    spans = [(m.start(), m.end()) for m in ADDR_RE.finditer(text)] + [(m.start(), m.end()) for m in KW_RE.finditer(text)]
    if not spans: return None, []
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]: merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else: merged.append((a, b))
    parts, pos, hits = [], 0, []
    for a, b in merged:
        if a > pos: parts.append([text[pos:a], 0])
        parts.append([text[a:b], 1]); pos = b
        h = " ".join(text[a:b].lower().split())
        if h not in hits: hits.append(h)
    if pos < len(text): parts.append([text[pos:], 0])
    return parts, hits[:8]

def annotate(c):
    parts, hits = analyze(c.get("text") or "")
    if parts: c["parts"] = parts
    c["hits"] = hits
    return c

def tab_for(tag):
    t = (tag or "").lower()
    if t.startswith("fire") or "ems" in t: return "fire"
    if t.startswith("law"): return "police"
    return "other"

INCIDENT_GAP_S = 240
MAX_INCIDENTS = 150
MAX_INCIDENT_CALLS = 80
TABS = ("fire", "police", "other", "notable", "counts")

def _range_label(a, b, show_date):
    da, db = datetime.fromtimestamp(a, LOCAL_TZ), datetime.fromtimestamp(b, LOCAL_TZ)
    pre = da.strftime("%a %b %-d, ") if show_date else ""
    if int(a) // 60 == int(b) // 60: return pre + da.strftime("%-I:%M %p %Z")
    if da.strftime("%p") == db.strftime("%p"): return pre + da.strftime("%-I:%M") + "\u2013" + db.strftime("%-I:%M %p %Z")
    return pre + da.strftime("%-I:%M %p") + "\u2013" + db.strftime("%-I:%M %p %Z")

def build_incidents(calls, today):
    """Fold calls on the same talkgroup into incidents: a new incident starts when the gap since the previous call ended
    is more than INCIDENT_GAP_S seconds. Calls must already be filtered (hide=1 drops silent/filler/tone-only calls BEFORE
    this runs, so they neither form incidents nor bridge two spoken calls into one). Returns incidents, oldest-call-first inside each."""
    by_tg = collections.defaultdict(list)
    for c in calls: by_tg[c["tg"]].append(c)
    out = []
    for tg, cs in by_tg.items():
        cs.sort(key=lambda c: c["t"])
        group = []; last_end = None
        def flush(group):
            if not group: return
            for c in group: annotate(c)
            first, last = group[0], group[-1]
            start, end = first["t"], max(c["t"] + c["len"] for c in group)
            hits = []
            for c in group:
                for h in c.get("hits", []):
                    if h not in hits: hits.append(h)
            pick = next((c for c in group if c.get("text") and ADDR_RE.search(c["text"])), None)
            if not pick: pick = next((c for c in group if c.get("hits")), None)
            if not pick: pick = next((c for c in group if c.get("text")), None)
            summ = ""; sparts = None
            if pick:
                summ = " ".join(pick["text"].split())
                if len(summ) > 140: summ = summ[:139].rstrip() + "\u2026"
                sparts, _ = analyze(summ)
            shown = group[-MAX_INCIDENT_CALLS:]
            inc = {"id": "%d-%d" % (tg, first["t"]), "tg": tg, "name": first["name"], "group": first["group"], "tag": first["tag"],
                   "tab": tab_for(first["tag"]), "day": first["day"], "start": start, "end": end,
                   "label": _range_label(start, end, first["day"] != today.isoformat()),
                   "count": len(group), "more": len(group) - len(shown), "notable": bool(hits), "hits": hits[:8],
                   "pending": sum(1 for c in group if c.get("pending")), "summary": summ,
                   "calls": [{k: c[k] for k in ("t", "time", "len", "url", "text", "status", "pending", "hits") if k in c} |
                             ({"parts": c["parts"]} if "parts" in c else {}) for c in shown]}
            for c, o in zip(shown, inc["calls"]):
                o["time"] = datetime.fromtimestamp(c["t"], LOCAL_TZ).strftime("%-I:%M:%S %p")
            if sparts: inc["summary_parts"] = sparts
            out.append(inc)
        for c in cs:
            if last_end is not None and c["t"] - last_end > INCIDENT_GAP_S:
                flush(group); group = []; last_end = None
            group.append(c)
            end = c["t"] + c["len"]
            last_end = end if last_end is None else max(last_end, end)
        flush(group)
    out.sort(key=lambda i: -i["end"])
    return out

def api_incidents(day, days, tab, q, hide):
    today = datetime.now(LOCAL_TZ).date()
    calls = []
    for i in range(days):
        d = day - timedelta(days=i)
        if d < today - timedelta(days=KEEP_DAYS): break
        calls.extend(iter_calls_for_day(d))
    hidden = sum(1 for c in calls if is_filler(c)) if hide else 0
    if hide: calls = [c for c in calls if not is_filler(c)]
    incs = build_incidents(calls, today)
    q = (q or "").strip().lower()
    if q:
        incs = [i for i in incs if q in i["name"].lower() or q == str(i["tg"]) or q in (i["group"] or "").lower()
                or any(q in (c.get("text") or "").lower() for c in i["calls"])]
    counts = {"fire": 0, "police": 0, "other": 0, "notable": 0}
    for i in incs:
        counts[i["tab"]] += 1
        if i["notable"]: counts["notable"] += 1
    if tab == "counts": sel = []
    elif tab == "notable": sel = [i for i in incs if i["notable"]]
    else: sel = [i for i in incs if i["tab"] == tab]
    total = len(sel)
    return {"day": day.isoformat(), "days": days, "tab": tab, "q": q, "hide": hide, "counts": counts, "total": total,
            "shown": min(total, MAX_INCIDENTS), "hidden_calls": hidden, "gap_s": INCIDENT_GAP_S, "incidents": sel[:MAX_INCIDENTS]}

def call_html(c, show_ch=True):
    esc = html.escape
    meta = "%s \u00b7 %ss" % (esc(c["time"]), c["len"])
    if show_ch: meta += " \u00b7 TG %d %s" % (c["tg"], esc(c["name"]))
    search = esc(("%s %s %s %s" % (c.get("name", ""), c["tg"], c.get("text") or "", c.get("group") or "")).lower())
    tag = esc((c.get("tag") or "").lower())
    bits = ['<div class="call" data-url="%s" data-tag="%s" data-search="%s">' % (esc(c["url"]), tag, search),
            '<div class="callmeta">%s</div>' % meta,
            '<audio controls preload="none" src="%s"></audio>' % esc(c["url"])]
    if c.get("text"):
        bits.append('<div class="rt"><b>rough transcript:</b> %s</div>' % esc(c["text"]))
    elif c.get("pending"):
        bits.append('<div class="rt pending">transcribing…</div>')
    bits.append("</div>")
    return "".join(bits)

def build_page():
    now = datetime.now(LOCAL_TZ); today = now.date()
    tgs = {}
    for r in csv.DictReader(open(CSV)):
        tg = int(r["Decimal"])
        tgs[tg] = {"tg": tg, "name": r["Alpha Tag"], "desc": r["Description"], "tagtype": r["Tag"],
                   "group": group_for(tg, r["Category"], r["Alpha Tag"]), "known": True}
    try:
        enc = {int(x) for x in open(ENC).read().split() if x.isdigit()}
    except OSError:
        enc = set()
    calls = load_calls()
    by = collections.defaultdict(list)
    for c in calls: by[c["tg"]].append(c)
    for tg in by:
        if tg not in tgs:
            tgs[tg] = {"tg": tg, "name": "Unknown", "desc": "Not in the talkgroup list", "tagtype": "", "group": "Unknown \u2013 heard", "known": False}
    for tg, d in tgs.items():
        cs = by.get(tg, [])
        d["total"] = len(cs)
        d["today"] = sum(1 for c in cs if datetime.fromtimestamp(c["t"], LOCAL_TZ).date() == today)
        latest = max(cs, key=lambda c: c["t"]) if cs else None
        d["last"] = latest["t"] if latest else 0
        d["file"] = latest["file"] if latest else None
        d["llen"] = latest["len"] if latest else 0
        d["lt"] = latest["t"] if latest else 0
        d["flag_enc"] = any(c["enc"] for c in cs)
        d["listed_enc"] = tg in enc
        pk = collections.Counter(p for c in cs for p in c["patched"] if p != tg and p in tgs and tgs[p]["known"])
        d["patch"] = [p for p, _ in pk.most_common(3)]
    up, cc, rate = recorder_status()
    heard_n = sum(1 for d in tgs.values() if d["total"])
    esc = html.escape
    st = status_payload(calls=calls, today=today, tgs_n=len(tgs), heard_n=heard_n)
    def row(d):
        if d["flag_enc"] or (d["listed_enc"] and not d["total"]):
            status = '<span class="enc">encrypted, can\'t hear</span>'
            expandable = False
        elif d["total"]:
            status = '<span class="ok">heard</span>'
            if d["listed_enc"]: status += '<br><small>listed encrypted, but not flagged by our decoder</small>'
            expandable = True
        else:
            status = '<span class="no">not heard yet</span>'
            expandable = False
        desc = esc(d["desc"])
        if not d["known"] and d["patch"]:
            desc += "<br><small>Patched together with " + ", ".join("%d %s" % (p, esc(tgs[p]["name"])) for p in d["patch"]) + " (probably the same agency)</small>"
        last = fmt(d["last"], today) if d["last"] else "\u2014"
        play = ""
        if d["file"] and not d["flag_enc"] and os.path.isfile(os.path.join(REC, d["file"] + ".m4a")):
            try:
                with open(os.path.join(REC, d["file"] + ".txt"), encoding="utf-8", errors="replace") as tf: ttxt = tf.read(600).strip()
            except OSError: ttxt = ""
            url = "/rec/%s.m4a" % esc(d["file"])
            meta = datetime.fromtimestamp(d["lt"], LOCAL_TZ).strftime("%-I:%M:%S %p") + " \u00b7 %ss" % round(d["llen"], 1)
            if ttxt: tx = '<div class="ctext" title="%s"><b class="rtl">rough transcript:</b> %s</div>' % (esc(ttxt), esc(ttxt))
            else: tx = '<div class="ctext none">no transcript</div>'
            play = ('<div class="lcall"><div class="crow" data-url="%s"><button type="button" class="pbtn" aria-label="Play">\u25B6</button>'
                    '<div class="cmeta">%s</div>%s</div></div>' % (url, meta, tx))
        if expandable:
            label = ("%d today" % d["today"]) if d["today"] else "History"
            today_cell = '<button type="button" class="exp" aria-label="Show earlier calls for %s">%s \u25be</button>' % (esc(d["name"]), label)
        else:
            today_cell = str(d["today"])
        cls = "h" if d["total"] else "z"
        attrs = ' class="%s" data-tg="%d" data-name="%s" data-desc="%s" data-tag="%s" data-heard="%s" data-last="%d" data-today="%d"' % (
            cls, d["tg"], esc(d["name"].lower()), esc(d["desc"].lower()), esc((d.get("tagtype") or "").lower()),
            "1" if d["total"] else "0", d["last"], d["today"])
        if expandable:
            attrs += ' tabindex="0" aria-expanded="false" title="Click to show earlier calls"'
        return ('<tr%s><td class="n">%d</td><td><a href="#" class="chname" data-tg="%d" data-name="%s"><b>%s</b></a><div class="d">%s</div></td><td>%s</td><td>%s</td><td class="n">%s</td><td>%s</td></tr>'
                % (attrs, d["tg"], d["tg"], esc(d["name"]), esc(d["name"]), desc, status, last, today_cell, play))
    parts = []
    for name, blurb in GROUPS:
        rows = sorted([d for d in tgs.values() if d["group"] == name], key=lambda d: (-d["today"], -d["last"], d["tg"]))
        if not rows: continue
        hn = sum(1 for d in rows if d["total"]); tc = sum(d["today"] for d in rows)
        parts.append('<details%s><summary><b>%s</b> <span class="cnt">%d of %d heard \u00b7 %d calls today</span></summary><p class="bl">%s</p>'
                     '<table><thead><tr><th>TG</th><th>Channel</th><th>Status</th><th>Last heard</th><th>Today</th><th>Latest call</th></tr></thead><tbody>%s</tbody></table></details>'
                     % (" open" if tc else "", esc(name), hn, len(rows), tc, esc(blurb), "".join(row(d) for d in rows)))
    minday = (today - timedelta(days=KEEP_DAYS)).isoformat()
    page = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Attic Radio Lab</title><style>
*{box-sizing:border-box}[hidden]{display:none!important}
body{font:16px/1.45 system-ui,sans-serif;margin:0;background:#f4f5f7;color:#1c2330}
button{font:inherit;color:inherit}
.sticky{position:sticky;top:0;z-index:20;background:#14263d;color:#fff;padding:10px 16px 8px;border-bottom:1px solid #0b1724}
h1{margin:0 0 4px;font-size:1.25em}
#hdrstats p{margin:2px 0;font-size:.92em;color:#d6e0ee}#hdrstats b{color:#fff}
.ok{color:#3dce6e;font-weight:600}.enc{color:#ff8a80;font-weight:600}main .ok{color:#0a7a35}main .enc{color:#b42318}
.live{background:#0d1b2e;border:1px solid #2c4a6e;border-radius:10px;padding:8px 12px;margin:8px 0 0}
#livebtn{font-size:1.05em;font-weight:700;padding:10px 18px;border:0;border-radius:8px;background:#1f9d55;color:#fff;min-width:160px;cursor:pointer}
#livebtn:focus-visible,#q:focus-visible,.tab:focus-visible,.pbtn:focus-visible,.incsum:focus-visible,.chname:focus-visible,.btn:focus-visible,.exp:focus-visible,select:focus-visible,input:focus-visible{outline:2px solid #3b8eea;outline-offset:2px}
#livebtn.on{background:#c0392b}#livestat{margin-left:8px;color:#9fb6d3;font-size:.9em}
#np{margin:6px 0 2px;font-weight:600;color:#fff;min-height:1.2em}#ql{margin:2px 0 4px 18px;padding:0;color:#c5d3e6;font-size:.88em}
.live details{background:transparent;border:0;margin:6px 0 0;padding:0}.live summary{color:#9fb6d3;font-size:.9em;cursor:pointer}
#flt label{display:inline-block;margin:3px 12px 3px 0;color:#d6e0ee;font-size:.88em}
.warn{background:#fff6d6;color:#6b5400;border-bottom:1px solid #ecdca0;padding:6px 16px;margin:0;font-size:.8em}
#toolbar{background:#fff;border-bottom:1px solid #d9dde3;padding:8px 16px;display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center}
#toolbar label{font-size:.88em;color:#3a4454;display:flex;align-items:center;gap:6px}
#q{min-width:200px;flex:1;max-width:420px;padding:6px 8px;border:1px solid #c5d0de;border-radius:6px;font:inherit}
select,input[type=date]{padding:6px 8px;border:1px solid #c5d0de;border-radius:6px;font:inherit;background:#fff}
#tabs{display:flex;flex-wrap:wrap;gap:6px;padding:8px 16px;background:#eaeef3;border-bottom:1px solid #d9dde3}
.tab{border:1px solid #c5d0de;background:#fff;border-radius:18px;padding:6px 14px;cursor:pointer;font-size:.95em}
.tab[aria-selected=true]{background:#14263d;color:#fff;border-color:#14263d}
.tab .n{opacity:.75;margin-left:4px;font-size:.85em}
main{padding:10px 16px 24px;max-width:1100px;margin:auto}
.note{color:#5a6678;font-size:.88em;margin:6px 0 10px}
.inc{background:#fff;border:1px solid #d9dde3;border-left:5px solid #c5ccd6;border-radius:8px;margin:10px 0;padding:8px 12px}
.inc.notable{border-left-color:#e8590c;background:#fffaf5}
.inchead{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center}
.chname{background:none;border:0;padding:0;font-weight:700;color:#0b4a8f;cursor:pointer;text-decoration:underline;text-underline-offset:2px;text-align:left}
a.chname{color:#0b4a8f}
.when{color:#4a5568;font-size:.9em}
.badge{display:inline-block;border-radius:10px;background:#eef0f3;color:#3a4454;padding:1px 8px;font-size:.78em}
.badge.nb{background:#ffe3d1;color:#9a3a00;font-weight:600}.badge.pn{background:#e6f0ff;color:#0b4a8f}
.btn{border:1px solid #c5d0de;background:#fff;border-radius:6px;padding:3px 10px;cursor:pointer;font-size:.88em}
.btn:hover{background:#eef4fb}.spacer{flex:1}
.incsum{display:block;width:100%;text-align:left;background:none;border:0;padding:6px 0 2px;cursor:pointer;font-size:1em;color:#1c2330}
.incsum .car{color:#7a8494;margin-left:6px}.incsum .none{color:#8a93a3;font-style:italic}
.incbody{margin-top:6px;border-top:1px solid #eef0f3}
.crow{display:grid;grid-template-columns:34px 78px 1fr;gap:6px 8px;align-items:start;padding:6px 0;border-bottom:1px solid #f1f3f6}
.crow:last-child{border-bottom:0}
.crow.playing{background:#eef7ee}
.pbtn{width:30px;height:30px;border-radius:50%;border:1px solid #9fb0c7;background:#fff;cursor:pointer;padding:0;line-height:1;font-size:13px}
.pbtn:hover{background:#e8f0fb}
.cmeta{font-size:.78em;color:#6a7486;line-height:1.3;padding-top:3px}
.ctext{word-break:break-word}.ctext.none{color:#9aa3b2;font-style:italic}
b.hl{background:#fff1b8;font-weight:700;padding:0 1px;border-radius:2px}
.foot-tag{color:#7a8494;font-size:.75em;margin-top:4px}
#followhead{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;margin:6px 0 8px}
#followhead h2{margin:0;font-size:1.1em}
#flog{background:#fff;border:1px solid #d9dde3;border-radius:8px;padding:4px 12px}
.daybar{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:4px 0 8px;font-size:.9em}
.daybtn,.exp{background:#fff;border:1px solid #c5d0de;border-radius:6px;padding:4px 8px;cursor:pointer}
.exp{white-space:nowrap}.daybtn:hover,.exp:hover{background:#eef4fb}
.dayinp{padding:4px 6px;border:1px solid #c5d0de;border-radius:6px}.dayhint{color:#7a8494;font-size:.85em}
.daynote{color:#5a6678;font-size:.88em;margin:4px 0 8px}
#groups details{background:#fff;border:1px solid #d9dde3;border-radius:8px;margin:10px 0;padding:6px 10px}
summary{cursor:pointer;padding:6px 0}.cnt{color:#5a6678;font-size:.85em;margin-left:6px}
.bl{margin:2px 0 8px;color:#4a5568;font-size:.9em}
table{width:100%;border-collapse:collapse;font-size:.92em}th{text-align:left;color:#5a6678;font-weight:600;border-bottom:1px solid #d9dde3;padding:4px}
td{padding:6px 4px;border-bottom:1px solid #eef0f3;vertical-align:top}td.n{text-align:right;white-space:nowrap}
.d{color:#4a5568;font-size:.88em}small{color:#7a5a00}.no{color:#7a8494}
tr.z{opacity:.72}audio{height:30px;width:190px}
.rt{color:#5a6678;font-size:.82em;margin-top:3px;max-width:360px}.rt b{font-weight:600;color:#4a5568}
.lcall{max-width:340px}.lcall .crow{grid-template-columns:34px 1fr;padding:0;border-bottom:0;border-radius:6px}.lcall .cmeta{grid-column:2;padding-top:0}.lcall .ctext{grid-column:2;font-size:.85em;color:#3b4658;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}.lcall .ctext.none{color:#9aa3b2}.lcall .rtl{font-weight:600;color:#6a7486}
tr[data-tg][tabindex]{cursor:pointer}tr.hist td{background:#f7f8fa;padding:8px 10px}
.foot{color:#7a8494;font-size:.8em;margin:16px 0}
@media(max-width:640px){
  .sticky{padding:8px 10px}h1{font-size:1.1em}#hdrstats p{font-size:.82em}#livebtn{width:100%}
  #toolbar,#tabs{padding:8px 10px}main{padding:8px 10px 24px}.tab{padding:6px 11px}
  .crow{grid-template-columns:34px 1fr}.cmeta{grid-column:2;padding-top:0}.ctext{grid-column:2}
  table,thead,tbody,tr,td,th{display:block}thead{display:none}
  tr[data-tg]{border-bottom:1px solid #d9dde3;padding:6px 0}td{border:0;padding:2px 0}td.n{text-align:left}
  td.n:first-child:before{content:"Talkgroup ";color:#7a8494}td:nth-child(4):before{content:"Last heard: ";color:#7a8494}
  audio{width:100%}tr.hist td{padding:8px 0}
}
</style></head>
<body data-today="@TODAY@" data-minday="@MINDAY@">
<div class="sticky"><h1>Radio Lab \u2013 what we're listening to</h1>
<div id="hdrstats">@STATS@</div>
<div class="live"><button id="livebtn" type="button">\u25B6 Play Live</button><span id="livestat">Off</span>
<div id="np"></div><ol id="ql"></ol>
<details><summary>Play Live channel filter (all on by default)</summary><div id="flt"></div></details></div>

</div>
<p class="warn"><b>One-radio limit:</b> a single SDR may not cover every channel frequency of a trunked system at once, so some calls can be missed. "Not heard yet" can just mean a missed or quiet channel.</p>
<div id="toolbar">
<label id="qwrap">Search <input id="q" type="search" placeholder="Channel, talkgroup, or transcript (3 days)" autocomplete="off"></label>
<label><input id="hidefiller" type="checkbox" checked> Hide silent / filler calls</label>
<label class="allonly" hidden>Show <select id="heard"><option value="all">All channels</option><option value="heard">Heard</option><option value="not">Not heard yet</option></select></label>
<label class="allonly" hidden>Sort <select id="sort"><option value="recent">Most recent</option><option value="busy">Busiest today</option></select></label>
</div>
<div id="tabs" role="tablist" aria-label="Channel groups">
<button class="tab" role="tab" data-tab="fire" aria-selected="false">Fire/EMS <span class="n" id="n-fire"></span></button>
<button class="tab" role="tab" data-tab="police" aria-selected="false">Police <span class="n" id="n-police"></span></button>
<button class="tab" role="tab" data-tab="other" aria-selected="false">Other <span class="n" id="n-other"></span></button>
<button class="tab" role="tab" data-tab="notable" aria-selected="false">Notable <span class="n" id="n-notable"></span></button>
<button class="tab" role="tab" data-tab="all" aria-selected="false">All channels</button>
</div>
<main>
<section id="incview" aria-live="off">
<div class="note" id="inote">Loading\u2026</div>
<div id="ilist"></div>
</section>
<section id="follow" hidden>
<div id="followhead"><button class="btn" id="fback" type="button">\u2190 Back</button><h2 id="ftitle"></h2><span class="note" id="fnote"></span></div>
<div class="daybar"><button class="btn" id="fearlier" type="button" hidden>Load earlier calls</button></div>
<div id="flog"></div>
</section>
<div id="groups" hidden>@PARTS@</div>
<p class="foot">Page built @BUILT@. Channel names come from your talkgroups.csv. Listen only \u2014 this never transmits. All non-encrypted channels are transcribed; encrypted channels can't be heard, so they have no transcript. Transcripts are rough. Calls on the same channel less than about 4 minutes apart are grouped as one incident.</p>
</main><script>@SCRIPT@</script></body></html>"""
    page = page.replace("@TODAY@", today.isoformat()).replace("@MINDAY@", minday)
    page = page.replace("@STATS@", st["html"])
    page = page.replace("@PARTS@", "".join(parts)).replace("@BUILT@", now.strftime("%-I:%M:%S %p %Z"))
    return page.replace("@SCRIPT@", live_js())

class H(BaseHTTPRequestHandler):
    server_version = "radiolab"
    def log_message(self, *a): pass
    def _send(self, code, body, ctype, extra=None):
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)
    do_HEAD = lambda self: self.do_GET()
    def do_GET(self):
        p = self.path.split("?", 1)[0]
        qs = self.path.split("?", 1)[1] if "?" in self.path else ""
        if p in ("/", "/index.html"):
            try: return self._send(200, build_page().encode(), "text/html; charset=utf-8")
            except Exception as e: return self._send(500, ("error: %s" % e).encode(), "text/plain")
        if p == "/api/calls":
            m = re.search(r"(?:^|&)since=([0-9.]+)", qs)
            try: since = float(m.group(1)) if m else time.time() - 3.0
            except ValueError: since = time.time() - 3.0
            return self._send(200, json.dumps(api_calls(since)).encode(), "application/json")
        if p == "/api/channel_calls":
            mtg = re.search(r"(?:^|&)tg=(\d{1,8})(?:&|$)", qs)
            mday = re.search(r"(?:^|&)day=(\d{4}-\d{2}-\d{2})(?:&|$)", qs)
            if not mtg or not mday: return self._send(400, b"tg and day required", "text/plain")
            day = parse_day(mday.group(1))
            if not day: return self._send(400, b"invalid or out-of-range day", "text/plain")
            if bad_hide(qs): return self._send(400, b"invalid parameter: hide", "text/plain")
            hide = parse_hide(qs)
            return self._send(200, json.dumps(api_channel_calls(int(mtg.group(1)), day, hide), ensure_ascii=False).encode(), "application/json")
        if p == "/api/recent":
            mday = re.search(r"(?:^|&)day=(\d{4}-\d{2}-\d{2})(?:&|$)", qs)
            day = parse_day(mday.group(1)) if mday else datetime.now(LOCAL_TZ).date()
            if not day: return self._send(400, b"invalid or out-of-range day", "text/plain")
            mq = re.search(r"(?:^|&)q=([^&]*)", qs)
            mt = re.search(r"(?:^|&)tag=([A-Za-z]{0,16})(?:&|$)", qs)
            from urllib.parse import unquote_plus
            q = unquote_plus(mq.group(1))[:80] if mq else ""
            if any(c in q for c in "./\\"): q = re.sub(r"[./\\\\]", " ", q)
            tag = mt.group(1).lower() if mt else ""
            mdays = re.search(r"(?:^|&)days=(\d{1,2})(?:&|$)", qs)
            days = 1
            if mdays: days = max(1, min(KEEP_DAYS, int(mdays.group(1))))
            elif q: days = 3
            if bad_hide(qs): return self._send(400, b"invalid parameter: hide", "text/plain")
            hide = parse_hide(qs)
            return self._send(200, json.dumps(api_recent(day, q, tag, days, hide), ensure_ascii=False).encode(), "application/json")
        if p == "/api/incidents":
            from urllib.parse import parse_qs
            try: qd = parse_qs(qs, keep_blank_values=True, strict_parsing=bool(qs), max_num_fields=12)
            except ValueError: return self._send(400, b"bad query", "text/plain")
            bad = set(qd) - {"day", "days", "tab", "q", "hide"}
            if bad: return self._send(400, b"unknown parameter", "text/plain")
            def one(k, default=None):
                v = qd.get(k)
                if v is None: return default
                if len(v) != 1: raise ValueError(k)
                return v[0]
            try:
                dv = one("day"); day = parse_day(dv) if dv is not None else datetime.now(LOCAL_TZ).date()
                if not day: raise ValueError("day")
                tab = one("tab", "fire")
                if tab not in TABS: raise ValueError("tab")
                hv = one("hide", "1")
                if hv not in ("0", "1"): raise ValueError("hide")
                qv = one("q", "") or ""
                qv = "".join(ch for ch in qv if ch.isprintable())[:80]
                dsv = one("days")
                if dsv is None: days = 3 if qv.strip() else 1
                elif re.fullmatch(r"\d{1,2}", dsv) and 1 <= int(dsv) <= KEEP_DAYS: days = int(dsv)
                else: raise ValueError("days")
            except ValueError as e:
                return self._send(400, ("invalid parameter: %s" % e).encode(), "text/plain")
            return self._send(200, json.dumps(api_incidents(day, days, tab, qv, hv == "1"), ensure_ascii=False).encode(), "application/json")
        if p == "/api/status":
            return self._send(200, json.dumps(status_payload(), ensure_ascii=False).encode(), "application/json")
        if p.startswith("/rec/"):
            rel = p[5:]
            if not AUDIO_RE.match(rel): return self._send(404, b"not found", "text/plain")
            f = os.path.realpath(os.path.join(REC, rel))
            if not f.startswith(REC + os.sep) or not os.path.isfile(f): return self._send(404, b"not found", "text/plain")
            size = os.path.getsize(f); start, end, code = 0, size - 1, 200
            m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range", ""))
            if m and (m.group(1) or m.group(2)):
                if m.group(1): start = int(m.group(1)); end = int(m.group(2)) if m.group(2) else size - 1
                else: start = max(0, size - int(m.group(2)))
                end = min(end, size - 1); code = 206
                if start > end: return self._send(416, b"", "text/plain", {"Content-Range": "bytes */%d" % size})
            with open(f, "rb") as fh: fh.seek(start); data = fh.read(end - start + 1)
            ex = {"Accept-Ranges": "bytes"}
            if code == 206: ex["Content-Range"] = "bytes %d-%d/%d" % (start, end, size)
            return self._send(code, data, "audio/mp4", ex)
        return self._send(404, b"not found", "text/plain")
    def do_POST(self): self._send(405, b"read-only", "text/plain")
    do_PUT = do_DELETE = do_PATCH = do_POST

if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
