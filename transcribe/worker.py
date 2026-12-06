#!/usr/bin/env python3
"""Rough transcription for the Attic Radio Lab (runs next to the recorder).

Scans trunk-recorder recordings for new .m4a calls on allow-listed (non-encrypted) talkgroups, sends each one at a
time to the Wyoming Whisper service, and writes <call>.txt (text) and <call>.stt.json (details) beside the audio.
The .stt.json name is deliberate: <call>.json is trunk-recorder's own call metadata and must not be overwritten.

Priority: Fire/EMS dispatch (priority.txt) are processed first, oldest-first, so they never wait behind a police backlog.
Other talkgroups: last 24 hours only, newest-first (so the page fills with fresh text). If the pending queue exceeds
300, non-priority calls older than 30 minutes are skipped that scan. Encrypted calls (call json) are skipped.
Usage:  worker.py                      run forever (scan every ~60 s)
        worker.py --once --limit 10 --recent    test: newest 10 candidates, then exit
"""
import argparse, array, asyncio, fcntl, json, math, os, re, subprocess, sys, time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
SYSTEM = os.environ.get("RADIO_LAB_SYSTEM", "system1")
REC = os.path.realpath(os.path.join(os.path.dirname(HERE), "trunk-recorder", "recordings", SYSTEM))
ALLOW = os.path.join(HERE, "allowlist.txt")
PRIORITY = os.path.join(HERE, "priority.txt")
FAILS = os.path.join(HERE, "failures.json")
LOCK = os.path.join(HERE, "worker.lock")
WY_HOST, WY_PORT = os.environ.get("WYOMING_HOST", "127.0.0.1"), int(os.environ.get("WYOMING_PORT", "10300"))
MODEL = "large-v3-turbo (wyoming %s:%d)" % (WY_HOST, WY_PORT)
MIN_DUR, MIN_AGE, MAX_AGE_DAYS, MAX_FAILS, TIMEOUT = 1.5, 10.0, 14, 3, 30.0
SCAN_EVERY, CALL_GAP = 60.0, 0.2
BACKFILL_NEW_S, OVERFLOW_N, OVERFLOW_AGE = 24 * 3600, 300, 30 * 60
JUNK = {"oh", "you", "thank you", "thanks", "interesting", "bye"}   # typical Whisper fillers on noise/silence
NAME_RE = re.compile(r"^(\d+)-.*\.m4a$")

