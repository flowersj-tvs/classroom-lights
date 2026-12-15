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
        self.running = True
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
        look = BUILTIN_LOOKS.get(source) or self.custom.get(source)
        if look is None:
            raise KeyError("no look named %r" % source)
        return clean_levels(look), {a: 255 for a in AREAS}, "Look: " + source

    def _fire_lights(self, cue, fade_s):
        if cue["lights"] is None:
            return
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
            "fading": self.rig.fading,
            "builtin": list(BUILTIN_LOOKS.keys()),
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
            extra = self._handle(path, body) or {}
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
        if path == "/api/light":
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
            look = BUILTIN_LOOKS.get(name) or self.custom.get(name)
            if look is None:
                raise KeyError("no look named %r" % name)
            if name != "Blackout":
                rig.blackout = False
            rig.recall(look, float(body.get("fade", 1.5)))
        elif path == "/api/save":
            name = str(body.get("name", "")).strip()[:40]
            if not name or name in BUILTIN_LOOKS:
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


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Classroom Lights</title>
<style>
:root{--bg:#15161a;--card:#22242b;--txt:#eee;--mut:#9aa;--acc:#ffb347}
*{box-sizing:border-box}
body{margin:0;font:16px -apple-system,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--txt)}
header{display:flex;align-items:center;gap:12px;padding:12px 18px;background:#0e0f12;position:sticky;top:0;z-index:5;flex-wrap:wrap}
h1{font-size:22px;margin:0 12px 0 0}
#status{padding:6px 12px;border-radius:20px;font-size:14px;font-weight:600}
.ok{background:#1f5f2f}.warn{background:#8a5a00}
main{padding:16px;max-width:1300px;margin:auto}
h2{font-size:18px;color:var(--mut);margin:22px 4px 10px;text-transform:uppercase;letter-spacing:.06em}
.looks{display:flex;flex-wrap:wrap;gap:10px}
button{font:inherit;font-weight:600;border:0;border-radius:12px;padding:16px 20px;min-width:120px;cursor:pointer;color:#111;background:#ddd}
button:active{transform:scale(.97)}
.lk-warm{background:linear-gradient(135deg,#ffb04a,#ff8c1a)}
.lk-cool{background:linear-gradient(135deg,#6fa8ff,#2f6fd6);color:#fff}
.lk-cross{background:linear-gradient(90deg,#ff9a2e 50%,#3d7fe0 50%);color:#fff;text-shadow:0 1px 2px #000}
.lk-crossf{background:linear-gradient(90deg,#3d7fe0 50%,#ff9a2e 50%);color:#fff;text-shadow:0 1px 2px #000}
.lk-white{background:#fff}
.lk-black,.danger{background:#000;color:#fff;border:2px solid #555}
.custom{background:#5b4b8a;color:#fff;position:relative}
.del{background:#444;color:#fff;min-width:0;padding:16px 12px;margin-left:-8px}
.bo-on{background:#d22;color:#fff;border-color:#f66}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:14px}
.sides{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media(max-width:900px){.sides{grid-template-columns:1fr}}
.side{border:2px solid #333;border-radius:18px;padding:10px}
.side h4{margin:2px 6px 10px;color:var(--acc);font-size:16px}
.card h3.lt{font-size:15px;flex-wrap:wrap}
.row label.al{width:92px}
.card{background:var(--card);border-radius:16px;padding:14px}
.card h3{margin:0 0 10px;display:flex;align-items:center;gap:10px;font-size:18px}
.card h3 small{color:var(--mut);font-weight:400;font-size:13px}
.sw{width:34px;height:34px;border-radius:50%;border:2px solid #555;margin-left:auto}
.row{display:flex;align-items:center;gap:10px;margin:8px 0}
.row label{width:62px;font-size:14px;color:var(--mut)}
.row output{width:38px;text-align:right;font-variant-numeric:tabular-nums}
input[type=range]{flex:1;height:34px;-webkit-appearance:none;background:transparent}
input[type=range]::-webkit-slider-runnable-track{height:10px;border-radius:5px;background:var(--trk,#555)}
input[type=range]::-webkit-slider-thumb{-webkit-appearance:none;width:30px;height:30px;border-radius:50%;background:#fff;margin-top:-10px;box-shadow:0 1px 4px #000}
.k-dim{--trk:linear-gradient(90deg,#222,#fff)}.k-r{--trk:linear-gradient(90deg,#222,#f33)}
.k-g{--trk:linear-gradient(90deg,#222,#3d3)}.k-b{--trk:linear-gradient(90deg,#222,#36f)}
.k-w{--trk:linear-gradient(90deg,#222,#ffe)}.k-m{--trk:linear-gradient(90deg,#300,#fc6)}
.master{display:flex;gap:16px;flex-wrap:wrap;align-items:flex-start}
.master .card{flex:1;min-width:280px}
#savebox{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
#savename{font:inherit;padding:14px;border-radius:12px;border:0;min-width:200px}
label.fade{display:flex;align-items:center;gap:8px;color:var(--mut);margin-left:auto}
label.fade input{width:22px;height:22px}
/* ---- show / cue list ---- */
#gobox{display:flex;align-items:center;gap:10px}
#go{background:#1fa34a;color:#fff;font-size:26px;letter-spacing:.08em;padding:14px 30px}
#go:disabled{background:#28402f;color:#7a8;cursor:default;transform:none}
#back{min-width:0;padding:14px 14px;background:#3a3d46;color:#fff}
#back:disabled{opacity:.4;cursor:default;transform:none}
#nextinfo{font-size:14px;line-height:1.35;max-width:340px}
#nextinfo b{color:#ffd36b}
.nt{color:var(--mut);font-size:13px}
#sndbar{display:flex;gap:6px;flex-wrap:wrap}
.chip{min-width:0;padding:8px 12px;border-radius:20px;background:#2d5a8a;color:#fff;font-size:14px;font-variant-numeric:tabular-nums}
.chip.all{background:#7a2a2a}
.show{background:var(--card);border-radius:16px;padding:14px}
.bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.bar select,.bar input,.ed select,.ed input[type=text],.ed input[type=number]{font:inherit;padding:10px;border-radius:10px;border:0}
.sm{min-width:0;padding:10px 14px;background:#3a3d46;color:#fff}
.tw{overflow-x:auto;margin:12px 0}
table.cues{width:100%;border-collapse:collapse}
.cues th{text-align:left;color:var(--mut);font-size:13px;font-weight:600;padding:6px;border-bottom:1px solid #333}
.cues td{padding:8px 6px;border-bottom:1px solid #2c2e36;vertical-align:middle}
.cues tbody tr{cursor:pointer}
.cues tbody tr:hover td{background:#2a2d36}
.cues tr.live td{background:#1d3d26!important}
.cues tr.next td{background:#4a3f12!important}
.cues .num{font-weight:700;font-size:18px;width:40px}
.cues .act{white-space:nowrap;text-align:right}
.cues .act button{min-width:0;padding:8px 11px;background:#3a3d46;color:#fff;margin-left:3px}
.tag{font-size:11px;font-weight:700;padding:2px 6px;border-radius:6px;margin-left:6px;vertical-align:middle}
.tag.l{background:#1fa34a;color:#fff}.tag.n{background:#c9a227;color:#111}
.dots{display:flex;gap:3px}.dots span{width:15px;height:15px;border-radius:50%;border:1px solid #555}
.miss{color:#f77}
.empty{color:var(--mut);padding:10px 4px}
.hint{color:var(--mut);font-size:13px;margin:12px 4px 0}
.warnbox{background:#5a3a00;border:1px solid #c98a1a;border-radius:10px;padding:10px 12px;margin-top:10px;font-size:14px}
.ed{margin-top:14px;border:2px solid #5b4b8a;border-radius:14px;padding:12px}
.ed h3{margin:0 0 6px}
.ed .row label{width:150px}
.ed .row label.ck{width:auto;color:var(--txt);display:flex;align-items:center;gap:8px}
.ed .row label.ck input{width:22px;height:22px;flex:none}
.ed .row label.up{width:auto;color:#fff;cursor:pointer;border-radius:12px}
#toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#333;color:#fff;padding:12px 18px;border-radius:12px;display:none;z-index:9;box-shadow:0 2px 12px #000;max-width:90vw}
</style></head><body>
<header><h1>🎭 Classroom Lights</h1><span id="status">…</span>
<div id="gobox"><button id="back" title="Back one cue (lights only, 1 s)">◀ Back</button><button id="go" title="Space bar">GO</button><div id="nextinfo"></div></div>
<div id="sndbar"></div>
<label class="fade"><input type="checkbox" id="fade" checked> Fade looks (1.5 s)</label>
<button id="bo" class="danger">BLACKOUT</button></header>
<main>
<h2>Show (cue list)</h2>
<div class="show">
 <div class="bar"><b>Show:</b><select id="showsel"></select>
  <button class="sm" id="shownew">New show</button><button class="sm" id="showren">Rename</button><button class="sm" id="showdel">Delete show</button>
  <button class="sm" id="showtop" style="margin-left:auto" title="Stand by the first cue">⟲ Back to top</button></div>
 <div class="nt" id="showinfo" style="margin:8px 2px 0"></div><div id="showwarn"></div>
 <div class="tw"><table class="cues"><thead><tr><th>#</th><th>Cue</th><th>Lights</th><th>Fade</th><th>Sound</th><th></th></tr></thead><tbody id="cuebody"></tbody></table>
  <div id="cueempty" class="empty">No cues yet. Set up the lights (tap a look or use the sliders), then tap “+ Add cue”.</div></div>
 <div class="bar"><input id="cuename" placeholder="Name for new cue (optional)" maxlength=60>
  <select id="cuesrc"></select>
  <select id="cuewhere"><option value="end">at the end</option><option value="after">right after the live cue</option></select>
  <button id="cueadd">+ Add cue</button></div>
 <div id="editor"></div>
 <p class="hint">Space bar = GO (click off any text box first) · Esc = fade out all sound · Tap a cue to stand it by, then GO.<br>Each show is a folder in “shows”, with its cues and sounds inside. Drop a show folder in there and it appears in the Show menu.</p>
</div>

<h2>Looks</h2>
<div class="looks" id="looks"></div>
<div id="savebox"><input id="savename" placeholder="Name this look…"><button id="savebtn">Save current as look</button></div>

<h2>Master</h2>
<div class="master">
 <div class="card"><h3>Grand master <small>scales every light's dimmer</small></h3>
  <div class="row"><label>Master</label><input type="range" min=0 max=255 id="gm" class="k-m"><output id="gmo"></output></div></div>
 <div class="card"><h3>Stage areas <small>brings each area up/down (scales its 2 lights)</small></h3><div id="areas"></div></div>
 <div class="card"><h3>All lights <small>sets all six at once</small><div class="sw" id="allsw"></div></h3><div id="all"></div></div>
</div>

<h2>Lights</h2>
<div class="sides"><div class="side"><h4>House Right side (Lights 1–3)</h4><div class="grid" id="gridR"></div></div>
<div class="side"><h4>House Left side (Lights 4–6)</h4><div class="grid" id="gridL"></div></div></div>
</main>
<div id="toast"></div>
<script>
const KEYS=[["dim","Dimmer"],["r","Red"],["g","Green"],["b","Blue"],["w","White"]];
let S=null, dragging=null, pending={}, timer=null, epoch=0;
const $=id=>document.getElementById(id);
// quiet=true: show problems as a small message instead of a popup (used by GO/Back)
async function post(path,body,quiet){
  epoch++;
  try{const r=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const j=await r.json(); if(j.error){if(quiet)flash(j.error);else alert(j.error);return null} S=j; render(); return j;}catch(e){status(false,"App not running")}
}
// throttle slider traffic: latest value per control, ~30/s
function queue(path,body,id){pending[id]=[path,body]; if(!timer) timer=setTimeout(flush,33)}
function flush(){timer=null; const p=pending; pending={};
  for(const id in p){fetch(p[id][0],{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(p[id][1])})}}
function slider(key,label,oninput){
  const row=document.createElement("div"); row.className="row";
  row.innerHTML=`<label>${label}</label><input type="range" min=0 max=255 class="k-${key}"><output>0</output>`;
  const inp=row.querySelector("input"), out=row.querySelector("output");
  inp.addEventListener("pointerdown",()=>dragging=inp);
  inp.addEventListener("pointerup",()=>setTimeout(()=>dragging=null,400));
  inp.addEventListener("input",()=>{out.value=inp.value; oninput(+inp.value)});
  return {row,inp,out};
}
function rgb(L,scale){ // rough preview of what the light looks like
  const d=L.dim/255*(scale==null?1:scale), w=+L.w;
  const c=k=>Math.min(255,Math.round((+L[k]+w*0.85)*d));
  return `rgb(${c("r")},${c("g")},${c("b")})`;
}
function swatch(L,el){el.style.background=rgb(L)}
const cards=[], allS={}, areaS={};
function build(){
  S.addresses.forEach((a,i)=>{
    const g=$(i<3?"gridR":"gridL"), fx=S.fixtures[i];
    const card=document.createElement("div"); card.className="card";
    card.innerHTML=`<h3 class="lt">Light ${fx.light} - addr ${fx.addr} - ${fx.position} → ${fx.target}<div class="sw"></div></h3>`;
    const sl={};
    KEYS.forEach(([k,l])=>{const s=slider(k,l,v=>{S.lights[i][k]=v;swatch(S.lights[i],card.querySelector(".sw"));queue("/api/light",{light:i,key:k,value:v},"l"+i+k)});sl[k]=s;card.appendChild(s.row)});
    cards.push({card,sl}); g.appendChild(card);
  });
  KEYS.forEach(([k,l])=>{const s=slider(k,l,v=>{S.lights.forEach(L=>L[k]=v);render();queue("/api/all",{key:k,value:v},"a"+k)});allS[k]=s;$("all").appendChild(s.row)});
  S.area_names.forEach(n=>{const s=slider("dim",n,v=>{S.areas[n]=v;queue("/api/area",{area:n,value:v},"ar"+n)});
    s.row.querySelector("label").className="al"; s.inp.className="k-m"; areaS[n]=s; $("areas").appendChild(s.row)});
  $("gm").addEventListener("pointerdown",()=>dragging=$("gm"));
  $("gm").addEventListener("pointerup",()=>setTimeout(()=>dragging=null,400));
  $("gm").addEventListener("input",()=>{$("gmo").value=$("gm").value;queue("/api/master",{value:+$("gm").value},"gm")});
  $("bo").onclick=()=>post("/api/blackout",{on:!S.blackout});
  $("savebtn").onclick=()=>{const n=$("savename").value.trim(); if(!n) return alert("Type a name first"); post("/api/save",{name:n}).then(r=>{if(r)$("savename").value=""})};
}
const CLS={"Warm Wash":"lk-warm","Cool Wash":"lk-cool","Complementary Cross":"lk-cross","Complementary Cross (flipped)":"lk-crossf","Full White":"lk-white","Blackout":"lk-black"};
let lastLooks="";
function renderLooks(){
  const key=JSON.stringify([S.builtin,S.custom]); if(key===lastLooks) return; lastLooks=key;
  const box=$("looks"); box.innerHTML="";
  const fade=()=>$("fade").checked?1.5:0;
  S.builtin.forEach(n=>{const b=document.createElement("button");b.textContent=n;b.className=CLS[n]||"";b.onclick=()=>post("/api/look",{name:n,fade:fade()});box.appendChild(b)});
  S.custom.forEach(n=>{const b=document.createElement("button");b.textContent=n;b.className="custom";b.onclick=()=>post("/api/look",{name:n,fade:fade()});
    const d=document.createElement("button");d.textContent="✕";d.className="del";d.title="Delete "+n;
    d.onclick=()=>{if(confirm('Delete look "'+n+'"?'))post("/api/delete",{name:n})};box.appendChild(b);box.appendChild(d)});
}
function status(ok,msg){const s=$("status");s.className=ok?"ok":"warn";s.textContent=msg}
function render(skipSliders){
  if(!S) return; if(!cards.length) build();
  renderLooks(); renderShow();
  if(S.connected) status(true,"● Connected: "+S.device);
  else if(S.dry_run) status(false,"⚠ Practice mode (dry run) – no lights will change");
  else status(false,"⚠ ENTTEC not found – plug it in; checking every 2 s");
  const bo=$("bo"); bo.className=S.blackout?"bo-on":"danger"; bo.textContent=S.blackout?"BLACKOUT ON – tap to restore":"BLACKOUT";
  cards.forEach((c,i)=>{const L=S.lights[i];
    if(!skipSliders) KEYS.forEach(([k])=>{const s=c.sl[k]; if(s.inp!==dragging){s.inp.value=L[k];s.out.value=L[k]}});
    swatch(L,c.card.querySelector(".sw"))});
  const same=k=>S.lights.every(L=>L[k]===S.lights[0][k]);
  KEYS.forEach(([k])=>{const s=allS[k]; if(s.inp!==dragging){const v=same(k)?S.lights[0][k]:"";s.inp.value=v===""?0:v;s.out.value=v===""?"mix":v}});
  swatch({dim:allS.dim.inp.value,r:+allS.r.inp.value,g:+allS.g.inp.value,b:+allS.b.inp.value,w:+allS.w.inp.value},$("allsw"));
  S.area_names.forEach(n=>{const s=areaS[n]; if(s.inp!==dragging){s.inp.value=S.areas[n];s.out.value=S.areas[n]}});
  if($("gm")!==dragging){$("gm").value=S.master;$("gmo").value=S.master}
}
async function poll(){
  const ep=epoch; // ignore a poll that started before a button press (it'd be out of date)
  try{const r=await fetch("/api/state");const j=await r.json();if(ep===epoch){S=j;if(!dragging)render()}}catch(e){status(false,"⚠ App stopped – double-click Start Lights again")}
  setTimeout(poll,S&&S.fading?100:700);
}

/* ================= Show / cue list ================= */
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const cueIdx=id=>S.show.cues.findIndex(c=>c.id===id);
const cueTitle=(c,i)=>"Cue "+(i+1)+(c.label?" – "+c.label:"");
function nextCue(){const i=cueIdx(S.show.next);return i<0?null:S.show.cues[i]}
function flash(m,stay){const t=$("toast");t.textContent=m;t.style.display="block";clearTimeout(flash.t);if(!stay)flash.t=setTimeout(()=>t.style.display="none",3500)}
function lookOptions(){ // [value,label] for "where do the lights come from"
  return [["stage","Lights: what's on stage now"]].concat(S.builtin.concat(S.custom).map(n=>[n,"Lights: look “"+n+"”"]),[["none","No light change (sound only)"]]);
}
function fillSelect(sel,opts,keep){const v=keep?sel.value:null;sel.innerHTML=opts.map(([v,l])=>`<option value="${esc(v)}">${esc(l)}</option>`).join("");if(v!=null&&opts.some(o=>o[0]===v))sel.value=v}
function soundText(c){
  let h="";
  if(c.sound){const miss=!S.sounds.includes(c.sound);
    h=`<span class="${miss?"miss":""}" title="${esc(c.sound)}">♪ ${esc(c.sound.split("/").pop())}${c.volume<100?" "+c.volume+"%":""}${c.loop?" ⟳":""}${miss?" (missing!)":""}</span>`}
  if(c.stop_others) h+=(h?"<br>":"")+"<span class='nt'>fades out other sound</span>";
  return h||"<span class='nt'>—</span>";
}
function dots(c){
  if(!c.lights) return "<span class='nt'>no change</span>";
  return `<div class="dots" title="${esc(c.source)}">`+c.lights.map((L,i)=>{const a=c.areas?c.areas[S.fixtures[i].target]:255;return `<span style="background:${rgb(L,(a==null?255:a)/255)}"></span>`}).join("")+"</div>";
}
let lastShow="", editing=null, edFor=null;
function renderShow(){
  const sh=S.show, key=JSON.stringify([sh,S.sounds,S.builtin,S.custom]);
  if(key!==lastShow){lastShow=key;buildShow()}
  renderGo(); warm();
}
function buildShow(){
  const sh=S.show;
  fillSelect($("showsel"),sh.list.map(s=>[s.id,s.name+(sh.list.filter(o=>o.name===s.name).length>1?" ("+s.id+")":"")])); $("showsel").value=sh.id;
  $("showinfo").textContent="Folder: ClassroomLights/"+sh.folder+" · "+S.sounds.length+" sound file"+(S.sounds.length===1?"":"s")+" in it";
  $("showwarn").innerHTML=[sh.rig_warning].concat(sh.problems||[]).filter(Boolean).map(m=>`<div class="warnbox">⚠ ${esc(m)}</div>`).join("");
  fillSelect($("cuesrc"),lookOptions(),true);
  const tb=$("cuebody"); tb.innerHTML="";
  $("cueempty").style.display=sh.cues.length?"none":"block";
  sh.cues.forEach((c,i)=>{
    const tr=document.createElement("tr");
    const isL=c.id===sh.live, isN=c.id===sh.next;
    tr.className=isL?"live":isN?"next":"";
    tr.innerHTML=`<td class="num">${i+1}</td><td><b>${esc(c.label||"(no name)")}</b>${isL?'<span class="tag l">LIVE</span>':""}${isN?'<span class="tag n">NEXT</span>':""}${c.notes?`<div class="nt">${esc(c.notes)}</div>`:""}</td>
      <td>${dots(c)}</td><td>${c.fade} s</td><td>${soundText(c)}</td>
      <td class="act"><button title="Move up">▲</button><button title="Move down">▼</button><button title="Edit">✎ Edit</button><button title="Delete">✕</button></td>`;
    tr.onclick=()=>post("/api/cue/standby",{id:c.id});
    const [up,dn,ed,del]=tr.querySelectorAll(".act button");
    up.onclick=e=>{e.stopPropagation();post("/api/cue/move",{id:c.id,dir:-1})};
    dn.onclick=e=>{e.stopPropagation();post("/api/cue/move",{id:c.id,dir:1})};
    ed.onclick=e=>{e.stopPropagation();openEditor(c.id)};
    del.onclick=e=>{e.stopPropagation();if(confirm(`Delete ${cueTitle(c,i)}?`))post("/api/cue/delete",{id:c.id})};
    tb.appendChild(tr);
  });
  if(editing&&edFor!==editing) buildEditor(); else refreshEditor();
}
function renderGo(){
  const sh=S.show, c=nextCue(), li=cueIdx(sh.live);
  $("go").disabled=!c; $("back").disabled=li<=0;
  let h=li>=0?`<div class="nt">Live: ${esc(cueTitle(sh.cues[li],li))}</div>`:`<div class="nt">${sh.cues.length?"Top of show":"No cues yet"}</div>`;
  if(c) h+=`<div>Next: <b>${esc(cueTitle(c,cueIdx(c.id)))}</b></div>`+(c.notes?`<div class="nt">${esc(c.notes)}</div>`:"");
  else if(sh.cues.length) h+="<div><b>End of show</b></div>";
  if($("nextinfo").innerHTML!==h) $("nextinfo").innerHTML=h;
}
let lastGo=0;
function go(){
  if(!S) return; const now=Date.now(); if(now-lastGo<300) return; lastGo=now;
  const c=nextCue(); if(!c){flash(S.show.cues.length?"End of the show – tap a cue to stand it by":"No cues yet – add some in the Show section");return}
  playCue(c); // start sound right away, while the key press still counts as a "click"
  const i=cueIdx(c.id); S.show.live=c.id; S.show.next=i+1<S.show.cues.length?S.show.cues[i+1].id:null; renderShow();
  post("/api/go",{id:c.id},true);
}
function back(){if(S&&cueIdx(S.show.live)>0)post("/api/back",{},true)}
$("go").onclick=go; $("back").onclick=back;
$("showsel").onchange=e=>{editing=null;post("/api/show/select",{id:e.target.value});e.target.blur()};
$("shownew").onclick=()=>{const n=prompt("Name for the new show:");if(n&&n.trim()){editing=null;post("/api/show/new",{name:n})}};
$("showren").onclick=()=>{const n=prompt("New name for this show:",S.show.name);if(n&&n.trim()&&n.trim()!==S.show.name)post("/api/show/rename",{name:n})};
$("showdel").onclick=()=>{if(confirm(`Remove “${S.show.name}” from the Show menu?\n\nIts folder (cues, sounds and everything else in it) moves to shows/Archive. Nothing is erased - move the folder back to bring the show back.`)){editing=null;post("/api/show/delete",{id:S.show.id}).then(r=>{if(r)flash("Moved to "+r.archived)})}};
$("showtop").onclick=()=>post("/api/reset",{});
$("cueadd").onclick=()=>post("/api/cue/add",{label:$("cuename").value,from:$("cuesrc").value,where:$("cuewhere").value}).then(r=>{if(r){$("cuename").value="";openEditor(r.added)}});

/* ---- cue editor ---- */
function openEditor(id){editing=id;edFor=null;buildEditor();$("editor").scrollIntoView({behavior:"smooth",block:"nearest"})}
function closeEditor(){editing=null;edFor=null;$("editor").innerHTML="";stopTest()}
function upd(f){return post("/api/cue/update",Object.assign({id:editing},f))}
function buildEditor(){
  const i=cueIdx(editing); if(i<0) return closeEditor();
  const c=S.show.cues[i]; edFor=editing;
  $("editor").innerHTML=`<div class="ed"><h3 id="ed_t"></h3>
  <div class="row"><label>Name</label><input type="text" id="ed_label" maxlength=60 style="flex:1"></div>
  <div class="row"><label>Notes / when to GO</label><input type="text" id="ed_notes" maxlength=200 style="flex:1" placeholder="e.g. after the cue line"></div>
  <div class="row"><label>Fade time (seconds)</label><input type="number" id="ed_fade" min=0 max=600 step=0.5 style="width:110px"><span class="nt">0 = snap</span></div>
  <div class="row" style="flex-wrap:wrap"><label>Lights</label><span id="ed_lt" style="flex:1;min-width:160px"></span><button class="sm" id="ed_prev">Show on stage</button><select id="ed_src"></select></div>
  <div class="row" style="flex-wrap:wrap"><label>Sound</label><select id="ed_snd" style="flex:1;min-width:160px"></select><button class="sm" id="ed_play">▶ Test</button><label class="sm up">Add a sound file…<input type="file" id="ed_up" accept="audio/*,.mp3,.m4a,.wav,.aif,.aiff,.aac,.ogg" hidden></label></div>
  <div class="row"><label>Volume</label><input type="range" min=0 max=100 id="ed_vol" class="k-m"><output id="ed_volo"></output></div>
  <div class="row"><label></label><label class="ck"><input type="checkbox" id="ed_loop"> Loop the sound (repeats until faded out)</label></div>
  <div class="row"><label></label><label class="ck"><input type="checkbox" id="ed_stop"> When this cue GOes, fade out sounds that are already playing</label></div>
  <div class="row"><label></label><button id="ed_done">Done</button></div></div>`;
  $("ed_label").value=c.label; $("ed_notes").value=c.notes; $("ed_fade").value=c.fade;
  $("ed_vol").value=c.volume; $("ed_volo").value=c.volume+"%"; $("ed_loop").checked=c.loop; $("ed_stop").checked=c.stop_others;
  $("ed_label").onchange=e=>upd({label:e.target.value});
  $("ed_notes").onchange=e=>upd({notes:e.target.value});
  $("ed_fade").onchange=e=>upd({fade:e.target.value});
  $("ed_vol").oninput=e=>{$("ed_volo").value=e.target.value+"%";if(testA)testA.volume=e.target.value/100};
  $("ed_vol").onchange=e=>upd({volume:+e.target.value});
  $("ed_loop").onchange=e=>upd({loop:e.target.checked});
  $("ed_stop").onchange=e=>upd({stop_others:e.target.checked});
  $("ed_snd").onchange=e=>{stopTest();upd({sound:e.target.value})};
  $("ed_src").onchange=e=>{const v=e.target.value;e.target.value="";e.target.blur();if(v)upd({lights_from:v})};
  $("ed_prev").onclick=()=>post("/api/cue/preview",{id:editing});
  $("ed_play").onclick=()=>testA?stopTest():testSound($("ed_snd").value,+$("ed_vol").value);
  $("ed_up").onchange=async e=>{const f=e.target.files[0];e.target.value="";const n=await uploadSound(f);if(n&&editing)upd({sound:n})};
  $("ed_done").onclick=closeEditor;
  refreshEditor();
}
function refreshEditor(){ // update the parts that can change without wiping what you're typing
  if(!editing||edFor!==editing) return;
  const i=cueIdx(editing); if(i<0) return closeEditor();
  const c=S.show.cues[i];
  $("ed_t").textContent="Editing "+cueTitle(c,i);
  $("ed_lt").innerHTML=c.lights?`<span style="display:inline-flex;vertical-align:middle">${dots(c)}</span> <span class="nt">${esc(c.source||"Recorded")}</span>`:"<span class='nt'>No light change – the lights stay as they are</span>";
  $("ed_prev").disabled=!c.lights;
  fillSelect($("ed_src"),[["","Change the lights to…"]].concat(lookOptions().map(([v,l])=>[v,l.replace(/^Lights: /,"")])));
  const sel=$("ed_snd");
  if(document.activeElement!==sel){
    const opts=[["","(no sound)"]].concat(S.sounds.map(n=>[n,n]));
    if(c.sound&&!S.sounds.includes(c.sound)) opts.push([c.sound,c.sound+" (missing!)"]);
    fillSelect(sel,opts); sel.value=c.sound;
  }
}
async function uploadSound(file){
  if(!file) return null;
  if(file.size>500*1024*1024){alert("That file is over 500 MB.");return null}
  if(S.sounds.includes("sound/"+file.name)&&!confirm(`“${file.name}” is already in this show's sound folder. Replace it?`)) return null;
  flash("Adding "+file.name+"…",true);
  try{const r=await fetch("/api/upload?name="+encodeURIComponent(file.name),{method:"POST",body:file});
    const j=await r.json(); if(j.error){$("toast").style.display="none";alert(j.error);return null}
    S=j; render(); flash("Added "+j.uploaded); return j.uploaded;
  }catch(e){$("toast").style.display="none";alert("Couldn't add that file: "+e);return null}
}

/* ---- sound playback (plays in this browser window) ---- */
const playing=[], preload={};
// sounds are files inside the current show's folder, e.g. "sfx/thunder.mp3"
const sndURL=n=>"/sounds/"+encodeURIComponent(S.show.id)+"/"+n.split("/").map(encodeURIComponent).join("/");
function warm(){ // pre-load the standby cue's sound so GO is instant
  const c=nextCue(); if(!c||!c.sound||!S.sounds.includes(c.sound)) return;
  const u=sndURL(c.sound); if(preload[u]) return;
  const a=new Audio(); a.preload="auto"; a.src=u; a.load(); preload[u]=a;
}
function getAudio(n){const u=sndURL(n), a=preload[u]; delete preload[u]; return (a&&a.paused&&a.currentTime===0)?a:new Audio(u)}
function dropP(p){const i=playing.indexOf(p);if(i>=0)playing.splice(i,1);renderSnd()}
function fadeOut(p,secs){
  if(p.fading) return; p.fading=true;
  const a=p.a, v0=a.volume, t0=Date.now(), ms=Math.max(50,secs*1000);
  (function tick(){const k=Math.min(1,(Date.now()-t0)/ms); a.volume=Math.max(0,v0*(1-k));
    if(k<1) setTimeout(tick,30); else {a.pause();dropP(p)}})();
}
function stopAll(secs){playing.slice().forEach(p=>fadeOut(p,secs))}
function playCue(c){
  if(c.stop_others) stopAll(Math.max(0.3,c.fade));
  if(!c.sound) return;
  if(!S.sounds.includes(c.sound)){flash("Sound file missing: "+c.sound);return}
  const a=getAudio(c.sound); a.loop=!!c.loop; a.volume=Math.max(0,Math.min(1,c.volume/100));
  const p={a,name:c.sound.split("/").pop()}; playing.push(p); a.onended=()=>dropP(p);
  const pr=a.play(); if(pr&&pr.catch) pr.catch(e=>{dropP(p);flash("Couldn't play "+c.sound+" – "+(e.message||e))});
  renderSnd();
}
const mmss=t=>isFinite(t)?Math.floor(t/60)+":"+String(Math.floor(t%60)).padStart(2,"0"):"–";
function renderSnd(){
  const bar=$("sndbar"); bar.innerHTML="";
  playing.forEach(p=>{const b=document.createElement("button");b.className="chip";b.title="Tap to fade out";
    b.textContent=`♪ ${p.name} ${mmss(p.a.currentTime)}/${mmss(p.a.duration)}${p.a.loop?" ⟳":""} ■`;b.onclick=()=>fadeOut(p,1);bar.appendChild(b)});
  if(playing.length>1){const b=document.createElement("button");b.className="chip all";b.textContent="■ Stop all sound (Esc)";b.onclick=()=>stopAll(0.5);bar.appendChild(b)}
}
setInterval(()=>{if(playing.length)renderSnd()},500);
let testA=null;
function stopTest(){if(testA){testA.pause();testA=null}const b=$("ed_play");if(b)b.textContent="▶ Test"}
function testSound(n,vol){
  if(!n) return flash("Pick a sound first");
  testA=new Audio(sndURL(n)); testA.volume=vol/100; testA.onended=stopTest;
  testA.play().catch(e=>{flash("Couldn't play "+n+" – "+(e.message||e));stopTest()}); $("ed_play").textContent="■ Stop";
}

/* ---- keyboard: Space = GO, Esc = fade out sound ---- */
function typing(el){
  if(!el||!el.tagName) return false;
  if(el.tagName==="TEXTAREA"||el.isContentEditable) return true;
  return el.tagName==="INPUT"&&["text","number","search","email","url","password",""].includes((el.type||"").toLowerCase());
}
const isSpace=e=>e.code==="Space"||e.key===" ";
document.addEventListener("keydown",e=>{
  if(e.key==="Escape"){stopAll(0.5);return}
  if(!isSpace(e)||typing(e.target)||e.metaKey||e.ctrlKey||e.altKey) return;
  e.preventDefault(); e.stopPropagation();   // don't also "press" a focused button
  if(!e.repeat) go();
},true);
document.addEventListener("keyup",e=>{if(isSpace(e)&&!typing(e.target)){e.preventDefault();e.stopPropagation()}},true);
document.addEventListener("click",e=>{const b=e.target.closest&&e.target.closest("button");if(b)b.blur()});
poll();
</script></body></html>
"""

if __name__ == "__main__":
    main()
