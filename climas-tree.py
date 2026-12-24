#!/usr/bin/env python3
"""Christmas Boulder  (text-only: no background colours; Linux / macOS / Windows)

A terminal animation: a Christmas tree that is a bouldering wall.  Every
process on this machine sets a route on it (or only the busiest N with
--climbers N), built from what that process is using right now.  Processes
that are using the CPU get on the wall and climb; idle ones leave their holds
up and rest.

    (@)     jug      one per thread
    {####}  volume   one per 25 MB of memory
    [==]    crimp    one per 4% CPU
    (U)     pocket   one per child process
    >%<     pinch    one per 4 open files

Routes share the wall in proportion to their size, a busier process climbs faster, and
the star is the TOP hold.  Every tier of the tree overhangs the one below, so
routes near the edge have to pull a roof; climbers also traverse, rest, dyno,
skip holds and fall.  The tree stands in a pass between two snowy mountains;
whoever tops out jumps off the star and comes down one of them to the village
on skis, a snowboard or a sled, under a paraglider, or as a snowball.

    python3 climas-tree.py [--speed 1.0] [--climbers all|N] [--screensaver]      q / Ctrl-C to quit
"""
import argparse
import math
import os
import random
import signal
import subprocess
import sys
import threading
import time

# sys.platform is 'win32' on every Windows (32- and 64-bit); 'darwin' on macOS.
WIN = sys.platform == "win32"
if WIN:
    import msvcrt
else:
    import select
    import termios
    import tty

LEVELS = 7                         # tiers of the tree
TOP = 3                            # screen row of the star's centre

ROUTES = [220, 39, 201, 208, 46, 141, 51, 231, 203, 118, 75, 213, 180, 87, 229, 171,
          196, 226, 33, 165, 82, 214, 123, 199, 154, 105, 45, 218, 190, 99, 209, 159]   # route colours
# resource -> hold: (glyph, amount per hold, legend); order matches the sampled values
KINDS = (("(@)", 1, "thread"), ("{####}", 25, "25 MB"), ("[==]", 4, "4% cpu"),
         ("(U)", 1, "child"), (">%<", 4, "4 files"))
THR, MEM, CPU, KID, FDS = range(5)
SHAPES = (("(@)", "(&)", "<@>", "(8)"), ("{####}", "{%%%%}", "/####\\", "[####]"),      # per kind,
          ("[==]", "[--]", "<==>", "[~~]"), ("(U)", "(u)", "\\_/", "{U}"),              # picked per hold
          (">%<", ")%(", ">X<", "}%{"))
SPARE = ("(o)", "[=]", "{#}", "<u>")
LIGHTS = (196, 220, 39, 46, 201)
SKI_SPEED = {"ski": 0.8, "tumble": 0.8, "board": 0.8, "sled": 1.0, "tuck": 1.3}   # along the ridge
DESCENTS = ("ski",) * 5 + ("board",) * 4 + ("tuck",) * 3 + ("tumble",) * 3 + ("sled",) * 2 + ("para",) * 2
SLIP = {"dyno": 0.12, "roof": 0.08}    # chance to come off after a move (default 0.02)
POSES = (("\\o ", " |\\"), (" o/", "/| "),       # reach left / right
         ("\\o ", "/|_"), (" o/", "_|\\"),       # flag
         ("\\o/", " |>"), ("\\o/", "<| "),       # heel hook
         ("\\o_", "/ \\"), ("_o/", "/ \\"))     # wide span


# ============================================================================
#  Processes -> climbers
# ============================================================================
def _run(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=10).stdout


def sample_procs(want):
    """{pid: (name, [threads, MB, cpu, children, open files])}

    cpu is % (POSIX) or cumulative seconds (Windows).  Open files are only
    counted for the pids in `want`, and only where the OS lets us look.
    """
    out = {}
    if WIN:
        txt = _run("powershell", "-NoProfile", "-Command",
                   "Get-Process | % { '{0}|{1}|{2}|{3}|{4}|{5}' -f $_.Id,$_.Threads.Count,"
                   "$_.WorkingSet64,[double]$_.CPU,$_.HandleCount,$_.ProcessName }")
        for ln in txt.splitlines():
            f = ln.strip().split("|", 5)
            if len(f) == 6 and f[0].isdigit():
                out[int(f[0])] = (f[5], [int(f[1]), int(f[2]) >> 20,
                                         float(f[3].replace(",", ".")), 0, int(f[4])])
        return out
    threads = {}
    mac = sys.platform == "darwin"
    if mac:                            # no nlwp column: -M prints one row per thread
        for ln in _run("ps", "-axM").splitlines()[1:]:
            f = ln.split()
            pid = f[0] if ln[:1].isspace() else f[1]
            threads[pid] = threads.get(pid, 0) + 1
    fields = "pid=,ppid=,pcpu=,rss=," + ("comm=" if mac else "nlwp=,comm=")
    kids = {}
    for ln in _run("ps", "-axo", fields).splitlines():
        f = ln.split(None, fields.count(","))
        name = os.path.basename(f[-1].strip())
        if name == "ps":
            continue
        kids[f[1]] = kids.get(f[1], 0) + 1
        out[int(f[0])] = (name, [threads.get(f[0], 1) if mac else int(f[4]),
                                 int(f[3]) >> 10, float(f[2]), 0, 0])
    for pid, (_, v) in out.items():
        v[KID] = kids.get(str(pid), 0)
    want = [p for p in want if p in out]
    if mac and want:
        pid = None
        for ln in _run("lsof", "-p", ",".join(map(str, want)), "-Ff").splitlines():
            if ln[:1] == "p":
                pid = int(ln[1:])
            elif ln[:1] == "f" and ln[1:2].isdigit() and pid in out:
                out[pid][1][FDS] += 1
    elif want:
        for pid in want:
            try:
                out[pid][1][FDS] = len(os.listdir(f"/proc/{pid}/fd"))
            except OSError:
                pass
    return out


