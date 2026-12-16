#!/usr/bin/env python3
"""Classroom Lights - simple control for 6 Blizzard LB-Par Quad RGBW fixtures
through an ENTTEC DMX USB Pro. Python 3 standard library only.

Run:  python3 lights.py            (auto-detects /dev/cu.usbserial-*)
      python3 lights.py --dry-run  (no hardware, UI still works)
Then open http://localhost:8765
"""
import argparse
import glob
import json
import os
import select
import signal
import socket
import sys
import threading
import re
import shutil
import time
import unicodedata
import urllib.parse
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import termios
    import fcntl
except ImportError:  # Windows - dry run only
    termios = None
    fcntl = None

HERE = os.path.dirname(os.path.abspath(__file__))
LOOKS_FILE = os.path.join(HERE, "looks.json")
SHOWS_DIR = os.path.join(HERE, "shows")          # one folder per show
ARCHIVE_NAME = "Archive"                         # shows/Archive = deleted shows
SHOW_FILE = "show.json"                          # the cue list inside a show folder
UPLOAD_SUBDIR = "sound"                          # "Add a sound file..." saves here
SETTINGS_FILE = os.path.join(HERE, "settings.json")   # remembers the last show
PORT = 8765

# Sound files the browser can play (mp3 / m4a / wav work everywhere).
SOUND_TYPES = {".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
               ".wav": "audio/wav", ".aif": "audio/aiff", ".aiff": "audio/aiff",
               ".ogg": "audio/ogg"}
MAX_UPLOAD = 500 * 1024 * 1024
DEFAULT_CUE_FADE = 3.0   # seconds, for new cues
BACK_FADE = 1.0          # seconds, for the Back button

# ---- Fixture setup -------------------------------------------------------
ADDRESSES = [10, 20, 30, 40, 50, 60]   # DMX start address of Light 1..6
KEYS = ["dim", "r", "g", "b", "w"]      # offsets +0..+4 (9-channel mode CH-2)
# +5 strobe, +6 programs, +7 speed, +8 dimming curve -> always 0
FPS_INTERVAL = 0.03                     # resend every 30 ms
# All front lights. (hanging position, where it points)
FIXTURES = [
    ("House R", "Stage Right"),   # Light 1 - crosses over
    ("House R", "Center"),        # Light 2
    ("House R", "Stage Left"),    # Light 3 - own side
    ("House L", "Stage Right"),   # Light 4 - own side
    ("House L", "Center"),        # Light 5
    ("House L", "Stage Left"),    # Light 6 - crosses over
]
AREAS = ["Stage Right", "Center", "Stage Left"]
AREA_OF = [target for _, target in FIXTURES]   # light index -> area name

# Complementary pair: each channel adds up to 255, so overlapping = white.
WARM = {"r": 255, "g": 140, "b": 30, "w": 0}
COOL = {"r": 0, "g": 115, "b": 225, "w": 0}

def _all(color, dim=255):
    c = dict(color); c["dim"] = dim
    return [dict(c) for _ in ADDRESSES]

BUILTIN_LOOKS = {
    "Warm Wash": _all({"r": 255, "g": 140, "b": 30, "w": 60}),
    "Cool Wash": _all({"r": 40, "g": 115, "b": 255, "w": 60}),
    # House Right side (1-3) warm, House Left side (4-6) cool
    "Complementary Cross": [dict(WARM if i < 3 else COOL, dim=255)
                            for i in range(len(ADDRESSES))],
    "Complementary Cross (flipped)": [dict(COOL if i < 3 else WARM, dim=255)
                                      for i in range(len(ADDRESSES))],
    "Full White": _all({"r": 255, "g": 255, "b": 255, "w": 255}),
    "Blackout": _all({"r": 0, "g": 0, "b": 0, "w": 0}, dim=0),
}


def clamp(v):
    try:
        v = int(round(float(v)))
    except (TypeError, ValueError):
        return 0
    return max(0, min(255, v))


# ---- ENTTEC DMX USB Pro framing -----------------------------------------
def build_frame(channels):
    """channels: bytes/bytearray of 512 DMX values (index 0 = DMX channel 1).
    Returns an ENTTEC 'Output Only Send DMX Packet' (label 6) message."""
    if len(channels) != 512:
        raise ValueError("need 512 channels")
    data = bytes([0x00]) + bytes(channels)          # start code + 512
    n = len(data)                                   # 513
    return bytes([0x7E, 6, n & 0xFF, (n >> 8) & 0xFF]) + data + bytes([0xE7])


