# Attic Radio Lab

A small, **listen-only** software-defined-radio setup that records public-safety radio traffic on a trunked
(P25) system, turns each call into a rough text transcript with a networked speech-to-text service, and shows
everything on a simple read-only web page that groups calls into **incidents**.

It never transmits. It is meant for hobby and learning use; check the laws and rules that apply where you live
before you record or transcribe radio traffic, and do not publish call content.

## Hardware

- One **RTL-SDR** dongle (for example an RTL-SDR Blog V3) and a suitable antenna for your local trunked system's band.
- A small always-on Linux machine for the recorder, the transcription worker and the web page (a mini PC is plenty).
- A second machine with a GPU (or a fast CPU) running a Wyoming-protocol speech service such as
  [wyoming-faster-whisper](https://github.com/rhasspy/wyoming-faster-whisper). It can be the same machine; it does not have to be.
- Software: Docker, `ffmpeg`, Python 3.9+.

## How it works

```
RTL-SDR dongle
   |  USB
trunk-recorder (Docker, listen only)  --->  recordings/<system>/YYYY/M/D/<tg>-<time>.m4a + .json
                                                   |
        transcribe/worker.py  --- Wyoming (TCP) --->  speech service (faster-whisper)
                                                   |   writes <call>.txt and <call>.stt.json
                                                   v
                       web/app.py (read-only page + JSON APIs, groups calls into incidents)
```

1. **Recorder** (`trunk-recorder/`): [trunk-recorder](https://github.com/TrunkRecorder/trunk-recorder) follows the
   system's control channel with the dongle and saves each call as audio plus a JSON file. It runs in a container with
   no network access. `retention.sh` deletes old audio (14 days) and logs (30 days).
2. **Networked speech service + worker** (`transcribe/worker.py`): every minute the worker looks for new calls on
   allow-listed, non-encrypted talkgroups, decodes them with `ffmpeg`, trims silence with a simple energy filter,
   and sends the audio over the Wyoming protocol to a speech service on your network. It writes `<call>.txt`
   (text) and `<call>.stt.json` (status and details) next to the audio. Fire/EMS dispatch talkgroups listed in
   `priority.txt` are processed first, oldest first; other talkgroups only for the last 24 hours, newest first. If
   more than 300 calls are pending, only recent non-priority calls are taken. Calls that are too short, silent,
   Whisper filler ("thank you", "oh"), or encrypted are skipped and marked as such. It backs off when the speech
   service is unreachable.
3. **Incident grouping** (`web/app.py`, `web/page.js`): calls on the same talkgroup are folded into one incident until
   there is a gap of more than 4 minutes. Each incident shows a text summary, picks out street addresses and
   keywords (for example "structure fire"), and flags notable incidents. The page has tabs (Fire/EMS, Police,
   Other, Notable, All channels), a day picker, search, a "follow one channel" view with per-day history, a
   "Play Live" player that plays new calls as they arrive, and a plain per-channel table grouped by agency.
4. **Filtering**: a "hide silent / filler" filter is on by default. It hides calls the worker marked silent, short,
   filler or encrypted, and calls whose transcript is only a sound caption (beeps, tones, music, "[BLANK_AUDIO]").
   Hiding happens before incidents are built, so hidden calls do not form incidents or bridge two spoken calls.

The page is read-only: it serves the page, audio files and JSON, and never writes or controls the recorder.

## Setup

All values below are placeholders. Use your own system's details and keep your real files out of git (the
`.gitignore` already excludes them).

```bash
# 1. Recorder config
cp trunk-recorder/config.example.json   trunk-recorder/config.json
cp trunk-recorder/talkgroups.example.csv trunk-recorder/talkgroups.csv
#    Edit config.json: your system's control-channel frequencies, the SDR center frequency, "shortName".
#    Edit talkgroups.csv: your system's talkgroup list (columns: Decimal,Mode,Alpha Tag,Description,Tag,Category).
#    Mode D/A/T are clear; anything containing E is encrypted. Tag "Fire Dispatch"/"EMS Dispatch" marks priority.

# 2. Environment (speech service address, time zone, system name)
cp config/radio-lab.env.example config/radio-lab.env     # then edit it
set -a; . config/radio-lab.env; set +a

# 3. Start the recorder
./trunk-recorder/run-recorder.sh

# 4. Transcription worker
python3 -m venv transcribe/venv && transcribe/venv/bin/pip install -r transcribe/requirements.txt
python3 transcribe/make_allowlist.py          # writes transcribe/allowlist.txt and priority.txt from talkgroups.csv
transcribe/venv/bin/python transcribe/worker.py                       # runs forever
transcribe/venv/bin/python transcribe/worker.py --once --limit 10 --recent   # quick test

# 5. Web page (http://127.0.0.1:8088/ by default)
cp web/groups.example.json web/groups.json    # optional: how channels are grouped on the page
cp web/encrypted_tgs.example.txt web/encrypted_tgs.txt   # optional extra encrypted ids
python3 web/app.py
```

For always-on use, copy the files in `systemd/` to `~/.config/systemd/user/`, replace `INSTALL_DIR` with this
checkout's absolute path, and enable them with `systemctl --user enable --now ...`. Run `trunk-recorder/retention.sh`
daily (cron or a timer).

### Configuration reference

| Variable | Used by | Default | Meaning |
|---|---|---|---|
| `WYOMING_HOST`, `WYOMING_PORT` | worker | `127.0.0.1`, `10300` | Address of the Wyoming speech service |
| `HOST`, `PORT` | web | `127.0.0.1`, `8088` | Bind address and port (set `HOST=0.0.0.0` only on a trusted network; the page has no login) |
| `RADIO_LAB_TZ` | web | `UTC` | IANA time zone for "today" and displayed times |
| `RADIO_LAB_SYSTEM` | web, worker | `system1` | trunk-recorder `shortName`; recordings are read from `recordings/<system>/` |
| `RADIO_LAB_CONTAINER` | web, run script | `tr-recorder` | Container name for the recorder UP/DOWN indicator |
| `RADIO_LAB_GROUPS` | web | `web/groups.json` | Groups file (see `web/groups.example.json`); without it every talkgroup `Category` becomes its own group |
| `RADIO_LAB_RECORDER_DIR` | `retention.sh` | script directory | Folder that holds `recordings/` and `logs/` |

## Privacy

Recordings and transcripts contain real people's emergency calls. Nothing in this repository includes any, and the
`.gitignore` keeps recordings, transcripts, logs and databases out. Keep it that way, and keep the web page on a
private network.

## License

MIT. See `LICENSE`.