class ProcWatch(threading.Thread):
    """Samples the process table in the background so the animation never stalls."""

    def __init__(self):
        super().__init__(daemon=True)
        self.procs, self.gen = {}, 0
        self.want = ()                 # pids on the wall (set by the scene)

    def run(self):
        prev, pt = {}, time.time()
        while True:
            try:
                procs = sample_procs(self.want)
            except Exception:
                procs = {}
            now = time.time()
            if WIN:
                dt = max(now - pt, 0.1)
                cum = {p: v[CPU] for p, (_, v) in procs.items()}
                for p, (_, v) in procs.items():
                    v[CPU] = max(0.0, v[CPU] - prev.get(p, v[CPU])) / dt * 100
                prev, pt = cum, now
            if not procs:              # process table unreadable: stand-in climbers
                procs = {-i: (f"demo-{i}", [3 * i, 60 * i, 8.0 * i, i % 3, 12 * i])
                         for i in range(1, 9)}
            self.procs, self.gen = procs, self.gen + 1
            time.sleep(2)


class Climber:
    def __init__(self, pid, col):
        self.pid, self.col = pid, col
        self.name, self.res = "", [1, 0, 0.0, 0, 0]
        self.idx = -1                  # -1 ground, 0..n-1 hold, n = TOP
        self.act, self.t_act, self.vy, self.dir = "step", 0.0, 0.0, 1
        self.style, self.trick = "ski", ""      # how it comes down after topping out
        self.next = None
        self.pos = None
        self.sends = 0
        self.holds = 0

    def natural(self):
        """Holds per kind before any scaling; always at least one jug."""
        counts = [int(v / unit + 0.5) for v, (_, unit, _) in zip(self.res, KINDS)]
        counts[THR] = max(1, counts[THR])
        return counts

    def route(self, cap):
        """Hold kinds, bottom to top: one per unit of each resource, scaled to fit `cap`."""
        counts = self.natural()
        total = sum(counts)
        if total > cap:
            fair = [n * cap / total for n in counts]
            counts = [max(1, round(f)) if f else 0 for f in fair]
            while sum(counts) > cap:            # trim whichever kind is most over its share
                k = max(range(len(counts)), key=lambda k: counts[k] - fair[k])
                counts[k] -= 1
        # hash order: a hold keeps its place among the others when amounts change
        return [k for _, k in sorted((hsh(k * 131 + i, self.pid & 0xFFFF), k)
                                     for k, n in enumerate(counts) for i in range(n))]


# ============================================================================
#  Rendering
# ============================================================================
KEEP = object()


def hsh(a, b):
    h = (a * 374761393 + b * 668265263) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return (h ^ (h >> 16)) & 0xFFFF