class DmxPort:
    def __init__(self, device=None, dry_run=False):
        self.wanted = device
        self.dry_run = dry_run
        self.fd = None
        self.path = None
        self.last_try = 0
        self.error = ""

    def find(self):
        if self.wanted:
            return self.wanted if os.path.exists(self.wanted) else None
        found = sorted(glob.glob("/dev/cu.usbserial-*")) or \
            sorted(glob.glob("/dev/ttyUSB*"))
        return found[0] if found else None

    def try_open(self):
        if self.dry_run or termios is None:
            return
        now = time.time()
        if now - self.last_try < 2:
            return
        self.last_try = now
        path = self.find()
        if not path:
            self.error = "ENTTEC not found (no /dev/cu.usbserial-*)"
            return
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            attrs = termios.tcgetattr(fd)
            # raw mode: iflag, oflag, cflag, lflag, ispeed, ospeed, cc
            attrs[0] = 0
            attrs[1] = 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0
            baud = getattr(termios, "B115200", termios.B57600)
            attrs[4] = baud
            attrs[5] = baud
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            # stay non-blocking: a stalled USB device must never freeze the app
            self.fd, self.path, self.error = fd, path, ""
            print("Connected to ENTTEC at", path)
        except OSError as e:
            self.error = "Could not open %s: %s" % (path, e)
            print(self.error)

    def send(self, frame):
        if self.fd is None:
            self.try_open()
            if self.fd is None:
                return False
        try:
            view = memoryview(frame)
            deadline = time.time() + 1.0
            while view:
                try:
                    n = os.write(self.fd, view)
                    view = view[n:]
                except BlockingIOError:
                    n = 0
                if view:
                    left = deadline - time.time()
                    if left <= 0:
                        raise OSError("ENTTEC stopped accepting data")
                    select.select([], [self.fd], [], min(left, 0.1))
            return True
        except OSError as e:
            print("Lost connection to ENTTEC:", e)
            self.error = "Lost connection: %s" % e
            self.close()
            return False

    def close(self):
        """Throw away anything unsent, then close, so closing never hangs
        waiting on a stuck USB device."""
        if self.fd is None:
            return
        fd, self.fd, self.path = self.fd, None, None
        try:
            if termios is not None:
                termios.tcflush(fd, termios.TCOFLUSH)
        except (OSError, termios.error):
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    @property
    def connected(self):
        return self.fd is not None


# ---- Light state with fades ---------------------------------------------
class Rig:
    def __init__(self):
        self.lock = threading.Lock()
        self.cur = [{k: 0.0 for k in KEYS} for _ in ADDRESSES]
        self.fade = None   # (start_state, target_state, t0, duration)
        self.master = 255
        self.blackout = False
        self.areas = {a: 255.0 for a in AREAS}   # area intensity (scales dimmer)
        self.area_fade = None   # only cues fade the areas; looks leave them alone

    def snapshot(self):
        with self.lock:
            self._step()
            return [{k: clamp(v) for k, v in L.items()} for L in self.cur]

    def area_levels(self):
        with self.lock:
            self._step()
            return {a: clamp(v) for a, v in self.areas.items()}

    @property
    def fading(self):
        return self.fade is not None or self.area_fade is not None

    def fade_status(self):
        with self.lock:
            self._step()
            active = self.fade or self.area_fade
            if not active:
                return {"progress": 1, "remaining": 0}
            _, _, start, duration = active
            remaining = max(0, start + duration - time.time())
            return {"progress": 1 - remaining / duration, "remaining": remaining}

    def _step(self):
        now = time.time()
        if self.fade:
            start, target, t0, dur = self.fade
            p = 1.0 if dur <= 0 else min(1.0, (now - t0) / dur)
            for i in range(len(self.cur)):
                for k in KEYS:
                    self.cur[i][k] = start[i][k] + (target[i][k] - start[i][k]) * p
            if p >= 1.0:
                self.fade = None
        if self.area_fade:
            start, target, t0, dur = self.area_fade
            p = 1.0 if dur <= 0 else min(1.0, (now - t0) / dur)
            for a in AREAS:
                self.areas[a] = start[a] + (target[a] - start[a]) * p
            if p >= 1.0:
                self.area_fade = None

    def set_area(self, name, value):
        with self.lock:
            self._step(); self.area_fade = None
            self.areas[name] = float(clamp(value))

    def set_light(self, i, key, value):
        with self.lock:
            self._step(); self.fade = None
            self.cur[i][key] = float(clamp(value))

    def set_all(self, key, value):
        with self.lock:
            self._step(); self.fade = None
            for L in self.cur:
                L[key] = float(clamp(value))

    def recall(self, look, fade_s=1.5, areas=None):
        """Fade to a look. If `areas` is given (cues do this), the Stage area
        levels fade to those values too; otherwise they're left alone."""
        target = []
        for i in range(len(ADDRESSES)):
            src = look[i] if i < len(look) else {}
            target.append({k: float(clamp(src.get(k, 0))) for k in KEYS})
        area_target = None
        if areas is not None:
            area_target = {a: float(clamp(areas.get(a, 255))) for a in AREAS}
        with self.lock:
            self._step()
            now = time.time()
            start = [dict(L) for L in self.cur]
            if fade_s and fade_s > 0:
                self.fade = (start, target, now, float(fade_s))
                if area_target is not None:
                    self.area_fade = (dict(self.areas), area_target, now, float(fade_s))
            else:
                self.fade = None
                self.cur = target
                if area_target is not None:
                    self.area_fade = None
                    self.areas = area_target

    def channels(self):
        """Return 512 DMX values for the current state."""
        with self.lock:
            self._step()
            out = bytearray(512)
            gm = 0 if self.blackout else self.master
            for i, (addr, L) in enumerate(zip(ADDRESSES, self.cur)):
                base = addr - 1                     # DMX ch 1 -> index 0
                area = self.areas.get(AREA_OF[i], 255)
                out[base + 0] = clamp(L["dim"] * gm / 255.0 * area / 255.0)
                out[base + 1] = clamp(L["r"])
                out[base + 2] = clamp(L["g"])
                out[base + 3] = clamp(L["b"])
                out[base + 4] = clamp(L["w"])
                for off in (5, 6, 7, 8):            # strobe/program/speed/curve
                    out[base + off] = 0
            return bytes(out)