def log(msg): print("%s %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)

def load_ids(path):
    s = set()
    try:
        for line in open(path):
            line = line.split("#", 1)[0].strip()
            if line.isdigit(): s.add(int(line))
    except OSError:
        pass
    return s

def day_dirs():
    now = datetime.now(timezone.utc); loc = datetime.now().astimezone(); out = []
    for d in (now, now - timedelta(days=1), loc, loc - timedelta(days=1)):
        for dd in ("%d" % d.day, "%02d" % d.day):   # trunk-recorder writes unpadded day dirs; accept both
            p = os.path.join(REC, "%04d" % d.year, "%d" % d.month, dd)
            p2 = os.path.join(REC, "%04d" % d.year, "%02d" % d.month, dd)
            for q in (p, p2):
                if os.path.isdir(q) and q not in out: out.append(q)
    return out

def done(base):
    return os.path.exists(base + ".stt.json") or os.path.exists(base + ".txt")

def call_encrypted(base):
    """True if trunk-recorder marked this call encrypted. Missing json is not treated as encrypted."""
    try:
        d = json.load(open(base + ".json"))
    except Exception:
        return False
    try:
        if int(d.get("encrypted") or 0): return True
    except (TypeError, ValueError):
        if str(d.get("encrypted")).lower() in ("true", "yes"): return True
    # Some logs copy RadioReference mode (E / DE / TE) onto the call.
    mode = str(d.get("talkgroup_mode") or d.get("enc") or "").upper()
    if mode in ("E", "DE", "TE", "TE2"): return True
    return False

def write_atomic(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: f.write(text)
    os.replace(tmp, path)

def write_status(base, tg, status, text="", dur=0.0, elapsed=0.0, **extra):
    d = {"text": text, "duration_s": round(dur, 2), "talkgroup": tg, "model": MODEL, "elapsed_s": round(elapsed, 2),
         "status": status, "rough": True, "transcribed_at": int(time.time())}
    d.update(extra)
    write_atomic(base + ".stt.json", json.dumps(d, ensure_ascii=False) + "\n")

def candidates(allow, priority, fails):
    """Return paths to process this scan: fire/EMS first (oldest-first), then others (newest-first, last 24 h)."""
    pri, other = [], []; now = time.time()
    for folder in day_dirs():
        try: it = list(os.scandir(folder))
        except OSError: continue
        for e in it:
            m = NAME_RE.match(e.name)
            if not m: continue
            tg = int(m.group(1))
            if tg not in allow: continue
            base = e.path[:-4]
            if done(base) or fails.get(e.path, 0) > MAX_FAILS - 1: continue
            try: st = e.stat()
            except OSError: continue
            age = now - st.st_mtime
            if age < MIN_AGE or st.st_size < 500: continue   # no/tiny audio
            if call_encrypted(base):
                write_status(base, tg, "skipped_encrypted")
                continue
            is_pri = tg in priority
            if is_pri:
                if age > MAX_AGE_DAYS * 86400: continue
                pri.append((st.st_mtime, e.path))
            else:
                if age > BACKFILL_NEW_S: continue
                other.append((st.st_mtime, e.path))
    pri.sort()                 # oldest first so dispatch history does not stall
    other.sort(reverse=True)   # newest first so the page fills with fresh text
    pending = len(pri) + len(other)
    if pending > OVERFLOW_N:
        kept = [(t, p) for t, p in other if now - t <= OVERFLOW_AGE]
        log("safety valve: %d pending (>%d); keeping %d fire/EMS and %d non-priority <=30 min; skipping %d older non-priority"
            % (pending, OVERFLOW_N, len(pri), len(kept), len(other) - len(kept)))
        other = kept
    return [p for _, p in pri + other], pending

def decode(path):
    r = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", path, "-f", "s16le", "-ar", "16000", "-ac", "1", "-"],
                       capture_output=True, timeout=30)
    if r.returncode != 0 or not r.stdout: raise RuntimeError("ffmpeg failed: %s" % r.stderr.decode(errors="replace")[:200])
    return r.stdout

def trim_silence(pcm):
    """Simple energy filter: returns (trimmed_pcm, speech_seconds). Keeps 0.2 s padding around first/last speech frame."""
    a = array.array("h"); a.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big": a.byteswap()
    F = 320  # 20 ms
    rms = []
    for i in range(0, len(a) - F + 1, F):
        seg = a[i:i + F]; rms.append(math.sqrt(sum(x * x for x in seg) / F))
    if not rms: return b"", 0.0
    srt = sorted(rms); floor = srt[max(0, len(srt) // 10)]
    thr = max(200.0, min(floor * 3.0, srt[-1] * 0.35))   # cap by peak so steady loud audio is not mistaken for silence
    speech = [i for i, v in enumerate(rms) if v > thr]
    if not speech: return b"", 0.0
    pad = 10
    lo, hi = max(0, speech[0] - pad), min(len(rms), speech[-1] + 1 + pad)
    return a[lo * F: hi * F].tobytes() if sys.byteorder == "little" else pcm[lo * F * 2: hi * F * 2], len(speech) * 0.02

async def wyoming(pcm):
    from wyoming.client import AsyncTcpClient
    from wyoming.asr import Transcribe, Transcript
    from wyoming.audio import AudioStart, AudioChunk, AudioStop
    async def run():
        async with AsyncTcpClient(WY_HOST, WY_PORT) as c:
            await c.write_event(Transcribe(language="en").event())
            await c.write_event(AudioStart(rate=16000, width=2, channels=1).event())
            for i in range(0, len(pcm), 32000):
                await c.write_event(AudioChunk(rate=16000, width=2, channels=1, audio=pcm[i:i + 32000]).event())
            await c.write_event(AudioStop().event())
            while True:
                ev = await c.read_event()
                if ev is None: raise ConnectionError("connection closed before transcript")
                if Transcript.is_type(ev.type): return Transcript.from_event(ev).text
    return await asyncio.wait_for(run(), TIMEOUT)

def process(path):
    """Returns (status, elapsed). Raises ConnectionError/OSError on Wyoming connection problems."""
    base = path[:-4]; tg = int(NAME_RE.match(os.path.basename(path)).group(1))
    if call_encrypted(base):
        write_status(base, tg, "skipped_encrypted"); return "skipped_encrypted", 0.0
    pcm = decode(path); dur = len(pcm) / 32000.0
    if dur < MIN_DUR:
        write_status(base, tg, "skipped_short", dur=dur); return "skipped_short", 0.0
    trimmed, speech = trim_silence(pcm)
    if speech < 0.3:
        write_status(base, tg, "skipped_silence", dur=dur, speech_s=round(speech, 2)); return "skipped_silence", 0.0
    t1 = time.time(); text = asyncio.run(wyoming(trimmed)).strip(); el = time.time() - t1
    norm = re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()
    if not norm or norm in JUNK:
        write_status(base, tg, "skipped_filler", text=text, dur=dur, elapsed=el, speech_s=round(speech, 2)); return "skipped_filler", el
    write_atomic(base + ".txt", text + "\n")
    write_status(base, tg, "ok", text=text, dur=dur, elapsed=el, speech_s=round(speech, 2))
    return "ok", el

def cleanup_orphans():
    """Delete .txt/.stt.json older than 14 days whose .m4a is gone. Only inside the recordings dir."""
    n = 0; cutoff = time.time() - MAX_AGE_DAYS * 86400
    for root, _, files in os.walk(REC):
        if not os.path.realpath(root).startswith(REC): continue
        for f in files:
            if not (f.endswith(".txt") or f.endswith(".stt.json")): continue
            p = os.path.join(root, f)
            base = p[:-4] if f.endswith(".txt") else p[:-9]
            try:
                if os.path.getmtime(p) < cutoff and not os.path.exists(base + ".m4a"): os.remove(p); n += 1
            except OSError: pass
    if n: log("cleanup: removed %d orphan transcript files" % n)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true"); ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--recent", action="store_true", help="with --limit: take the first N candidates in priority order")
    args = ap.parse_args()
    try: os.nice(10)
    except OSError: pass
    lk = open(LOCK, "w")
    try: fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: log("another worker is running; exiting"); return 1
    try: fails = json.load(open(FAILS))
    except Exception: fails = {}
    backoff, last_clean, total = 0.0, 0.0, 0
    log("worker start: model=%s rec=%s" % (MODEL, REC))
    while True:
        allow, priority = load_ids(ALLOW), load_ids(PRIORITY)
        if not priority:  # fallback if priority.txt is missing: treat Fire/EMS tags via allow-list only
            log("warning: priority.txt empty or missing; all allow-listed calls share one queue")
        cands, pending = candidates(allow, priority, fails)
        log("queue: %d will process this scan, %d pending before safety valve" % (len(cands), pending))
        if args.limit and args.recent: cands = cands[:args.limit]
        elif args.limit: cands = cands[:args.limit]
        for path in cands:
            try:
                status, el = process(path)
                backoff = 0.0; total += 1
                log("%s %s %.2fs" % (status, os.path.basename(path), el))
            except (ConnectionError, OSError, asyncio.TimeoutError) as e:
                if isinstance(e, asyncio.TimeoutError) or isinstance(e, TimeoutError):
                    fails[path] = fails.get(path, 0) + 1
                    log("timeout on %s (fail %d/%d)" % (os.path.basename(path), fails[path], MAX_FAILS))
                    json.dump(fails, open(FAILS, "w"))
                backoff = min(300.0, backoff * 2 if backoff else 30.0)
                log("wyoming/connection problem (%s: %s); backing off %.0fs" % (type(e).__name__, e, backoff))
                if args.once: return 2
                time.sleep(backoff); break
            except Exception as e:
                fails[path] = fails.get(path, 0) + 1
                log("error on %s: %s (fail %d/%d)" % (os.path.basename(path), e, fails[path], MAX_FAILS))
                json.dump(fails, open(FAILS, "w"))
                if fails[path] >= MAX_FAILS: log("giving up on %s" % os.path.basename(path))
            time.sleep(CALL_GAP)
        if args.once: log("done: %d calls processed" % total); return 0
        if time.time() - last_clean > 3600: cleanup_orphans(); last_clean = time.time()
        time.sleep(SCAN_EVERY)

if __name__ == "__main__":
    sys.exit(main())