class Grid:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.c = [[(" ", None, None, False)] * w for _ in range(h)]

    def put(self, x, y, ch, fg=None, bg=KEEP, bold=False):
        if 0 <= x < self.w and 0 <= y < self.h:
            if bg is KEEP:
                bg = self.c[y][x][2]
            self.c[y][x] = (ch, fg, bg, bold)

    def text(self, cx, y, s, fg=None, bold=False):
        self.sprite(cx - len(s) // 2, y, s, fg, bold, False)

    def sprite(self, x0, y, s, fg=None, bold=True, clear=True):
        """Left-aligned text; with `clear`, spaces are transparent."""
        for i, ch in enumerate(s):
            if ch != " " or not clear:
                self.put(x0 + i, y, ch, fg(ch) if callable(fg) else fg, KEEP, bold)

    def lines(self):
        out = []
        for row in self.c:
            parts, prev = [], None
            for ch, fg, bg, bold in row:
                st = (fg, bg, bold)
                if st != prev:
                    sgr = "0" + (";1" if bold else "")
                    if fg is not None:
                        sgr += f";38;5;{fg}"
                    if bg is not None:
                        sgr += f";48;5;{bg}"
                    parts.append(f"\x1b[{sgr}m")
                    prev = st
                parts.append(ch)
            parts.append("\x1b[0m")
            out.append("".join(parts))
        return out

    def plain(self):
        return "\n".join("".join(c[0] for c in row).rstrip() for row in self.c)


# village: (wall colour, roof colour, rows); o = window, n = door
BUILDINGS = (
    (180, 167, ("   __   ", "  /  \\  ", " /____\\ ", " |o n | ")),
    (250, 131, ("  ____[] ", " /______\\", " |o n  o|")),
    (146, 255, (" _______ ", " |o o o| ", " |o o o| ", " |o o o| ", " |__n__| ")),
    (223, 255, ("   +   ", "  /^\\  ", "  |o|  ", " /___\\ ", " |_n_| ")),
    (138, 255, (" _________ ", " |o o o o| ", " |o o o o| ", " |_n_|_n_| ")),
    (94, 34, ("  ^  ", " /^\\ ", "/^^^\\", "  |  ")),
    (244, 244, (" o ", " | ", " | ")),
)
class Scene:
    def __init__(self, speed=1.0, nclimb=0, watch=None):
        self.nclimb = nclimb  # None: every process
        self.watch = watch
        self.gen = 0
        self.joined = 0
        self.climbers = [None] * (nclimb or 0)
        self.busy = []
        self.news = ("Merry Christmas!", 255)
        self.flash = (0, 231)
        self.speed = speed
        self.t0 = time.time()
        self.flakes = []
        self.cols, self.rows = 0, 0
        self.fd = None        # POSIX: stdin fd while keys are wanted
        self.keys = False     # Windows: poll msvcrt
        self.anykey = False   # screensaver: any key quits

    def wait(self, dur):
        end = time.time() + dur
        while True:
            now = time.time()
            if now >= end:
                break
            self.frame()
            self.poll_keys()
            time.sleep(max(0.0, (1 / 24 if WIN else 1 / 30) - (time.time() - now)))

    def poll_keys(self):
        if WIN:
            if not self.keys:
                return
            while msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):      # arrow / function key: swallow its 2nd code
                    msvcrt.getwch()
                    continue
                if self.anykey or ch in ("q", "Q", "\x03", "\x1b"):
                    raise KeyboardInterrupt
            return
        if self.fd is None:
            return
        while select.select([self.fd], [], [], 0)[0]:
            ch = os.read(self.fd, 16)
            if not ch or self.anykey or b"q" in ch.lower() or b"\x03" in ch:
                raise KeyboardInterrupt

    # -- geometry --------------------------------------------------------------
    def geom(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.P = max(2, min(10, (rows - 16 - TOP) // LEVELS))   # rows per tier
        self.TH = 5                         # trunk height: room for the village
        self.TS = max(3, min(10, int((cols / 2 - 6) / (LEVELS + 0.5))))
        self.OV = max(2, self.TS // 2)      # how far a tier overhangs the next one
        self.cx = cols // 2
        self.fy = 3 + TOP
        self.gy = self.fy + self.P * LEVELS + self.TH   # ground row
        self.nlegend = max(3, min(8, rows // 4))        # processes listed top-left

    def hw(self, r):
        t, j = divmod(r, self.P)
        return 3 + t * self.TS + j * (self.TS + self.OV) / (self.P - 1)

    def surf(self, x):
        """Screen row of the near mountains' surface at column `x`.

        One peak each side of the tree, which stands in the pass between them;
        the left one is lower so its summit clears the process table.
        """
        d = abs(x - self.cx)
        dp = max(24.0, min(self.cols * 0.28, 46.0))         # how far out the peaks are
        peak = TOP + 2 if x >= self.cx else 4 + self.nlegend
        y = peak + ((d - dp) * 0.55 * self.P / self.TS if d >= dp else (dp - d) * 0.5)
        y += (1.2 * math.sin(d * 0.11 + 1) + 0.6 * math.sin(d * 0.33)) * min(1.0, abs(d - dp) / 8)
        return min(self.gy, y)

    def mountain(self):
        """Cells of the scenery behind the tree (cached per terminal size):
        a far range of blue peaks, then the big snowy mountain the skiers come down."""
        key = (self.cols, self.rows)
        if getattr(self, "mtn_key", None) == key:
            return self.mtn
        self.mtn_key, out, cx = key, {}, self.cx
        ridge = [self.surf(x) for x in range(self.cols)]

        # far range: sharp 45-degree peaks with snow caps, tallest (furthest) first
        peaks = []
        for k in range(self.cols // 16 + 2):
            px = k * 16 - 6 + hsh(k, 5) % 10
            if 0 <= px < self.cols and abs(px - cx) > 20:
                peaks.append((5 + hsh(k, 9) % 9, px))
        for h, px in sorted(peaks, reverse=True):
            top = max(1, int(ridge[px]) - h)
            for x in range(max(0, px - h - 6), min(self.cols, px + h + 7)):
                y0 = top + abs(x - px)
                for y in range(y0, int(ridge[x])):
                    if abs(x - cx) < self.hw(min(max(y - self.fy, 0), self.P * LEVELS - 1)) + 7:
                        continue                # leave clear sky around the tree
                    cell = None
                    if y == y0:
                        cell = ("^" if x == px else "/" if x < px else "\\", 110, True)
                    elif y - top <= h // 3 + hsh(x, px) % 2:            # snow cap, ragged lower edge
                        cell = ("*.'"[hsh(x, y + px) % 3], 255 if x < px else 153, False)
                    elif x > px and hsh(x * 7, y * 3 + px) % 5 == 0:    # shaded east face
                        cell = (":", 60, False)
                    out[x, y] = cell

        # the near mountain: a smooth ridge line, snow on top, firs thickening towards the valley
        for x in range(self.cols):
            ys = int(ridge[x])
            out[x, ys] = ("'-._"[int((ridge[x] - ys) * 4)], 255, True)
            for y in range(ys + 1, self.gy - self.TH):          # the village keeps its own rows
                v = hsh(x * 3 + 1, y * 5 + 2) / 65535
                low = (y - ys) / max(1, self.gy - ys)
                if y - ys <= 2:
                    cell = ("*.~'"[hsh(x, y) % 4], 255, False) if v < 0.45 else None
                elif v < 0.02 + 0.22 * low * low:
                    cell = ("^", (22, 29, 28)[hsh(x, y) % 3], False)
                elif v > 0.95:
                    cell = (".", 250, False)
                else:
                    cell = None
                out[x, y] = cell
        # spurs running down from the ridge towards the tree, with a blue shadow behind them
        for k in range(self.cols // 21 + 1):
            x = 6 + k * 21 + hsh(k, 2) % 9
            if x >= self.cols:
                break
            side = 1 if x < cx else -1
            for i in range(1, 3 + hsh(x, 2) % 4):
                xx, yy = x + side * i, int(ridge[x]) + i
                if yy < self.gy - self.TH and 0 <= xx < self.cols and yy > ridge[xx]:
                    out[xx, yy] = ("\\" if side > 0 else "/", 252, False)
                    out[xx + side, yy] = (":", 67, False)
        self.mtn = [(x, y) + c for (x, y), c in out.items() if c and 0 <= x < self.cols]
        return self.mtn

    def ski(self, c, t, ground):
        """The way down: off the star, onto a mountain, down its face to the village."""
        (x, y), d, st = c.pos, c.dir, c.style
        if st == "para":                        # drifts down under a canopy, never touches snow
            x, y = x + d * 0.3 + 0.4 * math.sin(t * 1.5 + c.pid), y + 0.11
        elif c.act == "jump":
            c.vy += 0.03
            x, y = x + d * 0.9, y + c.vy
            if c.vy > 0 and y >= self.surf(x) - 2:
                c.act = "ski"
        elif c.act == "ski":                    # along the ridge, out towards the screen edge
            x += d * SKI_SPEED.get(st, 0.8)
            y = self.surf(x) - 2 - (st in ("ski", "board") and math.sin(x * 0.45) > 0.8)   # moguls
            if st == "tumble" and random.random() < 0.03:
                c.style = "ball"
                self.news = (f"{c.name} wipes out - yard sale!", c.col)
        elif st == "ball":                      # a growing snowball goes straight down
            x, y = x + d * 0.25, y + 0.4
        else:                                   # slalom between the screen edge and the tree
            y += 0.3 if st == "tuck" else 0.22
            edge = self.hw(min(max(int(y) - self.fy, 0), self.nrows - 1)) + 5
            lo, hi = (1, self.cx - edge) if x < self.cx else (self.cx + edge, self.cols - 4)
            x += d * 0.7
            if x <= lo or x >= hi:
                x, c.dir = min(max(x, lo), max(lo, hi)), 1 if x <= lo else -1
        if not 1 <= x <= self.cols - 5:
            x = min(max(x, 1), self.cols - 5)
            if c.act != "face":
                c.act, c.dir = "face", -d
        if c.act == "ski" and y >= ground - 1:
            c.act = "face"
        if y >= ground:                         # skiers glide home, the rest pick themselves up
            c.act = "glide" if c.style in SKI_SPEED and c.style != "tumble" else "land"
            y, c.next = ground, t + (3.0 if c.act == "glide" else 1.5) / self.speed
        c.pos = (x, y)

    def ski_pose(self, c, t, right):
        st, f = c.style, int(t * 8) % 4
        if st == "para":
            return ("/~~~\\", "\\   /", "  o  ")
        if st == "ball":
            big = (t - c.t_act) * self.speed > 1.2
            return ("/@O\\", "\\O@/") if big and f % 2 else ("/O@\\", "\\@O/") if big else \
                ("(@)",) if f % 2 else ("(O)",)
        if c.act == "jump":                     # tricks in the air
            if st == "sled":
                return (" o ", "\\_/")
            if st == "board":
                return ("_o_", "\\=/") if f % 2 else ("\\o/", "[=]")
            return {"flip": (("\\o/", "==="), ("o- ", "\\\\ "), ("===", "/o\\"), (" -o", " //")),
                    "heli": (("\\o/", "==="), ("\\o/", " / "), ("\\o/", " | "), ("\\o/", " \\ ")),
                    "spread": (("\\o/", "> <"),) * 4}.get(c.trick, (("\\o/", "==="),) * 4)[f]
        if st == "sled":
            return (" o  ", "[__/") if right else ("  o ", "\\__]")
        if st == "board":
            return ("\\o/", "\\__") if right else ("\\o/", "__/")
        if st == "tuck":
            return ("_o ", " \\_") if right else (" o_", "_/ ")
        return ("\\o ", " L_") if right else (" o/", "_J ")

    # -- one frame -------------------------------------------------------------
    def frame(self):
        try:
            cols, rows = os.get_terminal_size()
        except OSError:
            cols, rows = 100, 40
        if (cols, rows) != (self.cols, self.rows):
            sys.stdout.write("\x1b[2J")
            self.flakes = []
        g = self.render(cols, rows, time.time() - self.t0)
        out = ["\x1b[H"]
        for y, line in enumerate(g.lines()):
            out.append(f"\x1b[{y + 1};1H{line}")
        sys.stdout.write("".join(out))
        sys.stdout.flush()

    def render(self, cols, rows, t):
        self.geom(cols, rows)
        g = Grid(cols, rows)
        P, cx, fy = self.P, self.cx, self.fy
        nrows = P * LEVELS

        self.nrows = nrows
        for x, y, ch, fg, bold in self.mountain():
            g.put(x, y, ch, fg, None, bold)
        self.snow(g, t)
        self.roster()
        self.legend(g)

        # foliage: each tier widens downwards, then cuts back in under a roof
        hs = [round(self.hw(r)) for r in range(nrows)]
        spare = []
        for r, h in enumerate(hs):
            y = fy + r
            lft, rgt = cx - h, cx + h
            roof = hs[r + 1] if r + 1 < nrows and hs[r + 1] < h else None
            for x in range(lft + 1, rgt):
                v = hsh(x, r) / 65535
                ch, fg, bold = " ", None, False
                if v < 0.018 and x + 3 < rgt and r < nrows - 1:
                    spare.append((x, y, SPARE[hsh(x + 5, r) % len(SPARE)]))
                elif v < 0.7:
                    w = hsh(x + 31, r + 17)
                    ch = "^\"';:*^\"'"[w % 8]
                    fg = (22, 28, 34, 28)[(w >> 3) % 4]
                if r == nrows - 1:
                    ch, fg = "_", 34
                elif roof is not None and abs(x - cx) >= roof:
                    ch, fg, bold = "_", 40, True
                    if (x + r) % 2 == 0:        # fairy lights under the roof
                        ch, fg = "o", LIGHTS[(hsh(x, r) + int(t * 1.5)) % len(LIGHTS)]
                g.put(x, y, ch, fg, None, bold)
            g.put(lft, y, "/", 40, KEEP, True)
            g.put(rgt, y, "\\", 40, KEEP, True)
            if r > 0 and hs[r - 1] < h:   # shelf out from the row above
                for x in range(lft, cx - hs[r - 1]):
                    g.put(x, y - 1, "_", 40, None, True)
                for x in range(cx + hs[r - 1] + 1, rgt + 1):
                    g.put(x, y - 1, "_", 40, None, True)
        for x, y, sp in spare:
            g.sprite(x, y, sp, 245, False)

        # trunk + ground
        ty = fy + nrows
        for i in range(self.TH):
            for x in range(cx - 3, cx + 4):
                g.put(x, ty + i, "|" if x in (cx - 3, cx + 3) else "#", 94, None, True)
        self.village(g, t, ty + self.TH)

        self.star(g, t)
        holds, sprites = self.wall(t, nrows, ty)
        for x, r, s, col in holds:
            g.sprite(x - len(s) // 2, fy + r, s, col, True, False)
        for x, y, pose, col in sprites:
            for i, s in enumerate(pose):
                g.sprite(x - 1, y + i, s, lambda ch: 223 if ch == "o" else col)

        # status
        sy = ty + self.TH + 2
        g.text(cx, sy, self.news[0], self.news[1], True)
        g.text(cx, sy + 1, "   ".join(f"{s} {lab}" for s, _, lab in KINDS), 244)
        g.text(cx, sy + 2, "any key: quit" if self.anykey else "q: quit", 238)
        return g

    def village(self, g, t, gy):
        """Houses, flats, a chapel, pines and street lamps along the snowy ground."""
        for x in range(g.w):
            g.put(x, gy, "~", 255, None, True)
        x, i = 1, 0
        while x < g.w - 4:
            wall, roof, rows = BUILDINGS[hsh(i, 91) % len(BUILDINGS)]
            wd = len(rows[0])
            if x < self.cx + 6 and x + wd > self.cx - 5:      # keep the trunk clear
                x = self.cx + 6
                continue
            for j, row in enumerate(rows[-self.TH:]):
                y = gy - min(len(rows), self.TH) + j
                body = range(len(row) - len(row.lstrip()), len(row.rstrip()))
                for k, ch in enumerate(row):
                    if ch == "o":                # windows switch on and off now and then
                        lit = hsh(x + k, y + int(t / 4 + hsh(x + k, y) % 7)) % 4
                        col = 221 if lit or wd == 3 else 238
                    else:
                        col = 94 if ch == "n" else roof if "|" not in row else wall
                    if k in body:                 # solid: nothing shows through the walls
                        g.put(x + k, y, ch, col, None, ch == "o")
            x += wd + hsh(i, 17) % 3
            i += 1

    def star(self, g, t):
        cx, f = self.cx, int(t * 3) % 2
        for i in range(8):                      # sparkles
            a, b = hsh(i, int(t * 2.5)), hsh(i + 50, int(t * 2.5))
            g.put(cx - 14 + a % 29, b % (TOP + 3), "+." [i % 2], 229)
        pal = (226, 220, 231, 214)
        rc, sc = pal[int(t * 4) % 4], pal[(int(t * 4) + 2) % 4]
        lab = 231
        if t < self.flash[0]:                   # somebody just topped out
            rc = sc = lab = self.flash[1] if int(t * 8) % 2 else 231
        tip = "*  |  *" if f else ".  |  ."
        g.text(cx, TOP - 2, tip, sc, True)
        g.text(cx, TOP - 1, "\\ | /", rc, True)
        g.text(cx, TOP, "==--[ TOP ]--==" if f else "--==[ TOP ]==--", sc, True)
        g.text(cx, TOP + 1, "/ | \\", rc, True)
        g.text(cx, TOP + 2, tip.replace(".", "'"), sc, True)
        g.text(cx, TOP, "TOP", lab, True)

    def roster(self):
        """One climber per process: keep them until they exit, refill by CPU use."""
        w = self.watch
        if w is None or w.gen == self.gen:
            return
        self.gen, procs = w.gen, w.procs
        for s, c in enumerate(self.climbers):
            if c and c.pid not in procs:
                self.news = (f"{c.name} left the wall", c.col)
                self.climbers[s] = None
        if self.nclimb is None:                 # everyone climbs: drop gaps, grow to fit
            self.climbers = [c for c in self.climbers if c]
            self.climbers += [None] * (len(procs) - len(self.climbers))
        on = {c.pid for c in self.climbers if c}
        rest = sorted((p for p in procs if p not in on),
                      key=lambda p: (-procs[p][1][CPU], -procs[p][1][THR]))
        for s, c in enumerate(self.climbers):
            if c is None and rest:
                c = self.climbers[s] = Climber(rest.pop(0), ROUTES[self.joined % len(ROUTES)])
                self.joined += 1
            if c:
                c.name, c.res = procs[c.pid]
        self.busy = sorted((c for c in self.climbers if c), key=lambda c: -c.res[CPU])
        w.want = tuple(c.pid for c in self.busy[:32])   # open files: busiest only

    def legend(self, g):
        if not self.busy:
            return
        wd = max(0, self.cx - 12)               # keep clear of the star
        g.sprite(2, 1, f"  {'PROCESS':<12}  thr   mem  cpu kid  fds  hold"[:wd], 244, False, False)
        shown = self.busy[:self.nlegend]
        for i, c in enumerate(shown):
            thr, mem, cpu, kid, fds = c.res
            at = "TOP" if c.idx >= c.holds else f"{c.idx + 1:>2}/{c.holds:<2}" if c.pos else "rest"
            g.sprite(2, 2 + i, (f"@ {c.name:<12.12} {thr:>4} {mem:>4}M {cpu:>3.0f}% {kid:>3} {fds:>4}"
                                f"  {at:<5} " + "*" * min(c.sends, 6)).ljust(53)[:wd], c.col, True, False)
        if len(self.busy) > len(shown):
            g.sprite(2, 2 + len(shown), f"  ... and {len(self.busy) - len(shown)} more routes"[:wd],
                     244, False, False)

    def wall(self, t, nrows, ty):
        """Advance the climbers; return (holds, sprites) to draw."""
        rows_ = range(nrows - 3, 0, -1)         # rows a hold can sit on, bottom first
        ground = ty + self.TH - 2
        L = len(rows_)
        nc = len(self.climbers)
        holds, sprites = [], []
        # the wall has room for about one hold per four cells; routes share it by size
        want = {c: sum(c.natural()) for c in self.climbers if c}
        cells = 2 * sum(round(self.hw(r)) for r in range(nrows))
        share = min(1.0, cells / 4 / max(1, sum(want.values())))
        # with everyone on the wall only processes using the CPU climb, or figures would bury it
        active = None if self.nclimb is not None else \
            {c for c in self.busy[:max(8, cells // 70)] if c.res[CPU] > 0}
        for s, c in sorted(((s, c) for s, c in enumerate(self.climbers) if c),
                           key=lambda sc: sc[1].res[CPU]):     # busiest drawn on top
            col = c.col
            if self.nclimb is None:             # everyone: a lane that survives others leaving
                u0, s = -0.95 + 1.9 * hsh(c.pid & 0xFFFF, 3) / 65535, c.pid
            else:
                u0 = 0.0 if nc == 1 else -0.9 + 1.8 * s / (nc - 1)
            # more holds than rows -> traverses
            kinds = c.route(max(1, min(L * 5 // 2, round(want[c] * share))))
            n = c.holds = len(kinds)
            ph = hsh(c.pid & 0xFFFF, 11) / 65536        # so short routes use different rows
            route, prev, dup = [], None, 0
            for i, k in enumerate(kinds):
                r = rows_[int((i + ph) * L / n)]
                glyph = SHAPES[k][hsh(s + i, r) % 4]
                half = max(0.0, self.hw(r) - 2 - len(glyph) / 2)
                u = max(-1.0, min(1.0, u0 + 0.3 * math.sin(r * 0.9 + s * 2.1)))   # wander
                x = self.cx + u * half + (hsh(s * 7 + 1, r) / 65535 - 0.5) * 3
                dup = dup + 1 if r == prev else 0
                x += 6 * dup * (1 if (r + s) % 2 else -1)   # same row: traverse
                x = round(min(max(x, self.cx - half), self.cx + half))
                route.append((x, r))
                holds.append((x, r, glyph, col))
                prev = r
            if active is not None and c not in active:
                c.idx, c.pos, c.next, c.act = -1, None, None, "step"
                continue
            c.idx = min(c.idx, n)
            if c.next is None:
                c.next = t + random.uniform(0, 2)
            if c.pos is None:
                c.pos = (route[0][0], ground)

            if c.act == "fall":
                c.vy += 0.05
                c.pos = (c.pos[0], min(ground, c.pos[1] + c.vy))
                if c.pos[1] >= ground:
                    c.act, c.next = "land", t + 1.0 / self.speed
            elif c.act in ("jump", "ski", "face"):
                self.ski(c, t, ground)
            elif t >= c.next:
                self.decide(c, col, route, t)

            ta = (t - c.t_act) * self.speed
            blink = int(t * 3) % 2
            rate = 0.25
            if c.act == "fall":
                tgt = c.pos
                pose = ("\\o/", "/ \\") if int(t * 10) % 2 else ("/o\\", "\\ /")
            elif c.act in ("jump", "ski", "face"):
                tgt = c.pos
                pose = self.ski_pose(c, t, c.dir > 0)
                if c.act != "jump" and c.style in SKI_SPEED and blink:      # spray
                    sprites.append((round(c.pos[0]) - 2 * c.dir + 1, round(c.pos[1]) + 1, ("*",), 255))
            elif c.idx < 0 and c.act == "glide" and abs(route[0][0] - c.pos[0]) > 2:
                tgt, rate = (route[0][0], ground), 0.06         # ski back to the start
                pose = self.ski_pose(c, t, tgt[0] > c.pos[0])
            elif c.idx < 0:
                tgt = (route[0][0], ground)
                pose = ("   ", "_o_") if c.act == "land" else \
                    (" o ", "/|\\") if blink else (" o*", "/| ")      # chalking up
            elif c.idx >= n:
                tgt = (self.cx + (11 if c.pid % 2 else -11), TOP)
                pose = ("\\o/", "/ \\") if int(t * 4) % 2 else ("_o_", "/ \\")
            else:
                tgt = (route[c.idx][0], self.fy + route[c.idx][1] + 1)
                far = abs(tgt[0] - c.pos[0]) + abs(tgt[1] - c.pos[1]) > 0.8
                if c.act == "dyno" and ta < 0.4:            # load up, then launch
                    rate, pose = 0, (" o ", "<_>")
                elif c.act == "dyno" and far:
                    rate, pose = 0.45, ("\\o/", " | ")
                elif c.act == "roof":                       # feet cut loose
                    pose = ("\\o/", " | ") if blink else ("\\o/", "  \\")
                elif c.act == "rest":                       # shake out one arm
                    pose = ("\\o ", "/ \\") if blink else ("\\o'", "/ \\")
                elif c.act == "traverse":
                    pose = POSES[6 + (tgt[0] > c.pos[0])] if far else POSES[6 + blink]
                else:
                    pose = POSES[hsh(c.idx, c.pid & 0xFFFF) % len(POSES)]
            c.pos = tuple(b if abs(b - a) < 0.3 else a + (b - a) * rate for a, b in zip(c.pos, tgt))
            sprites.append((round(c.pos[0]), round(c.pos[1]), pose, col))
        return holds, sprites

    def decide(self, c, col, route, t):
        """Pick the climber's next move: step, traverse, roof, dyno, rest, top out or fall."""
        n = len(route)
        cpu = c.res[CPU]
        dur = min(6.0, max(0.3, 1.6 / (0.25 + cpu / 15)))    # idle processes barely move
        if c.idx >= n:                              # ski home after topping out
            c.idx, c.act, c.vy, c.dir = -1, "jump", -0.3, 1 if c.pid % 2 else -1
            c.style = random.choice(DESCENTS)
            c.trick = random.choice(("", "flip", "heli", "spread"))
        elif c.idx >= 0 and c.act != "rest" and random.random() < SLIP.get(c.act, 0.02):
            what = {"dyno": "missed the dyno", "roof": "peeled off the roof"}.get(c.act, "slipped")
            self.news = (f"{c.name} {what} at hold {c.idx + 1}/{n}", col)
            c.idx, c.act, c.vy = -1, "fall", 0.0
        elif c.idx >= 0 and random.random() < 0.12:
            c.act, dur = "rest", 1.2
        else:
            a = route[c.idx] if c.idx >= 0 else None
            skip = a is not None and c.idx + 2 < n and random.random() < 0.05 + cpu / 400
            c.idx += 2 if skip else 1
            if c.idx >= n:
                c.act, dur = "top", 2.5
                c.sends += 1
                self.news = (f"SEND! {c.name} topped out on {n} holds", col)
                self.flash = (t + 1.5, col)
            elif a is None:
                c.act = "step"
            else:
                b = route[c.idx]
                out = abs(b[0] - self.cx) - abs(a[0] - self.cx)
                if skip or abs(b[0] - a[0]) >= 14 or a[1] - b[1] >= 4 or random.random() < 0.06:
                    c.act, dur = "dyno", dur + 0.6
                    self.news = (f"DYNO! {c.name} " + ("skips a hold" if skip else "goes big"), col)
                elif b[1] // self.P < a[1] // self.P and out >= 2:
                    c.act, dur = "roof", dur + 0.4
                    self.news = (f"{c.name} cuts feet on the roof", col)
                else:
                    c.act = "traverse" if a[1] == b[1] else "step"
        c.t_act = t
        c.next = t + dur * random.uniform(0.8, 1.2) / self.speed

    def snow(self, g, t):
        want = g.w * g.h // 90
        rng = random
        while len(self.flakes) < want:
            self.flakes.append([rng.uniform(0, g.w), rng.uniform(0, g.h),
                                rng.uniform(0.04, 0.12), rng.uniform(0, 6.28)])
        for f in self.flakes:
            f[1] += f[2]
            f[0] += math.sin(t + f[3]) * 0.05
            if f[1] >= g.h:
                f[0], f[1] = rng.uniform(0, g.w), 0
            near = f[2] > 0.105
            g.put(int(f[0]) % max(1, g.w), int(f[1]), "*" if f[2] > 0.08 else ".",
                  231 if near else 250 if f[2] > 0.08 else 244, None, near)


def enable_vt():
    """Windows only: turn on ANSI escape handling in the console (Win10+)."""
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        for std in (-11, -12):                 # stdout, stderr
            h = k32.GetStdHandle(std)
            mode = ctypes.c_ulong()
            if k32.GetConsoleMode(h, ctypes.byref(mode)):
                k32.SetConsoleMode(h, mode.value | 0x0004 | 0x0001)
    except Exception:
        os.system("")                          # old trick that also enables VT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speed", type=float, default=1.0, help="climbing speed multiplier")
    ap.add_argument("--screensaver", action="store_true", help="quit on any key")
    ap.add_argument("--climbers", default="all",
                    help="how many processes climb: 'all' (default) or a number (busiest first)")
    args = ap.parse_args()

    nclimb = None if args.climbers == "all" else max(0, int(args.climbers))
    watch = ProcWatch() if nclimb != 0 else None
    if watch:
        watch.start()
    scene = Scene(args.speed, nclimb, watch)
    scene.anykey = args.screensaver

    fd = old = None
    if WIN:
        enable_vt()
        scene.keys = sys.stdin.isatty()
    elif sys.stdin.isatty():
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        if fd is not None:
            tty.setcbreak(fd)
            scene.fd = fd
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
        while True:
            scene.wait(60)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
        if old is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)


if __name__ == "__main__":
    main()