# ---- Saved looks ---------------------------------------------------------
def load_custom():
    try:
        with open(LOOKS_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_custom(d):
    tmp = LOOKS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, LOOKS_FILE)


def clean_levels(look):
    """Any look/snapshot -> a fresh list of 6 {dim,r,g,b,w} dicts of ints."""
    look = look if isinstance(look, list) else []
    out = []
    for i in range(len(ADDRESSES)):
        L = look[i] if i < len(look) and isinstance(look[i], dict) else {}
        out.append({k: clamp(L.get(k, 0)) for k in KEYS})
    return out


# ---- Shows (cue lists) ---------------------------------------------------
# Each show is a folder in shows/, with its cue list in show.json:
#   {"format": 1, "name": "My Show", "saved": "...", "rig": {...},
#    "cues": [ {cue}, {cue}, ... ]}
# A cue:
#   {"id", "label", "notes", "fade" (seconds),
#    "lights": [6 x {dim,r,g,b,w}] or null (= don't change the lights),
#    "areas": {"Stage Right": 0-255, ...} or null, "source": where lights came from,
#    "sound": path inside the show folder (e.g. "sfx/thunder.mp3") or "",
#    "volume": 0-100, "loop": bool,
#    "stop_others": bool (fade out sounds already playing)}
def new_id():
    return uuid.uuid4().hex[:10]


def fade_value(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return DEFAULT_CUE_FADE
    if v != v:   # NaN
        return DEFAULT_CUE_FADE
    return round(max(0.0, min(600.0, v)), 2)


def clean_cue(c):
    """Fill in defaults so older or hand-edited files still load."""
    if not isinstance(c, dict):
        return None
    try:
        vol = int(round(float(c.get("volume", 100))))
    except (TypeError, ValueError):
        vol = 100
    out = {
        "id": str(c.get("id") or new_id())[:20],
        "label": str(c.get("label") or "")[:60],
        "notes": str(c.get("notes") or "")[:200],
        "fade": fade_value(c.get("fade", DEFAULT_CUE_FADE)),
        "lights": None,
        "areas": None,
        "source": str(c.get("source") or "")[:60],
        "sound": str(c.get("sound") or "")[:240],
        "volume": max(0, min(100, vol)),
        "loop": bool(c.get("loop", False)),
        "stop_others": bool(c.get("stop_others", False)),
    }
    if isinstance(c.get("lights"), list):
        out["lights"] = clean_levels(c["lights"])
        areas = c.get("areas") if isinstance(c.get("areas"), dict) else {}
        out["areas"] = {a: clamp(areas.get(a, 255)) for a in AREAS}
    return out


# The rig every show is built for. Saved into each show.json so a show
# opened months later can warn you if the lights have changed.
CURRENT_RIG = {
    "fixtures": "6 x Blizzard LB-Par Quad RGBW, 9-channel mode (CH-2)",
    "addresses": ADDRESSES,
    "channels": KEYS + ["strobe", "programs", "speed", "curve"],
    "layout": ["Light %d (addr %d): %s -> %s" % (i + 1, a, pos, tgt)
               for i, (a, (pos, tgt)) in enumerate(zip(ADDRESSES, FIXTURES))],
}


def folder_title(folder):
    """'my-school-show' -> 'My School Show'"""
    words = re.split(r"[-_\s]+", folder)
    return " ".join(w[:1].upper() + w[1:] for w in words if w)[:40] or folder[:40]


def slugify(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:50].strip("-") or "show"


def safe_file_name(raw):
    """A plain file name (no folders) that's an allowed sound type."""
    name = os.path.basename(str(raw).replace("\\", "/")).strip()
    name = "".join(ch for ch in name if ch >= " " and ch not in ':*?"<>|')
    if not name or name.startswith("."):
        raise ValueError("That sound file name won't work - try renaming it")
    if os.path.splitext(name)[1].lower() not in SOUND_TYPES:
        raise ValueError("Sound files need to be mp3, m4a, wav, aiff, aac or ogg")
    return name[-120:]


def safe_rel_path(raw):
    """A sound path inside a show folder, like 'sfx/thunder.mp3'.
    No '..', no hidden files, no absolute paths."""
    parts = [p for p in str(raw).replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." or p.startswith(".") or any(ch < " " for ch in p)
                        for p in parts):
        raise ValueError("That sound file path won't work")
    if os.path.splitext(parts[-1])[1].lower() not in SOUND_TYPES:
        raise ValueError("Sound files need to be mp3, m4a, wav, aiff, aac or ogg")
    return "/".join(parts)


def load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(d):
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f, indent=2)
    os.replace(tmp, SETTINGS_FILE)


class ShowLibrary:
    """Every folder in shows/ is a show:
        shows/<folder>/show.json   name + cue list (the app writes this;
                                   the previous version is kept as show.json.bak)
        shows/<folder>/...         sound files in any subfolder, scripts, notes
    A folder without show.json shows up as an empty show. shows/Archive holds
    deleted shows and is ignored. Folders are re-checked every few seconds,
    so you can drop a show folder in (or take one out) while the app runs."""
    RESCAN = 3.0

    def __init__(self, root=SHOWS_DIR):
        self.root = root
        self.shows = {}       # folder -> {"name", "cues", "rig", "mtime"}
        self.problems = {}    # folder -> (mtime, message) for unreadable show.json
        self._sounds = {}     # folder -> (time, [relative paths])
        self.last_scan = 0.0
        os.makedirs(root, exist_ok=True)
        self.scan(force=True)

    def path(self, folder, *more):
        return os.path.join(self.root, folder, *more)

    # ---- reading ----
    def scan(self, force=False):
        now = time.time()
        if not force and now - self.last_scan < self.RESCAN:
            return
        self.last_scan = now
        try:
            names = os.listdir(self.root)
        except OSError:
            names = []
        found = set()
        for n in names:
            if n.startswith(".") or n.lower() == ARCHIVE_NAME.lower() \
                    or not os.path.isdir(self.path(n)):
                continue
            found.add(n)
            f = self.path(n, SHOW_FILE)
            mtime = os.path.getmtime(f) if os.path.isfile(f) else None
            if n in self.shows and self.shows[n]["mtime"] == mtime:
                continue                     # unchanged
            if n in self.problems and self.problems[n][0] == mtime:
                continue                     # still unreadable, already reported
            self._load(n, mtime)
        for d in (self.shows, self.problems, self._sounds):
            for n in list(d):
                if n not in found:
                    del d[n]

    def _load(self, n, mtime):
        if mtime is None:          # no show.json yet: an empty show
            self.shows[n] = {"name": folder_title(n), "cues": [], "rig": None,
                             "mtime": None}
            self.problems.pop(n, None)
            return
        try:
            with open(self.path(n, SHOW_FILE)) as fh:
                data = json.load(fh)
            if not isinstance(data, dict):
                raise ValueError("not a show file")
        except (OSError, ValueError) as e:
            # Never list (and so never overwrite) a show we couldn't read.
            msg = ("shows/%s/%s couldn't be read (%s). Fix it, or replace it "
                   "with %s.bak." % (n, SHOW_FILE, e, SHOW_FILE))
            print("WARNING:", msg)
            self.problems[n] = (mtime, msg)
            self.shows.pop(n, None)
            return
        cues, seen = [], set()
        for c in data.get("cues") or []:
            c = clean_cue(c)
            if c is None:
                continue
            if c["id"] in seen:
                c["id"] = new_id()
            seen.add(c["id"])
            cues.append(c)
        name = " ".join(str(data.get("name") or "").split())[:40] or folder_title(n)
        self.shows[n] = {"name": name, "cues": cues, "mtime": mtime,
                         "rig": data.get("rig") if isinstance(data.get("rig"), dict) else None}
        self.problems.pop(n, None)
        print("Loaded show: %s (%d cues)" % (name, len(cues)))

    def sorted_ids(self):
        return sorted(self.shows, key=lambda n: (self.shows[n]["name"].lower(), n))

    def rig_warning(self, n):
        rig = self.shows[n].get("rig")
        if isinstance(rig, dict) and rig.get("addresses") not in (None, ADDRESSES):
            return ("This show was built for lights at DMX addresses %s, but your "
                    "lights are set up at %s. Check the cues before using it."
                    % (rig.get("addresses"), ADDRESSES))
        return ""

    def sounds(self, n):
        """Sound files anywhere in the show folder (up to 3 folders deep)."""
        hit = self._sounds.get(n)
        if hit and time.time() - hit[0] < self.RESCAN:
            return hit[1]
        top = self.path(n)
        out = []
        for dirpath, dirs, files in os.walk(top):
            rel = os.path.relpath(dirpath, top)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if depth < 3 else []
            for f in files:
                if not f.startswith(".") and os.path.splitext(f)[1].lower() in SOUND_TYPES:
                    out.append(f if rel == "." else rel.replace(os.sep, "/") + "/" + f)
            if len(out) > 1000:
                break
        out.sort(key=str.lower)
        self._sounds[n] = (time.time(), out)
        return out

    def sound_file(self, n, rel):
        """Full path of a sound inside show n, or None if it isn't there."""
        if n not in self.shows:
            return None
        try:
            parts = safe_rel_path(rel).split("/")
        except ValueError:
            return None
        top = os.path.realpath(self.path(n))
        full = os.path.realpath(os.path.join(top, *parts))
        if not full.startswith(top + os.sep) or not os.path.isfile(full):
            return None
        return full

    # ---- writing ----
    def save(self, n):
        s = self.shows[n]
        if s.get("rig") is None:
            s["rig"] = CURRENT_RIG
        os.makedirs(self.path(n), exist_ok=True)
        f = self.path(n, SHOW_FILE)
        if os.path.isfile(f):
            try:
                shutil.copy2(f, f + ".bak")      # one step back, just in case
            except OSError:
                pass
        data = {"format": 1, "name": s["name"],
                "saved": time.strftime("%Y-%m-%d %H:%M"),
                "rig": s["rig"], "cues": s["cues"]}
        tmp = f + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, f)
        s["mtime"] = os.path.getmtime(f)

    def name_taken(self, name, except_id=None):
        return any(s["name"].lower() == name.lower()
                   for n, s in self.shows.items() if n != except_id)

    def create(self, name):
        base = slugify(name)
        n, i = base, 2
        while os.path.exists(self.path(n)) or n.lower() == ARCHIVE_NAME.lower():
            n, i = "%s-%d" % (base, i), i + 1
        os.makedirs(self.path(n, UPLOAD_SUBDIR))
        self.shows[n] = {"name": name, "cues": [], "rig": None, "mtime": None}
        self.save(n)
        return n

    def archive(self, n):
        """'Delete' = move the folder to shows/Archive (nothing is erased)."""
        arch = os.path.join(self.root, ARCHIVE_NAME)
        os.makedirs(arch, exist_ok=True)
        dest, i = os.path.join(arch, n), 2
        while os.path.exists(dest):
            dest, i = os.path.join(arch, "%s (%d)" % (n, i)), i + 1
        shutil.move(self.path(n), dest)
        for d in (self.shows, self.problems, self._sounds):
            d.pop(n, None)
        return os.path.relpath(dest, HERE)

    def upload(self, n, raw_name, rfile, length):
        """Save an uploaded sound into shows/<n>/sound/ (streamed to disk)."""
        name = safe_file_name(raw_name)
        if length <= 0:
            raise ValueError("That file is empty")
        if length > MAX_UPLOAD:
            raise ValueError("That file is too big (limit 500 MB)")
        folder = self.path(n, UPLOAD_SUBDIR)
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, name)
        tmp = dest + ".part"
        left = length
        try:
            with open(tmp, "wb") as f:
                while left > 0:
                    chunk = rfile.read(min(65536, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            if left > 0:
                raise ValueError("The upload was cut off - please try again")
            os.replace(tmp, dest)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        self._sounds.pop(n, None)
        print("Added sound: shows/%s/%s/%s" % (n, UPLOAD_SUBDIR, name))
        return UPLOAD_SUBDIR + "/" + name


# ---- App -----------------------------------------------------------------
class App:
    def __init__(self, port):
        self.rig = Rig()
        self.port = port
        self.custom = load_custom()
        # Keep previously saved looks with the same names authoritative.
        self.builtin = dict(BUILTIN_LOOKS)
        for name, right, left in (("Moonlight", (66, 48, 204), (23, 150, 255)),
                                  ("Sunset", (255, 87, 20), (227, 36, 125))):
            if name not in self.custom:
                self.builtin[name] = [dict(dim=255, r=r, g=g, b=b, w=0)
                                      for r, g, b in [right] * 3 + [left] * 3]
        self.running = True
        self.undo_stack = []
        self.manual = False
        self.frames = 0
        self.lock = threading.RLock()   # one change at a time
        self.library = ShowLibrary()
        self.settings = load_settings()
        self.current = None  # folder name of the show in use
        self.live = None     # id of the cue that's on stage now
        self.next = None     # id of the cue GO will run
        self._ensure_current(self.settings.get("current_show"))

    # ---- which show ----
    def _ensure_current(self, wanted=None):
        """Use `wanted` (or keep the current show) if it still exists;
        otherwise the first show; if there are none, make one."""
        shows = self.library.shows
        pick = wanted if wanted in shows else self.current if self.current in shows else None
        if pick is None:
            ids = self.library.sorted_ids()
            pick = ids[0] if ids else self.library.create("My Show")
        if pick != self.current:
            self.current, self.live, self.next = pick, None, None
            if self.settings.get("current_show") != pick:
                self.settings["current_show"] = pick
                try:
                    save_settings(self.settings)
                except OSError:
                    pass
        self._normalize()

    # ---- cue list helpers ----
    @property
    def cues(self):
        return self.library.shows[self.current]["cues"]

    def _index(self, cue_id):
        for i, c in enumerate(self.cues):
            if c["id"] == cue_id:
                return i
        return None

    def _cue(self, cue_id):
        i = self._index(cue_id)
        if i is None:
            raise KeyError("That cue isn't in this show any more")
        return i, self.cues[i]

    def _normalize(self):
        """Keep live/next pointing at real cues; if nothing is standing by,
        stand by the cue after the live one (or the first cue)."""
        if self._index(self.live) is None:
            self.live = None
        if self._index(self.next) is None:
            self.next = None
        if self.next is None and self.cues:
            if self.live is None:
                self.next = self.cues[0]["id"]
            else:
                i = self._index(self.live)
                if i + 1 < len(self.cues):
                    self.next = self.cues[i + 1]["id"]

    def _save_shows(self):
        self._normalize()
        self.library.save(self.current)

    def _lights_from(self, source):
        """-> (lights, areas, description) for a cue."""
        source = str(source or "stage")
        if source == "stage":
            return (self.rig.snapshot(), self.rig.area_levels(),
                    "Recorded from stage")
        if source == "none":
            return None, None, ""
        look = self.builtin.get(source) or self.custom.get(source)
        if look is None:
            raise KeyError("no look named %r" % source)
        return clean_levels(look), {a: 255 for a in AREAS}, "Look: " + source

    def _fire_lights(self, cue, fade_s):
        if cue["lights"] is None:
            return
        self.manual = False
        self.rig.blackout = False
        self.rig.recall(cue["lights"], fade_s, cue["areas"])

    def _show_name(self, body, key="name"):
        name = " ".join(str(body.get(key, "")).split())[:40]
        if not name:
            raise ValueError("Type a name first")
        return name

    def output_loop(self):
        while self.running:
            t = time.time()
            if self.port.send(build_frame(self.rig.channels())):
                self.frames += 1
            time.sleep(max(0.0, FPS_INTERVAL - (time.time() - t)))
        # leave lights dark on exit
        if self.port.send(build_frame(bytes(512))):
            time.sleep(0.1)   # let the blackout frame go out
        self.port.close()

    def state(self):
        with self.lock:
            return self._state()

    def _state(self):
        self.library.scan()          # notices added/removed show folders
        self._ensure_current()
        lib, cur = self.library, self.current
        return {
            "lights": self.rig.snapshot(),
            "addresses": ADDRESSES,
            "fixtures": [{"light": i + 1, "addr": a, "position": pos,
                          "target": tgt,
                          "label": "Light %d - addr %d - %s -> %s"
                                   % (i + 1, a, pos, tgt)}
                         for i, (a, (pos, tgt)) in enumerate(zip(ADDRESSES, FIXTURES))],
            "areas": self.rig.area_levels(),
            "area_names": AREAS,
            "master": self.rig.master,
            "blackout": self.rig.blackout,
            "fade_status": self.rig.fade_status(),
            "fading": self.rig.fading,
            "can_undo": bool(self.undo_stack and self.undo_stack[-1][0] == cur
                             and self.undo_stack[-1][2] == self.cues),
            "manual": self.manual,
            "swatches": {n: [look[0], look[3]] for n, look in
                         {**self.builtin, **self.custom}.items() if len(look) >= 4},
            "builtin": list(self.builtin.keys()),
            "custom": sorted(self.custom.keys()),
            "connected": self.port.connected,
            "device": self.port.path,
            "dry_run": self.port.dry_run,
            "error": self.port.error,
            "show": {"id": cur,
                     "name": lib.shows[cur]["name"],
                     "folder": "shows/" + cur,
                     "list": [{"id": n, "name": lib.shows[n]["name"]}
                              for n in lib.sorted_ids()],
                     "cues": self.cues,
                     "live": self.live,
                     "next": self.next,
                     "rig_warning": lib.rig_warning(cur),
                     "problems": [m for _, m in lib.problems.values()]},
            "sounds": lib.sounds(cur),
        }

    def handle(self, path, body):
        with self.lock:
            if body.get("show_id", self.current) != self.current:
                raise ValueError("Show changed. Check the current show and try again.")
            editing = path in ("/api/cue/add", "/api/cue/update", "/api/cue/move", "/api/cue/delete")
            if editing:
                # Cue edits replace records, never mutate a record in place.
                before = self.cues[:]
                position = (self.live, self.next)
            extra = self._handle(path, body) or {}
            if editing and self.cues != before:
                self.undo_stack.append((self.current, before, self.cues[:], position,
                                        (self.live, self.next)))
                del self.undo_stack[:-40]
            if path.startswith("/api/show/"):
                self.undo_stack.clear()
            if path in ("/api/light", "/api/all", "/api/color", "/api/area", "/api/look", "/api/cue/preview"):
                self.manual = True
            out = self._state()
            out.update(extra)
            return out

    def _handle(self, path, body):
        rig = self.rig
        # ---- show playback ----
        if path == "/api/go":
            # The page sends the id of the cue it's playing sound for, so the
            # lights and sound always match.
            i, cue = self._cue(body.get("id") or self.next)
            self._fire_lights(cue, cue["fade"])
            self.live = cue["id"]
            self.next = self.cues[i + 1]["id"] if i + 1 < len(self.cues) else None
            return {"fired": cue["id"]}
        if path == "/api/back":
            i = self._index(self.live)
            if i is None or i == 0:
                raise ValueError("Already at the first cue")
            # lights as of the previous cue = nearest cue at/before it with lights
            for j in range(i - 1, -1, -1):
                if self.cues[j]["lights"] is not None:
                    self._fire_lights(self.cues[j], BACK_FADE)
                    break
            self.live, self.next = self.cues[i - 1]["id"], self.cues[i]["id"]
            return None
        if path == "/api/reset":
            self.live, self.next = None, None
            self._normalize()
            return None
        if path == "/api/cue/standby":
            self.next = self._cue(body.get("id"))[1]["id"]
            return None
        if path == "/api/cue/preview":
            cue = self._cue(body.get("id"))[1]
            if cue["lights"] is None:
                raise ValueError("This cue doesn't change the lights")
            self._fire_lights(cue, 0.5)
            return None
        # ---- editing cues ----
        if path == "/api/cue/undo":
            if not self.undo_stack:
                raise ValueError("Nothing to undo")
            show, before, after, position, result = self.undo_stack[-1]
            if show != self.current or after != self.cues:
                raise ValueError("Show changed. Cannot undo this edit.")
            self.cues[:] = before
            if (self.live, self.next) == result:
                self.live, self.next = position
            self._save_shows()
            self.undo_stack.pop()
            return None
        if path == "/api/cue/add":
            src = str(body.get("from") or "stage")
            lights, areas, desc = self._lights_from(src)
            label = str(body.get("label") or "").strip()
            if not label and src not in ("stage", "none"):
                label = src
            cue = clean_cue({"id": new_id(), "label": label, "fade": DEFAULT_CUE_FADE,
                             "lights": lights, "areas": areas, "source": desc})
            li = self._index(self.live)
            if body.get("where") == "after" and li is not None:
                self.cues.insert(li + 1, cue)
                if self._index(self.next) == li + 2:  # new cue is now next in line
                    self.next = cue["id"]
            else:
                self.cues.append(cue)
            self._save_shows()
            return {"added": cue["id"]}
        if path == "/api/cue/update":
            i, cue = self._cue(body.get("id"))
            new = dict(cue)
            for k in ("label", "notes", "fade", "volume", "loop", "stop_others"):
                if k in body:
                    new[k] = body[k]
            if "sound" in body:
                new["sound"] = safe_rel_path(body["sound"]) if body["sound"] else ""
            if "lights_from" in body:
                new["lights"], new["areas"], new["source"] = \
                    self._lights_from(body["lights_from"])
            self.cues[i] = clean_cue(new)
            self._save_shows()
            return None
        if path == "/api/cue/move":
            i, cue = self._cue(body.get("id"))
            j = i + (1 if int(body.get("dir", 1)) > 0 else -1)
            if 0 <= j < len(self.cues):
                self.cues[i], self.cues[j] = self.cues[j], self.cues[i]
                self._save_shows()
            return None
        if path == "/api/cue/delete":
            i, cue = self._cue(body.get("id"))
            if self.next == cue["id"]:   # stand by whatever came after it
                self.next = self.cues[i + 1]["id"] if i + 1 < len(self.cues) else None
            del self.cues[i]
            self._save_shows()
            return None
        # ---- shows (each one is a folder in shows/) ----
        lib = self.library
        if path == "/api/show/new":
            name = self._show_name(body)
            if lib.name_taken(name):
                raise ValueError("There's already a show called %r" % name)
            self._ensure_current(lib.create(name))
            return None
        if path == "/api/show/select":
            sid = str(body.get("id", ""))
            lib.scan(force=True)
            if sid not in lib.shows:
                raise KeyError("That show isn't in the shows folder any more")
            if sid != self.current:
                self.current = None          # forces a fresh start at the top
            self._ensure_current(sid)
            return None
        if path == "/api/show/rename":     # display name only; folder stays put
            name = self._show_name(body)
            if lib.name_taken(name, except_id=self.current):
                raise ValueError("There's already a show called %r" % name)
            lib.shows[self.current]["name"] = name
            self._save_shows()
            return None
        if path == "/api/show/delete":     # moves the folder to shows/Archive
            sid = str(body.get("id", ""))
            if sid not in lib.shows:
                raise KeyError("That show isn't in the shows folder any more")
            where = lib.archive(sid)
            self._ensure_current()
            return {"archived": where}
        # ---- looks and sliders (unchanged) ----
        if path == "/api/color":
            i, rgb = int(body["light"]), body["rgb"]
            if not 0 <= i < len(ADDRESSES) or not isinstance(rgb, list) or len(rgb) != 3:
                raise ValueError("Invalid light or color")
            # Apply the entire mix in one output frame, preserving the exact dimmer.
            colors = dict(zip(("r", "g", "b", "w"), [clamp(v) for v in rgb] + [0]))
            with rig.lock:
                rig._step()
                rig.fade = None
                rig.cur[i].update(colors)
        elif path == "/api/light":
            i = int(body["light"])
            if not 0 <= i < len(ADDRESSES) or body["key"] not in KEYS:
                raise ValueError("bad light/key")
            rig.set_light(i, body["key"], body["value"])
        elif path == "/api/all":
            if body["key"] not in KEYS:
                raise ValueError("bad key")
            rig.set_all(body["key"], body["value"])
        elif path == "/api/area":
            if body["area"] not in rig.areas:
                raise ValueError("bad area")
            rig.set_area(body["area"], body["value"])
        elif path == "/api/master":
            rig.master = clamp(body["value"])
        elif path == "/api/blackout":
            rig.blackout = bool(body.get("on", not rig.blackout))
        elif path == "/api/look":
            name = body["name"]
            look = self.builtin.get(name) or self.custom.get(name)
            if look is None:
                raise KeyError("no look named %r" % name)
            if name != "Blackout":
                rig.blackout = False
            rig.recall(look, float(body.get("fade", 1.5)))
        elif path == "/api/save":
            name = str(body.get("name", "")).strip()[:40]
            if not name or name in self.builtin:
                raise ValueError("pick a different name")
            self.custom[name] = rig.snapshot()
            save_custom(self.custom)
        elif path == "/api/delete":
            name = body["name"]
            if name in self.custom:
                del self.custom[name]
                save_custom(self.custom)
        else:
            raise LookupError("unknown endpoint")
        return None

    def upload(self, raw_name, rfile, length):
        """Save an uploaded sound into the current show's sound/ folder."""
        with self.lock:
            show = self.current
        rel = self.library.upload(show, raw_name, rfile, length)
        out = self.state()
        out["uploaded"] = rel
        return out

    def sound_file(self, show_id, rel):
        with self.lock:
            return self.library.sound_file(show_id, rel)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _send_sound(self, quoted, head=False):
            """Serve /sounds/<show folder>/<path in that folder>, with byte
            ranges (Safari needs them to play audio)."""
            show_id, _, rel = quoted.partition("/")
            path = app.sound_file(urllib.parse.unquote(show_id),
                                  urllib.parse.unquote(rel))
            if path is None:
                return self._send(404, json.dumps({"error": "not found"}))
            size = os.path.getsize(path)
            start, end, code = 0, size - 1, 200
            rng = self.headers.get("Range", "")
            if rng.startswith("bytes="):
                first, _, last = rng[6:].split(",")[0].strip().partition("-")
                try:
                    if first == "":                    # last N bytes
                        start = max(0, size - int(last))
                    else:
                        start = int(first)
                        if last:
                            end = min(int(last), size - 1)
                    code = 206
                except ValueError:
                    start, end, code = 0, size - 1, 200
                if code == 206 and start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            length = max(0, end - start + 1)
            self.send_response(code)
            self.send_header("Content-Type", SOUND_TYPES[os.path.splitext(path)[1].lower()])
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if code == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            if head:
                return
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def do_HEAD(self):
            p = self.path.split("?")[0]
            try:
                if p.startswith("/sounds/"):
                    self._send_sound(p[len("/sounds/"):], head=True)
                else:
                    self.send_response(200 if p in ("/", "/index.html") else 404)
                    self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            p = self.path.split("?")[0]
            try:
                if p in ("/", "/index.html"):
                    self._send(200, PAGE, "text/html; charset=utf-8")
                elif p == "/api/state":
                    self._send(200, json.dumps(app.state()))
                elif p.startswith("/sounds/"):
                    self._send_sound(p[len("/sounds/"):])
                else:
                    self._send(404, json.dumps({"error": "not found"}))
            except (BrokenPipeError, ConnectionResetError):
                pass   # browser stopped loading (normal for audio)

        def do_POST(self):
            p = self.path.split("?")[0]
            if p == "/api/upload":
                try:
                    q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                    n = int(self.headers.get("Content-Length") or 0)
                    self._send(200, json.dumps(
                        app.upload(q.get("name", [""])[0], self.rfile, n)))
                except (BrokenPipeError, ConnectionResetError):
                    pass
                except Exception as e:
                    self.close_connection = True
                    self._send(400, json.dumps({"error": str(e)}))
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected JSON object")
                self._send(200, json.dumps(app.handle(p, body)))
            except LookupError as e:
                self._send(404, json.dumps({"error": str(e.args[0] if e.args else e)}))
            except Exception as e:
                self._send(400, json.dumps({"error": str(e)}))
    return Handler


def port_in_use(port):
    s = socket.socket()
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def main():
    ap = argparse.ArgumentParser(description="Classroom Lights")
    ap.add_argument("--dry-run", "--simulate", action="store_true",
                    help="run without the ENTTEC (no light output)")
    ap.add_argument("--device", help="serial device path (default: auto)")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    url = "http://localhost:%d" % args.port

    if port_in_use(args.port):
        print("Classroom Lights is already running - opening", url)
        if not args.no_browser:
            webbrowser.open(url)
        return

    dmx = DmxPort(args.device, args.dry_run)
    if args.dry_run:
        print("DRY RUN: no DMX will be sent.")
    else:
        print("Looking for the ENTTEC (the page works either way and keeps"
              " checking every 2 s)...")
    app = App(dmx)
    threading.Thread(target=app.output_loop, daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(app))
    print("Classroom Lights running at", url)
    print("To stop: quit the Classroom Lights app (or press Control-C here).")
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    def _stop(*_):
        raise KeyboardInterrupt
    for sig in ("SIGTERM", "SIGHUP"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), _stop)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        print("\nStopping - sending blackout.")
        app.running = False
        time.sleep(0.3)
        server.server_close()


with open(os.path.join(HERE, 'console.html'), encoding='utf-8') as page:
    PAGE = page.read()

if __name__ == "__main__":
    main()
