#!/usr/bin/env python3
"""City Scroller: a screensaver that pans across isometric pixel-art renderings
of real cities built from OpenStreetMap data (see fetch_cities.py).

Works standalone (windowed / --fullscreen) or as an xfce4-screensaver /
xscreensaver hack (draws into $XSCREENSAVER_WINDOW).

    cityscroller.py                 windowed preview (N/Space = next city, Esc = quit)
    cityscroller.py --fullscreen [--scale=3]
    cityscroller.py --prerender     render & cache every city image, then exit
    cityscroller.py --snapshot OUT.png [CITY] [--full] [--sun=DEG]   render one view to a PNG
                    (--sun forces the sun elevation, e.g. --sun=-12 for night;
                     --season=spring|summer|autumn|winter|snow forces the season;
                     --hour=0..24 forces the local hour (traffic, lit windows);
                     --weather=rain|snow|clear forces the weather)
"""
import functools
import glob
import json
import math
import os
import random
import re
import sys
import time
import warnings

warnings.filterwarnings("ignore")
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

LOG = os.path.expanduser("~/.cache/city-scroller/saver.log")
os.makedirs(os.path.dirname(LOG), exist_ok=True)
_logf = open(LOG, "a", buffering=1)
sys.stderr = _logf
print(f"--- {time.ctime()} argv={sys.argv} XSCREENSAVER_WINDOW={os.environ.get('XSCREENSAVER_WINDOW')}",
      file=_logf)

_xwin = os.environ.get("XSCREENSAVER_WINDOW")
if _xwin and "--window" not in sys.argv:
    os.environ["SDL_WINDOWID"] = str(int(_xwin, 0))

import pygame  # noqa: E402

DATA_DIR = os.path.expanduser("~/.local/share/city-scroller/cities")
CACHE_DIR = os.path.expanduser("~/.cache/city-scroller")
RENDER_VERSION = 72

TW, TH = 32, 16          # tile diamond size in base pixels
HW, HH = TW // 2, TH // 2
TOP_MARGIN = 260         # room above the map for tall towers
EDGE = 10                # depth of the slab edge at the map border
WATER_Z = -3
BRIDGE_Z = 6

(GRASS, WATER, PARK, FOREST, ROAD, HIGHWAY, RAIL, RES, COM, IND, CIVIC,
 LU_RES, LU_COM, LU_IND, BEACH, PLAZA, PARKING, PITCH, POOL, PIER, CEMETERY,
 CONSTRUCTION, FARM) = range(23)
BUILDING = {RES, COM, IND, CIVIC}
ROADLIKE = {ROAD, HIGHWAY}
WATERY = {WATER}
BRIDGE_FLAG = 4
LANDMARK, STADIUM = 1, 2     # marks in the depth picture's green channel
DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))


# ---------------------------------------------------------------- colors ---
def shade(c, f):
    return tuple(max(0, min(255, int(v * f))) for v in c[:3])


def mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


GRASS_C = [(86, 140, 62), (80, 132, 58), (92, 146, 66)]
PARK_C = [(74, 150, 60), (68, 142, 56)]
LURES_C = (96, 142, 70)
DRY_C = {0: [(86, 140, 62)],       # untended ground in dry climates: parched grass, desert sand
         1: [(162, 154, 96), (156, 148, 90), (168, 160, 102)],
         2: [(206, 180, 132), (200, 174, 126), (211, 186, 139)]}
LUCOM_C = (150, 150, 140)
LUIND_C = (140, 124, 96)
DIRT = (118, 88, 58)
DIRT_D = (84, 62, 42)
WATER_C = (40, 92, 168)
MARSH_C = [(90, 120, 70), (84, 114, 68)]       # wet ground
WATER_L = (70, 128, 200)
SAND = (214, 196, 140)
ASPHALT = (74, 74, 78)
BAY_LINE = (200, 200, 190)          # between parking spaces
ASPHALT_HW = (64, 64, 70)
SIDEWALK = (172, 170, 162)
PLAZA_C = (184, 176, 160)
GRAVEL = (128, 112, 96)

RES_WALLS = [(232, 222, 196), (214, 200, 170), (236, 236, 228), (200, 176, 140),
             (226, 210, 170), (190, 200, 210)]
RES_ROOFS = [(168, 64, 48), (140, 52, 40), (96, 84, 80), (120, 70, 50), (80, 96, 120),
             (150, 90, 60)]
BRICK = [(160, 82, 62), (178, 104, 76), (140, 76, 64), (196, 150, 112), (150, 136, 120)]
STONE = [(222, 216, 200), (206, 196, 176), (232, 228, 220), (214, 190, 150), (200, 170, 130)]
COM_WALLS = [(112, 148, 182), (88, 124, 160), (150, 160, 170), (120, 160, 160),
             (176, 168, 150), (96, 110, 130), (190, 186, 176), (70, 96, 120)]
EARTH_WALLS = [(206, 180, 140), (190, 160, 122), (214, 198, 164), (178, 150, 116), (222, 212, 188)]
STORE_WALLS = [(206, 198, 180), (190, 178, 158), (214, 210, 200), (184, 182, 176), (196, 168, 140)]
IND_WALLS = [(176, 160, 128), (150, 144, 136), (168, 150, 110), (130, 130, 124),
             (180, 120, 90)]
CIVIC_ROOFS = [(96, 160, 140), (90, 140, 128), (150, 60, 50), (110, 110, 120)]
AWNINGS = [(200, 50, 50), (40, 110, 60), (40, 70, 140), (220, 170, 40), (120, 40, 90)]
CAR_COLORS = [(220, 40, 40), (240, 240, 240), (40, 80, 200), (240, 200, 40),
              (30, 30, 30), (60, 160, 80), (200, 200, 210)]


# ------------------------------------------------------------- projection ---
class Proj:
    def __init__(self, n):
        self.n = n
        self.ox = n * HW
        self.oy = TOP_MARGIN

    def __call__(self, gx, gy, z=0.0):
        return (self.ox + (gx - gy) * HW, self.oy + (gx + gy) * HH - z)

    def size(self):
        return (self.n * TW, self.oy + self.n * TH + EDGE + 2)


ROAD_W = {1: 0.24, 2: 0.32, 3: 0.44}
MID_GAP = 0.07       # on two-way roads, lanes start this far from the center line (tiles),
                     # so a car (3 px wide) doesn't sit on it


def two_way_dividers(w, per):
    """Offsets of the white lines between lanes going one way on a two-way road."""
    return [MID_GAP + (w - MID_GAP) * j / per for j in range(1, per)]


def two_way_lane_centers(w, per):
    """Offsets of the middle of each lane going one way, curb lane first."""
    return tuple(MID_GAP + (w - MID_GAP) * (j + 0.5) / per for j in reversed(range(per)))
CIRC = [(math.cos(i * math.pi / 6), math.sin(i * math.pi / 6)) for i in range(12)]


def clip_polyline(pts, n, m=0.35):
    """Clip a polyline to the map square [m, n-m]."""
    return clip_box(pts, m, m, n - m, n - m)


def clip_box(pts, bx0, by0, bx1, by1):
    """Clip a polyline to a box (Liang-Barsky per segment); returns pieces."""
    out, cur = [], []
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        t0, t1 = 0.0, 1.0
        dx, dy = x1 - x0, y1 - y0
        ok = True
        for pp, q in ((-dx, x0 - bx0), (dx, bx1 - x0), (-dy, y0 - by0), (dy, by1 - y0)):
            if pp == 0:
                if q < 0:
                    ok = False
                    break
            else:
                r = q / pp
                if pp < 0:
                    t0 = max(t0, r)
                else:
                    t1 = min(t1, r)
        if not ok or t0 > t1:
            if len(cur) > 1:
                out.append(cur)
            cur = []
            continue
        a = (x0 + dx * t0, y0 + dy * t0)
        b = (x0 + dx * t1, y0 + dy * t1)
        a = (x0, y0) if t0 == 0 else a
        b = (x1, y1) if t1 == 1 else b
        if not cur:
            cur = [a, b]
        elif cur[-1] == a:
            cur.append(b)
        else:
            if len(cur) > 1:
                out.append(cur)
            cur = [a, b]
    if len(cur) > 1:
        out.append(cur)
    return [[tuple(q) for q in c] for c in out]


def seg_dist(x, y, a, b):
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    L2 = dx * dx + dy * dy
    t = 0 if L2 < 1e-12 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L2))
    return math.hypot(x - ax - dx * t, y - ay - dy * t)


def tunnel_mouths(data):
    """The tunnel mouths, side-by-side ones (parallel tracks, twin road tubes) merged
    into one wide portal: [ex, ey, dx, dy, kind, rc, half width, length of the cutting,
    the ends of the lines that go in].  Road cuttings are kept clear of the surface
    lanes beside them and of junctions, so that no other traffic drives over them."""
    if "_mouths" in data:
        return data["_mouths"]
    key = lambda q: (round(q[0], 2), round(q[1], 2))
    recs = data.get("portals", ())
    ends = {key(r) for r in recs if r[4] == "road"}
    roads = data.get("roads") or []
    layers = data.get("road_layer") or [0] * len(roads)
    links = {}
    for _rc, pts in roads:
        for a, b in zip(pts, pts[1:]):
            links.setdefault(key(a), []).append(key(b))
            links.setdefault(key(b), []).append(key(a))
    way_in, spots = {}, {}
    for e in ends:                       # each way in, back to where it leaves other streets
        path, prev, at, far = [e], None, e, 0.0
        while far < 1.4:
            on = [q for q in links.get(at, ()) if q != prev]
            if len(on) != 1:
                break
            prev, at = at, on[0]
            far += math.dist(prev, at)
            path.append(at)
        way_in[e] = (far, set(zip(path, path[1:])) | set(zip(path[1:], path)))
    own = set().union(*(w[1] for w in way_in.values())) if way_in else set()
    near = {(int(e[0]) + i, int(e[1]) + j) for e in ends for i in range(-3, 4) for j in range(-3, 4)}
    for (_rc, pts), l in zip(roads, layers):
        if l:
            continue                     # on a bridge above
        for a, b in zip(pts, pts[1:]):
            if (key(a), key(b)) in own:
                continue
            m = max(1, int(math.dist(a, b) / 0.1))
            for j in range(m + 1):
                x, y = a[0] + (b[0] - a[0]) * j / m, a[1] + (b[1] - a[1]) * j / m
                if (int(x), int(y)) in near:
                    spots.setdefault((int(x), int(y)), []).append((x, y))

    def others(ex, ey, dx, dy, length, side):
        """Surface traffic round a mouth, as (along, across)."""
        out = []
        for tx in range(int(ex) - 2, int(ex) + 3):
            for ty in range(int(ey) - 2, int(ey) + 3):
                for x, y in spots.get((tx, ty), ()):
                    al, ac = (x - ex) * dx + (y - ey) * dy, -(x - ex) * dy + (y - ey) * dx
                    if -length < al < 0.15 and abs(ac) < side:
                        out.append((al, ac))
        return out
    CORE, CAR = 0.2, 0.16                # least half width; half a car and its sway
    groups = []
    for rec in recs:
        ex, ey, dx, dy, k, rc = rec
        road = k == "road"
        w = (ROAD_W[rc] + 0.05) if road else 0.2
        L = 1.3
        if road:
            L = max(0.5, min(L, way_in[key(rec)][0]))
            for al, ac in others(ex, ey, dx, dy, L, CORE + CAR):
                if al < -0.5:
                    L = min(L, -al)
        for g in groups:
            if g["k"] != k or g["dx"] * dx + g["dy"] * dy < 0.85:
                continue
            cx, cy = g["sx"] / g["n"], g["sy"] / g["n"]
            along = (ex - cx) * dx + (ey - cy) * dy
            across = -(ex - cx) * dy + (ey - cy) * dx
            if abs(along) >= 0.8 or abs(across) >= g["hw"] + w + 0.5:
                continue
            lo, hi = min(0, across), max(0, across)
            if road and any(lo < ac < hi for _al, ac in others(cx, cy, dx, dy, 0.8, 3)):
                continue                 # a surface lane runs between the two
            g["pts"].append((ex, ey, w))
            g["sx"] += ex; g["sy"] += ey; g["n"] += 1
            g["rc"] = max(g["rc"], rc)
            g["L"] = min(g["L"], L)
            cx, cy = g["sx"] / g["n"], g["sy"] / g["n"]
            g["hw"] = max(abs(-(px - cx) * g["dy"] + (py - cy) * g["dx"]) + pw for px, py, pw in g["pts"])
            break
        else:
            groups.append({"k": k, "dx": dx, "dy": dy, "rc": rc, "pts": [(ex, ey, w)],
                           "sx": ex, "sy": ey, "n": 1, "hw": w, "L": L})
    out = []
    for g in groups:
        ex, ey, dx, dy, hw = g["sx"] / g["n"], g["sy"] / g["n"], g["dx"], g["dy"], g["hw"]
        if g["k"] == "road":
            acs = [-(px - ex) * dy + (py - ey) * dx for px, py, _w in g["pts"]]
            lo, hi = min(acs) - CORE, max(acs) + CORE       # what the tunnel lanes need
            left, right = -hw, hw
            for _al, ac in others(ex, ey, dx, dy, g["L"], hw + CAR):
                if ac > (lo + hi) / 2:
                    right = max(hi, min(right, ac - CAR))
                else:
                    left = min(lo, max(left, ac + CAR))
            mid = (left + right) / 2
            ex, ey, hw = ex - dy * mid, ey + dx * mid, (right - left) / 2
        out.append([ex, ey, dx, dy, g["k"], g["rc"], hw, g["L"], [key(q) for q in g["pts"]]])
    data["_mouths"] = out
    return out


def junctions(road_lines):
    """Vertices where three or more street ends meet -> (degree, max half-width, max class)."""
    deg = {}
    for rc, pts in road_lines:
        for i, q in enumerate(pts):
            d = deg.setdefault(tuple(q), [0, 0.0, 0])
            d[0] += 1 if i in (0, len(pts) - 1) else 2
            d[1] = max(d[1], ROAD_W[rc])
            d[2] = max(d[2], rc)
    return {k: tuple(v) for k, v in deg.items() if v[0] >= 3}


OVER_H = 7            # px a road rises to pass over another road or railway
OVER_SLOPE = 2.4      # px per tile on the approaches
RAIL_SLOPE = 1.0      # (railways climb more gently)
RAIL_W = 0.2          # half width of a raised railway's deck (tiles)


def segs_cross(a, b, c, d):
    side = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


class Overpasses:
    """Heights of roads and railways that cross over other roads or railways.

    Groups of connected road bridges that cross something lower are lifted; the
    streets leading to them ramp down to the ground.  (Bridges over water are drawn
    separately, at street level, and are left alone here.)
    prof: {(a, b): [(t, z), ...]} height along each raised segment, both ways round
    pieces: {(tile x, y): [piece, ...]} short raised stretches, for drawing / hiding"""

    def __init__(self, data):
        self.prof, self.pieces, self.zn = {}, {}, {}
        self.rail_prof, self.decks = {}, {}              # the same for raised railways
        self.lift_roads(data)
        self.flat_bridges(data)

    def flat_bridges(self, data):
        """Road bridges over a railway that could not be raised (they go on over water,
        say) are drawn flat across the tracks: trains must still pass underneath."""
        n = data["grid"]
        key = lambda q: (round(q[0], 2), round(q[1], 2))
        self.flat_at, self.rail_level = {}, {}
        rails = data.get("rails") or []
        lower = {}
        for pts, l in zip(rails, data.get("rail_layer") or [0] * len(rails)):
            for pc in clip_polyline(pts, n):
                pc = [key(q) for q in pc]
                for a, b in zip(pc, pc[1:]):
                    self.rail_level[(a, b)] = self.rail_level[(b, a)] = l
                    for x in range(int(min(a[0], b[0])), int(max(a[0], b[0])) + 1):
                        for y in range(int(min(a[1], b[1])), int(max(a[1], b[1])) + 1):
                            lower.setdefault((x, y), []).append((a, b, l))
        if not lower:
            return
        roads = data.get("roads") or []
        for (rc, pts), l in zip(roads, data.get("road_layer") or [0] * len(roads)):
            if not l:
                continue
            for pc in clip_polyline(pts, n):
                pc = [key(q) for q in pc]
                for a, b in zip(pc, pc[1:]):
                    if (a, b) in self.prof:
                        continue
                    cells = [(x, y) for x in range(int(min(a[0], b[0])) - 1, int(max(a[0], b[0])) + 2)
                             for y in range(int(min(a[1], b[1])) - 1, int(max(a[1], b[1])) + 2)]
                    w = ROAD_W[rc] + 0.12
                    if any(k < l and min(seg_dist(*c, a, b), seg_dist(*d, a, b), seg_dist(*a, c, d),
                                         seg_dist(*b, c, d)) < w or k < l and segs_cross(a, b, c, d)
                           for q in cells for c, d, k in lower.get(q, ())):
                        for q in cells:
                            self.flat_at.setdefault(q, []).append((a, b, w, l))

    def under_flat(self, gx, gy, a, b):
        """Is a train here, on the track from a to b, beneath a bridge drawn flat?"""
        near = self.flat_at.get((int(gx), int(gy)))
        if not near:
            return False
        l = self.rail_level.get((a, b), 0)
        return any(l < k and seg_dist(gx, gy, c, d) < w for c, d, w, k in near)

    def lift_roads(self, data):
        import heapq
        dist2 = lambda x, y, a, b: seg_dist(x, y, a[:2], b[:2])
        n = data["grid"]
        tiles, aux = data["tiles"], data.get("aux")
        key = lambda q: (round(q[0], 2), round(q[1], 2))
        roads = data.get("roads") or []
        layers = data.get("road_layer") or [0] * len(roads)
        metas = data.get("road_meta") or [[0, 0]] * len(roads)
        rails = data.get("rails") or []
        rlayers = data.get("rail_layer") or [0] * len(rails)
        if not any(layers) and not any(rlayers):
            return
        lines = []                                        # (rc, pts, layer, meta)
        for (rc, pts), l, m in zip(roads, layers, metas):
            for pc in clip_polyline(pts, n):
                lines.append((rc, [key(q) for q in pc], l, m))
        # railways too, as class 0.  Their points carry a third figure, so that a level
        # crossing doesn't join the two networks
        trams = data.get("rail_tram") or [0] * len(rails)
        for pts, l, tram in zip(rails, rlayers, trams):
            for pc in clip_polyline(pts, n):
                lines.append((0, [key(q) + (0,) for q in pc], l, (0, tram)))
        width = dict(ROAD_W)
        width[0] = RAIL_W
        segs, grid = [], {}                               # (a, b, half width, layer, line no.)
        for i, (rc, pts, l, _m) in enumerate(lines):
            for a, b in zip(pts, pts[1:]):
                segs.append((a, b, width[rc], l, i))

        def cells(a, b):
            return [(x, y) for x in range(int(min(a[0], b[0])), int(max(a[0], b[0])) + 1)
                    for y in range(int(min(a[1], b[1])), int(max(a[1], b[1])) + 1)]
        for k, sg in enumerate(segs):
            for c in cells(sg[0], sg[1]):
                grid.setdefault(c, []).append(k)
        # what does each bridge line cross?
        crossed = {}                                      # line -> [lower segment numbers]
        beneath = {}                                      # segment -> [how far along it is crossed above]
        for k, (a, b, _w, l, i) in enumerate(segs):
            if not l:
                continue
            seen = set()
            for c in cells(a, b):
                for j in grid[c]:
                    if j in seen or segs[j][3] >= l:
                        continue
                    seen.add(j)
                    c_, d_ = segs[j][:2]
                    if {a, b} & {c_, d_}:
                        continue
                    rx, ry, sx, sy = b[0] - a[0], b[1] - a[1], d_[0] - c_[0], d_[1] - c_[1]
                    den = rx * sy - ry * sx
                    if abs(den) < 1e-9:
                        continue
                    t = ((c_[0] - a[0]) * sy - (c_[1] - a[1]) * sx) / den
                    u = ((c_[0] - a[0]) * ry - (c_[1] - a[1]) * rx) / den
                    if 0 <= t <= 1 and 0 <= u <= 1:
                        crossed.setdefault(i, []).append(j)
                        beneath.setdefault(j, []).append(u)
        # connected bridge lines rise together
        parent = {i: i for i, ln in enumerate(lines) if ln[2]}

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        at = {}
        for i in parent:
            for q in lines[i][1]:
                if q in at:
                    parent[find(i)] = find(at[q])
                at[q] = i
        groups = {}
        for i in parent:
            groups.setdefault(find(i), []).append(i)

        def wet(q):
            x, y = min(n - 1, int(q[0])), min(n - 1, int(q[1]))
            return tiles[y][x] == WATER or (tiles[y][x] == ROAD and aux and aux[y][x] & BRIDGE_FLAG)

        def along(a, b, step=0.3):
            k = max(1, int(math.ceil(math.hypot(b[0] - a[0], b[1] - a[1]) / step)))
            return [(a[0] + (b[0] - a[0]) * j / k, a[1] + (b[1] - a[1]) * j / k) for j in range(k + 1)]

        def on_road_deck(i):
            """Does this track share a bridge with a road (trams over a river)?"""
            mids = [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(lines[i][1], lines[i][1][1:])]
            return sum(any(lines[segs[j][4]][0] and segs[j][3] == lines[i][2] and
                           dist2(*q, segs[j][0], segs[j][1]) < segs[j][2]
                           for j in grid.get((int(q[0]), int(q[1])), ())) for q in mids) * 2 >= len(mids)
        level = {}
        for g, members in sorted(groups.items(), key=lambda kv: max(lines[i][2] for i in kv[1])):
            low = [j for i in members for j in crossed.get(i, ())]
            if not low:
                continue
            if lines[g][0] == 0:                          # (a railway can stay up over water)
                if any(on_road_deck(i) for i in members):
                    continue
            elif any(wet(q) for i in members for a, b in zip(lines[i][1], lines[i][1][1:])
                     for q in along(a, b)):
                continue
            below = max((level.get(find(segs[j][4]), 0) for j in low
                         if segs[j][4] in parent and find(segs[j][4]) != g), default=0)
            level[g] = min(2 if lines[g][0] else 3, 1 + below)
        # node heights: full height on the bridges, ramping down along the streets
        adj = {}
        for i, (rc, pts, l, _m) in enumerate(lines):
            fall = RAIL_SLOPE if rc == 0 and not _m[1] else OVER_SLOPE
            for a, b in zip(pts, pts[1:]):
                L = math.hypot(b[0] - a[0], b[1] - a[1])
                adj.setdefault(a, []).append((b, L, fall))
                adj.setdefault(b, []).append((a, L, fall))
        while True:
            zn, src, heap = {}, {}, []
            for g, lv in level.items():
                for i in groups[g]:
                    for q in lines[i][1]:
                        if zn.get(q, 0) < lv * OVER_H:
                            zn[q], src[q] = lv * OVER_H, g
            heap = [(-z, q) for q, z in zn.items()]
            heapq.heapify(heap)
            bad = set()
            while heap:
                z, q = heapq.heappop(heap)
                z = -z
                if z < zn.get(q, 0):
                    continue
                for o, L, fall in adj.get(q, ()):
                    reach = min(1.0, z / fall / (L or 1e-6))
                    e = (q[0] + (o[0] - q[0]) * reach, q[1] + (o[1] - q[1]) * reach)
                    if len(q) == 2 and any(wet(v) for v in along(q, e)):
                        bad.add(src[q])        # no room to come down before a water bridge
                    z2 = z - L * fall
                    if z2 > 0.01 and z2 > zn.get(o, 0):
                        zn[o], src[o] = z2, src[q]
                        heapq.heappush(heap, (-z2, o))
            if not bad:
                break
            for g in bad:
                level.pop(g, None)
        self.zn = zn
        # an approach has to be down again where the track itself goes under something
        # or into a tunnel: the greatest height allowed at each point
        STEEP = 4.0
        mouths = [m for m in tunnel_mouths(data) if m[4] == "rail"]
        caps, cap = {}, {}
        for k, (a, b, _w, l, i) in enumerate(segs):
            if lines[i][0] or zn.get(a, 0) <= 0 and zn.get(b, 0) <= 0:
                continue
            L = math.dist(a[:2], b[:2])
            lows = [] if l and find(i) in level else [u * L for u in beneath.get(k, ())]
            for m in mouths:
                if dist2(m[0], m[1], a, b) < 0.3:
                    lows.append(max(0.0, min(L, ((m[0] - a[0]) * (b[0] - a[0]) + (m[1] - a[1]) * (b[1] - a[1])) / (L or 1))))
            if lows:
                caps[(a, b)] = lows
                cap[a] = min(cap.get(a, 99), STEEP * min(lows))
                cap[b] = min(cap.get(b, 99), STEEP * (L - max(lows)))
        heap = [(z, q) for q, z in cap.items()]
        heapq.heapify(heap)
        while heap:
            z, q = heapq.heappop(heap)
            if z > cap[q]:
                continue
            for o, L, _fall in adj.get(q, ()):
                if z + STEEP * L < min(cap.get(o, 99), 3 * OVER_H):
                    cap[o] = z + STEEP * L
                    heapq.heappush(heap, (cap[o], o))
        # edge directions at shared points, so neighboring pieces join without gaps
        dirs, style = {}, {}
        for i, (rc, pts, l, (ow, lanes)) in enumerate(lines):
            lifted = l and find(i) in level
            top = level[find(i)] * OVER_H if lifted else 0
            fall = RAIL_SLOPE if rc == 0 and not lanes else OVER_SLOPE
            if rc == 0 and lifted:
                g = find(i)
                if g not in style:         # over streets for much of its way: a steel frame
                    pts_ = [q for m in groups[g] for a, b in zip(lines[m][1], lines[m][1][1:]) for q in along(a, b, 0.5)]
                    over = sum(tiles[min(n - 1, int(q[1]))][min(n - 1, int(q[0]))] in (ROAD, HIGHWAY) for q in pts_)
                    style[g] = over > 0.35 * len(pts_)
            dist = 0.0
            for a, b in zip(pts, pts[1:]):
                L = math.hypot(b[0] - a[0], b[1] - a[1])
                za, zb = zn.get(a, 0), zn.get(b, 0)
                if L < 1e-6 or (za <= 0 and zb <= 0):
                    dist += L
                    continue
                k = max(1, int(math.ceil(L / 0.2)))
                prof = []
                for j in range(k + 1):
                    t = j / k
                    z = top if lifted else max(0.0, za - t * L * fall, zb - (1 - t) * L * fall)
                    if rc == 0:
                        z = min([z, cap.get(a, 99) + STEEP * t * L, cap.get(b, 99) + STEEP * (1 - t) * L] +
                                [STEEP * abs(t * L - v) for v in caps.get((a, b), ())])
                    prof.append((t, z))
                into = self.prof if rc else self.rail_prof
                into[(a[:2], b[:2])] = prof
                into[(b[:2], a[:2])] = [(1 - t, z) for t, z in reversed(prof)]
                low = [segs[j] for j in crossed.get(i, ())] if lifted else []
                if rc == 0 and not lifted:          # an embankment, open where a street goes through
                    low = [segs[j] for j in {j for c in cells(a, b) for j in grid[c]}
                           if lines[segs[j][4]][0] and segs_cross(a, b, segs[j][0], segs[j][1])]
                d = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
                for (t0, z0), (t1, z1) in zip(prof, prof[1:]):
                    if z0 <= 0 and z1 <= 0:
                        continue
                    q0 = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0)
                    q1 = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
                    mid = ((q0[0] + q1[0]) / 2, (q0[1] + q1[1]) / 2)
                    piece = {"a": q0, "b": q1, "za": z0, "zb": z1, "rc": rc, "d": d,
                             "dist": dist + t0 * L, "ow": ow, "lanes": lanes, "top": top, "line": i,
                             "span": any(dist2(mid[0], mid[1], s_[0], s_[1]) < s_[2] + 0.3 for s_ in low)}
                    if rc == 0:
                        piece["steel"] = lifted and style[find(i)]
                    for e in (q0, q1):
                        dirs.setdefault((key(e), rc > 0), []).append(d)
                    (self.pieces if rc else self.decks).setdefault((int(mid[0]), int(mid[1])), []).append(piece)
                dist += L
        for ps in (*self.pieces.values(), *self.decks.values()):
            for pc in ps:
                for e, nm in (("a", "na"), ("b", "nb")):
                    ds = dirs[(key(pc[e]), pc["rc"] > 0)]
                    d = pc["d"]
                    sx = sum(v[0] if v[0] * d[0] + v[1] * d[1] > 0 else -v[0] for v in ds)
                    sy = sum(v[1] if v[0] * d[0] + v[1] * d[1] > 0 else -v[1] for v in ds)
                    L = math.hypot(sx, sy)
                    m = (sx / L, sy / L) if len(ds) == 2 and L > 1e-6 else d
                    c = max(0.6, m[0] * d[0] + m[1] * d[1])
                    pc[nm] = (-m[1] / c, m[0] / c)          # mitred sideways direction
            ps.sort(key=lambda pc: (max(pc["za"], pc["zb"]), pc["a"][0] + pc["a"][1]))

    def z(self, a, b, f, rail=False):
        """Height at fraction f of the way from a to b (0 when on the ground)."""
        prof = (self.rail_prof if rail else self.prof).get((a, b))
        if not prof:
            return 0.0
        i = min(len(prof) - 2, max(0, int(f * (len(prof) - 1))))
        (t0, z0), (t1, z1) = prof[i], prof[i + 1]
        return z0 + (z1 - z0) * min(1.0, max(0.0, (f - t0) / ((t1 - t0) or 1)))

    def hides(self, gx, gy, z):
        """Is something at height z here covered by a higher deck (on screen)?"""
        if not self.pieces and not self.decks:
            return False
        for x in (int(gx), int(gx) + 1, int(gx) - 1):
            for y in (int(gy), int(gy) + 1, int(gy) - 1):
                for pc in (*self.pieces.get((x, y), ()), *self.decks.get((x, y), ())):
                    zt = max(pc["za"], pc["zb"])
                    if zt < z + 4:
                        continue
                    w = ROAD_W[pc["rc"]] + 0.12 if pc["rc"] else RAIL_W + 0.02
                    # a deck h px up covers ground up to h/16 tile further back
                    for k in (0.0, 0.5, 1.0):
                        o = (zt - z) / 16 * k
                        if seg_dist(gx + o, gy + o, pc["a"], pc["b"]) < w:
                            return True
        return False


def level_px(lv):
    lv = max(1.0, float(lv))
    if lv <= 15:
        return 4 + lv * 3.0
    return 49 + (lv - 15) * 1.7 if lv < 80 else min(230, 159 + (lv - 80) * 0.8)


PASTURE = 5                 # kind of FARM tile (aux // 256) with cattle on it
# kind of FOREST tile (aux): as mapped, or 0 when the map doesn't say
WOOD_CONIFER, WOOD_LEAFY, WOOD_MIXED, WOOD_MARSH, WOOD_SWAMP = range(1, 6)


def box_sum(a, r):
    """Sum of a over the (2r+1)-square around each cell."""
    import numpy as np
    n, m = a.shape
    c = np.pad(a.astype(np.float64), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    y0, y1 = np.clip(np.arange(n) - r, 0, n), np.clip(np.arange(n) + r + 1, 0, n)
    x0, x1 = np.clip(np.arange(m) - r, 0, m), np.clip(np.arange(m) + r + 1, 0, m)
    return c[y1][:, x1] - c[y0][:, x1] - c[y1][:, x0] + c[y0][:, x0]


def floor_map(data):
    """Floors on each building tile.  Most buildings have no height on the map: those
    count like their neighbors with one, else like a typical building of their kind."""
    import numpy as np
    t = np.asarray(data["tiles"])
    h = np.asarray(data["heights"], dtype=np.float64)
    built = np.isin(t, list(BUILDING))
    known = built & (h > 0)
    k = box_sum(known, 8)
    near = box_sum(np.where(known, h, 0), 8) / np.maximum(k, 1)
    packed = box_sum(built, 3) > 24
    typical = np.select([t == RES, t == COM, t == IND], [np.where(packed, 4.5, 2.2), 4.5, 2.0], 3.0)
    return np.where(known, h, np.where(built, np.where((k >= 10) & (t != IND), near, typical), 0))


def beach_busy(data):
    """How popular each beach tile is, 0..1: by the amount of building (and parking)
    within a few hundred meters.  Dunes, golf bunkers and lone shores come out at 0."""
    import numpy as np
    t = np.asarray(data["tiles"])
    aux = np.asarray(data.get("aux") or np.zeros_like(t))
    near = box_sum(floor_map(data), 18) + 2.0 * box_sum(t == PARKING, 18)
    wet = box_sum(t == WATER, 8) > 12
    busy = np.clip((near - 60) / 1700, 0, 1) ** 0.7
    return np.where((t == BEACH) & (aux == 0) & wet, busy, 0.0)


def built_up(data):
    """0 (open country) .. 1 (dense city) for each tile: floors of building within 160 m."""
    import numpy as np
    return np.clip(box_sum(floor_map(data), 8) / 450, 0, 1) ** 0.8


# cars per tile length on (small, main, trunk) roads: through traffic, and more where it's built up
TRAFFIC = {1: (0.006, 0.2), 2: (0.035, 0.36), 3: (0.16, 0.36)}
MAX_CARS = 1800


def parking_use(data):
    """For each parking tile: (lot number, cars wanted per space by shops and offices,
    by homes, by industry, by a beach, customers per space of big stores)."""
    import numpy as np
    t, h = np.asarray(data["tiles"]), floor_map(data)
    # big low stores draw far more cars than their floor space would as offices
    trade = np.zeros(t.shape)
    recs, bids = data.get("buildings") or [], data.get("bids")
    if bids and any(b and b.get("shop") for b in recs):
        kind = np.array([b.get("shop", 0) if b and b["lv"] <= 3 else 0 for b in recs])
        bids = np.asarray(bids)
        size = np.bincount(bids.ravel(), minlength=len(recs))
        kind[size[:len(recs)] < 4] = 0                  # (corner shops: people walk)
        trade = np.array((0, 10.0, 18.0))[kind[bids]] * np.isin(t, list(BUILDING))
        h = np.where(trade > 0, 0, h)
    lots = t == PARKING
    supply = np.maximum(box_sum(lots, 8) * 12, 12)
    want = [box_sum(np.where(np.isin(t, kinds), h, 0), 8) * k / supply
            for kinds, k in (((COM, CIVIC), 5.0), ((RES,), 2.0), ((IND,), 2.5))]
    want.append(box_sum(beach_busy(data), 10) * 3.0 / supply)
    want.append(box_sum(trade, 8) / supply)
    ids, todo, out = {}, {(int(x), int(y)) for y, x in np.argwhere(lots)}, []
    while todo:
        body, stack = [], [todo.pop()]
        while stack:
            x, y = stack.pop()
            body.append((x, y))
            for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if q in todo:
                    todo.remove(q)
                    stack.append(q)
        for q in body:
            ids[q] = len(out)
        out.append([round(float(sum(w[y, x] for x, y in body)) / len(body), 3) for w in want])
    return ids, out


# --------------------------------------------------------------- renderer ---
class CityRenderer:
    def __init__(self, data):
        self.name = data["name"]
        self.n = data["grid"]
        self.t = data["tiles"]
        self.aux = data.get("aux") or [[0] * self.n for _ in range(self.n)]
        self.h = data["heights"]
        self.bids = data.get("bids")
        self.brecs = data.get("buildings")
        self.objects = data.get("objects", [])
        self.p = Proj(self.n)
        self.rng = random.Random(self.name)
        self.data = data
        self.fields = data.get("fields")      # None: older data, markings follow the tiles
        self.marked = []                       # fields drawn, for keeping trees off them
        # road ends where a car ferry leaves: drawn as slips, not rounded dead ends
        fends = [tuple(f[k]) for f in data.get("ferries") or () for k in (0, -1)]
        # ... or where a dead end stops on a deck over open water
        self.slips = {}
        key = lambda q: (round(q[0], 2), round(q[1], 2))
        uses = {}
        for rc, pts in data.get("roads") or ():
            for q in pts:
                uses[key(q)] = uses.get(key(q), 0) + 1
        n, tiles, aux = self.n, self.t, self.aux
        for rc, pts in data.get("roads") or ():
            for k, j in ((0, 1), (-1, -2)):
                q = pts[k]
                if len(pts) < 2:
                    continue
                slip = any(math.hypot(q[0] - fx, q[1] - fy) < 0.8 for fx, fy in fends)
                if not slip and uses.get(key(q)) == 1:
                    x, y = int(q[0]), int(q[1])
                    dx, dy = q[0] - pts[j][0], q[1] - pts[j][1]
                    L = math.hypot(dx, dy) or 1
                    ax, ay = int(q[0] + dx / L * 2), int(q[1] + dy / L * 2)
                    open_water = sum(tiles[j][i] == WATER for j in range(ay - 2, ay + 3)
                                     for i in range(ax - 2, ax + 3) if 0 <= i < n and 0 <= j < n)
                    slip = 0 <= x < n and 0 <= y < n and tiles[y][x] == ROAD and \
                        aux[y][x] & BRIDGE_FLAG and open_water >= 18 and \
                        self.tile(int(q[0] + dx / L * 0.7), int(q[1] + dy / L * 0.7)) == WATER   # a harbour, not a canal
                if slip:
                    self.slips[key(q)] = (pts[j], rc)
        self.season = data.get("_season", "summer")
        cl = data.get("climate") or {}
        self.hot = abs(data.get("lat", 45)) < 31 or bool(cl) and min(cl["t"]) >= 15
        low = min(cl["t"]) if cl else 0               # coldest month decides about palms
        self.palms = (0.8 if cl.get("dry") == 2 and low >= 8 else 0.4 if low >= 18 else
                      0.15 if low >= 15 else 0.06 if low >= 11 else 0.0)
        self.palm_rng = random.Random(self.name + "palms")
        self.dry = cl.get("dry", 0) if self.season != "snow" else 0     # 1 parched, 2 desert
        # woods the map says nothing about: green all year where winters are mild,
        # otherwise mostly leafy trees that go bare, with more pines the further north
        lat = abs(data.get("lat", 45))
        self.mild = low >= 8 if cl else lat < 31
        self.pines = 0.05 if self.mild else 0.7 if lat >= 58 else 0.45 if lat >= 50 else 0.2
        self.emitters = []          # (gx, gy, z px, depth limit, mapped) of roof vents / chimneys
        self.spaces = []            # parking spaces (sx, sy, gx, gy)
        self.life = {}              # what City puts on the map when it loads: cars, beach things
        self.surf = []              # (gx, gy, nx, ny) beach shoreline points facing open water
        self.road_lines = []
        self.road_meta = []          # parallel to road_lines: (oneway, lanes)
        roads_in = data.get("roads") or []
        meta_in = data.get("road_meta") or [[0, 0]] * len(roads_in)
        for (rc, pts), (ow, ln) in zip(roads_in, meta_in):
            for piece in clip_polyline(pts, self.n):
                self.road_lines.append((rc, piece))
                self.road_meta.append((ow, ln))
        # yellow center lines for opposing traffic: the Americas; white elsewhere
        self.yellow_center = data.get("lon", 0) < -30
        self.seg_meta = {}
        for (rc, pts), m in zip(self.road_lines, self.road_meta):
            for a, b in zip(pts, pts[1:]):
                self.seg_meta[(tuple(a), tuple(b))] = m
        self.rail_lines = [pc for pts in data.get("rails") or [] for pc in clip_polyline(pts, self.n)]
        self.junctions = junctions(self.road_lines)
        self.over = Overpasses(data)
        # spatial index of road segments by tile, for keeping trees off the asphalt
        self.seg_index = {}
        for rc, pts in self.road_lines:
            for a, b in zip(pts, pts[1:]):
                for tx in range(int(min(a[0], b[0])) - 1, int(max(a[0], b[0])) + 2):
                    for ty in range(int(min(a[1], b[1])) - 1, int(max(a[1], b[1])) + 2):
                        self.seg_index.setdefault((tx, ty), []).append((a, b, ROAD_W[rc], rc))
        self.rail_index = {}
        for pts in self.rail_lines:
            for a, b in zip(pts, pts[1:]):
                for tx in range(int(min(a[0], b[0])) - 1, int(max(a[0], b[0])) + 2):
                    for ty in range(int(min(a[1], b[1])) - 1, int(max(a[1], b[1])) + 2):
                        self.rail_index.setdefault((tx, ty), []).append((a, b))

    def tile(self, x, y, default=None):
        if 0 <= x < self.n and 0 <= y < self.n:
            return self.t[y][x]
        return default

    def auxv(self, x, y):
        if 0 <= x < self.n and 0 <= y < self.n:
            return self.aux[y][x]
        return 0

    def is_bridge(self, x, y):
        return self.tile(x, y) in (ROAD, RAIL) and self.auxv(x, y) & BRIDGE_FLAG

    # ---- primitives
    def sub(self, s, x, y, z, color, x0, y0, x1, y1):
        p = self.p
        pts = [p(x + x0, y + y0, z), p(x + x1, y + y0, z), p(x + x1, y + y1, z), p(x + x0, y + y1, z)]
        pygame.draw.polygon(s, color, pts)
        return pts

    def diamond(self, s, x, y, z, color):
        return self.sub(s, x, y, z, color, 0, 0, 1, 1)

    def line(self, s, color, a, b, z=0, w=1):
        pygame.draw.line(s, color, self.p(*a, z), self.p(*b, z), w)

    def quad(self, s, pts, color):
        pygame.draw.polygon(s, color, pts)

    def speckle(self, s, x, y, z, colors, count):
        rng = self.rng
        for _ in range(count):
            sx, sy = self.p(x + rng.random(), y + rng.random(), z)
            s.set_at((int(sx), int(sy)), rng.choice(colors))

    SEASON_GROUND = {"spring": ((112, 172, 78), 0.25), "autumn": ((150, 140, 70), 0.35),
                     "winter": ((152, 138, 96), 0.68), "snow": ((234, 238, 244), 0.86)}

    def sc(self, c):
        """A single green color, recolored for the season (same rule as season_ground)."""
        t = self.SEASON_GROUND.get(self.season)
        if not t:
            return c
        col, f = t
        return tuple(int(a * (1 - f) + b * f) for a, b in zip(c, col))

    def season_ground(self, s):
        """Recolor the green ground (lawns, parks, pitches, cemeteries) for the
        season.  Done on the flat ground layer, before trees and buildings."""
        target = self.SEASON_GROUND.get(self.season)
        if not target:
            return
        import numpy as np
        col, f = target
        px = pygame.surfarray.pixels3d(s)
        r, g, b = (px[..., i].astype(np.int16) for i in range(3))
        green = (g > r + 12) & (g > b + 12)
        for i in range(3):
            ch = px[..., i]
            ch[green] = (ch[green] * (1 - f) + col[i] * f).astype(np.uint8)
        del px

    def palm_chance(self, x, y):
        """Share of palms among the trees of a tile: by climate, more by a beach."""
        if not self.palms:
            return 0.0
        t = self.tile(x, y)
        if t == FARM and self.dry != 2:
            return 0.0
        if t == FOREST:
            return self.palms * 0.15
        if self.palms >= 0.15 and any(self.tile(x + dx, y + dy) == BEACH and not self.auxv(x + dx, y + dy)
                                      for dx in range(-3, 4) for dy in range(-3, 4)):
            return 0.85
        return self.palms

    def palm(self, s, sx, sy, big=1.0):
        """A slightly leaning trunk with drooping fronds."""
        rng = self.palm_rng
        sx, sy = int(sx), int(sy)
        h = int(8 * big + rng.random() * 4)
        lean = rng.choice((-2, -1, 0, 1, 2))
        tx, ty = sx + lean, sy - h
        pygame.draw.line(s, (112, 86, 56), (sx, sy), (sx + lean // 2, sy - h // 2))
        pygame.draw.line(s, (138, 108, 72), (sx + lean // 2, sy - h // 2), (tx, ty))
        leaf = mix((46, 122, 50), (92, 140, 48), rng.random() * 0.6)
        dark, lite = shade(leaf, 0.62), shade(leaf, 1.3)
        for dx, up, down in ((-5, -1, 2), (5, -1, 2), (-4, -3, -2), (4, -3, -2), (-3, 1, 4), (3, 1, 4)):
            c = dark if down > 3 else lite if down < 0 else leaf
            mid = (tx + dx // 2 if dx > 0 else tx - (-dx) // 2, ty + up)
            pygame.draw.line(s, c, (tx, ty), mid)
            pygame.draw.line(s, c, mid, (tx + dx, ty + down))
        pygame.draw.line(s, leaf, (tx, ty), (tx, ty - 3))
        s.set_at((tx, ty), dark)

    def wood_tree(self, s, sx, sy, x, y):
        """One tree of a wood: pine or leafy as the map says, else by climate."""
        k, r = self.auxv(x, y), self.rng.random()
        # ("mixed" in a warm climate is mostly a mix of broadleaved trees: few pines)
        pine = k == WOOD_CONIFER or (k == WOOD_MIXED and r < (0.04 if self.mild else 0.5)) or \
            (k == 0 and r < self.pines)
        if pine and not (self.palms and self.palm_rng.random() < self.palm_chance(x, y)):
            return self.conifer(s, sx, sy)
        return self.tree(s, sx, sy, 1.1, dark=True, tile=(x, y),
                         evergreen=self.mild and k != WOOD_LEAFY or k == WOOD_CONIFER)

    def conifer(self, s, sx, sy, big=1.1):
        """A pointed evergreen: a narrow cone in tiers, darker on the shaded side."""
        rng = self.rng
        sx, sy = int(sx), int(sy)
        h = int(7 * big + rng.random() * 4)
        w = 2 + (rng.random() < 0.5 * big)
        base = mix((26, 74, 44), (44, 92, 52), rng.random())
        pygame.draw.line(s, (84, 60, 40), (sx, sy), (sx, sy - 1))
        top, foot = sy - 1 - h, sy - 1
        pygame.draw.polygon(s, base, [(sx - w, foot), (sx + w, foot), (sx, top)])
        pygame.draw.polygon(s, shade(base, 0.68), [(sx, foot), (sx + w, foot), (sx, top)])
        for k in (1, 2):                                    # tiers of branches
            ty = foot - k * h // 3
            hw = max(1, w - k + 1)
            s.fill(shade(base, 0.55), (sx - hw, ty, 2 * hw + 1, 1))
            s.set_at((sx - hw, ty - 1), shade(base, 1.3))
        s.set_at((sx - 1, top + 2), shade(base, 1.35))
        if self.season == "snow":
            for k in (0, 1, 2):
                ty = foot - k * h // 3 - 1
                s.fill((236, 240, 246), (sx - max(1, w - k), ty, max(1, w - k), 1))
            s.set_at((sx, top), (236, 240, 246))

    def marsh(self, s, x, y, swamp):
        """Wet ground: still pools, reeds (straw-colored out of summer), and in a
        swamp a few trees standing in the water."""
        rng, p, season = self.rng, self.p, self.season
        for _ in range(rng.choice((0, 0, 0, 1, 1, 2))):
            sx, sy = p(x + rng.uniform(0.3, 0.7), y + rng.uniform(0.3, 0.7))
            w = rng.randint(5, 9)
            col = (196, 206, 214) if season == "snow" else (52, 96, 128)
            pygame.draw.ellipse(s, col, (int(sx) - w // 2, int(sy) - 1, w, 3))
            if season != "snow":
                s.set_at((int(sx) - w // 4, int(sy)), (96, 140, 170))
        green = season in ("spring", "summer") or self.mild
        cols = ((84, 126, 56), (112, 140, 62), (96, 116, 52)) if green else \
            ((176, 152, 96), (158, 132, 84), (192, 172, 120))
        for _ in range(rng.randint(2, 4) if swamp else rng.randint(4, 7)):
            sx, sy = p(x + rng.uniform(0.12, 0.88), y + rng.uniform(0.12, 0.88))
            sx, sy = int(sx), int(sy)
            for k in range(rng.randint(3, 5)):
                dx = rng.randint(-2, 2)
                hgt = rng.randint(2, 4)
                pygame.draw.line(s, rng.choice(cols), (sx + dx, sy), (sx + dx + rng.choice((0, 0, 1)), sy - hgt))
                if rng.random() < 0.25:
                    s.set_at((sx + dx, sy - hgt - 1), (112, 82, 52))     # a seed head
        if swamp:
            for _ in range(rng.choice((1, 2, 2, 3))):
                sx, sy = p(x + rng.uniform(0.2, 0.8), y + rng.uniform(0.2, 0.8))
                self.tree(s, sx, sy, 1.0, dark=True, tile=(x, y), evergreen=self.mild)

    def tree(self, s, sx, sy, big=1.0, dark=False, tile=None, evergreen=None):
        if tile and self.palms and self.palm_rng.random() < self.palm_chance(*tile):
            return self.palm(s, sx, sy, big)
        rng = self.rng
        r = int(3 * big + rng.random() * 1.5)
        sx, sy = int(sx), int(sy)
        season = self.season
        if evergreen is None:
            evergreen = dark or rng.random() < 0.15
        if season in ("winter", "snow") and not evergreen:
            # bare deciduous tree: trunk, a few branches, a sparse twiggy crown
            trunk, twig = (84, 62, 44), (104, 86, 70)
            cy = sy - 2 - r
            pygame.draw.line(s, trunk, (sx, sy), (sx, cy))
            for dx in (-1, 1):
                pygame.draw.line(s, trunk, (sx, cy + 2), (sx + dx * (r - 1), cy - 1))
            for _ in range(r * r + 3):
                a = rng.uniform(0, 2 * math.pi)
                d = r * math.sqrt(rng.random())
                x, y = int(sx + math.cos(a) * d), int(cy + math.sin(a) * d * 0.9)
                s.set_at((x, y), twig if rng.random() < 0.6 else shade(twig, 0.8))
                if season == "snow" and y < cy and rng.random() < 0.3:
                    s.set_at((x, y), (236, 240, 246))
            return
        pygame.draw.line(s, (90, 60, 36), (sx, sy), (sx, sy - 2))
        base = (40, 104, 44) if not dark else (30, 86, 40)
        base = mix(base, (70, 120, 40), rng.random() * 0.4)
        if season == "autumn" and not evergreen:
            base = rng.choice(((196, 96, 36), (214, 150, 40), (172, 62, 40), (160, 140, 52),
                               (200, 120, 40), (74, 116, 46)))
        elif season == "spring" and not evergreen:
            base = rng.choice(((236, 168, 196), (244, 236, 232))) if rng.random() < 0.22 \
                else mix(base, (120, 180, 70), 0.35)
        elif season in ("winter", "snow"):
            base = (34, 84, 52)          # conifer-ish dark green
        cy = sy - 2 - r
        pygame.draw.circle(s, shade(base, 0.6), (sx, cy + 1), r)
        pygame.draw.circle(s, base, (sx, cy), r)
        pygame.draw.circle(s, shade(base, 1.35), (sx - 1, cy - 1), max(1, r - 2))
        s.set_at((sx - 2, cy - 2), shade(base, 1.6))
        if season == "snow":       # snow on the evergreens
            pygame.draw.line(s, (236, 240, 246), (sx - r + 1, cy - r + 2), (sx + r - 2, cy - r + 2))
            pygame.draw.line(s, (236, 240, 246), (sx - 1, cy - r + 1), (sx + 1, cy - r + 1))

    org = (0, 0)         # where the surface being drawn on sits on the map

    def stamp(self, s, depth, left, top, w, h, dval, draw, mark=0):
        """Draw via a temporary surface so the drawn pixels can also be written
        to the depth map (used to hide cars/boats behind tall things).  mark goes
        into its green channel: LANDMARK and STADIUM are floodlit at night."""
        key = (255, 0, 255)
        tmp = pygame.Surface((w, h))
        tmp.fill(key)
        tmp.set_colorkey(key)
        self.p.ox -= left
        self.p.oy -= top
        self.org = (left, top)
        try:
            draw(tmp)
        finally:
            self.org = (0, 0)
            self.p.ox += left
            self.p.oy += top
        s.blit(tmp, (left, top))
        v = max(0, min(255, dval))
        m = pygame.mask.from_surface(tmp)
        depth.blit(m.to_surface(setcolor=(v, mark, 0, 255), unsetcolor=(0, 0, 0, 0)), (left, top))

    def stamp_tile(self, s, depth, x, y, height_px, draw, pad=8, mark=0):
        left = int(self.p(x, y + 1)[0]) - pad
        top = int(self.p(x, y)[1] - height_px) - 70
        self.stamp(s, depth, left, top, TW + 2 * pad, int(height_px) + TH + 84, x + y + 1, draw, mark)

    # ======================================================= street network
    def street_base(self, x, y):
        """Ground under a road/rail tile: match the surroundings so the tile grid
        doesn't show around the (smooth) street ribbon."""
        votes = {}
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                t = self.tile(x + dx, y + dy)
                if t is None or t in (ROAD, RAIL):
                    continue
                if self.dry and t in (GRASS, LU_RES):
                    k = "dry"
                elif t in (PARK, FOREST, GRASS, LU_RES, CEMETERY, PITCH, FARM):
                    k = "green"
                elif t == LU_IND or t == IND or t == CONSTRUCTION:
                    k = "ind"
                else:
                    k = "paved"
                votes[k] = votes.get(k, 0) + 1
        k = max(votes, key=votes.get) if votes else "paved"
        return {"green": self.sc(GRASS_C[0]), "dry": DRY_C[self.dry][0], "ind": LUIND_C, "paved": (166, 164, 156)}[k]

    def disc(self, s, gx, gy, r, color, z=0):
        p = self.p
        pygame.draw.polygon(s, color, [p(gx + r * CIRC[i][0], gy + r * CIRC[i][1], z) for i in range(12)])

    def ribbon(self, s, pts, w, color, z=0, caps=True):
        p = self.p
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            dx, dy = x1 - x0, y1 - y0
            L = math.hypot(dx, dy)
            if L < 1e-6:
                continue
            nx, ny = -dy / L * w, dx / L * w
            pygame.draw.polygon(s, color, [p(x0 + nx, y0 + ny, z), p(x1 + nx, y1 + ny, z),
                                           p(x1 - nx, y1 - ny, z), p(x0 - nx, y0 - ny, z)])
        if caps:
            for (gx, gy) in pts:
                if (round(gx, 2), round(gy, 2)) not in self.slips:
                    self.disc(s, gx, gy, w, color, z)

    def slip_ramps(self, s):
        """Where a road meets a car ferry: a steel ramp off the end of the deck, a
        hinge line, and a cluster of piles either side for the boat to lie against."""
        p = self.p
        for (ex, ey), ((bx, by), rc) in self.slips.items():
            dx, dy = ex - bx, ey - by
            L = math.hypot(dx, dy)
            if L < 1e-6:
                continue
            ux, uy = dx / L, dy / L
            w = ROAD_W[rc]
            nx, ny = -uy * w, ux * w
            out = 0.22
            plate = [p(ex + nx, ey + ny), p(ex + ux * out + nx * 0.9, ey + uy * out + ny * 0.9),
                     p(ex + ux * out - nx * 0.9, ey + uy * out - ny * 0.9), p(ex - nx, ey - ny)]
            pygame.draw.polygon(s, (112, 118, 126), plate)
            pygame.draw.line(s, (70, 74, 80), p(ex + nx, ey + ny), p(ex - nx, ey - ny))
            pygame.draw.line(s, (150, 156, 162), plate[1], plate[2])
            for side in (1, -1):
                cx = ex + ux * 0.12 + nx * side * 1.9
                cy = ey + uy * 0.12 + ny * side * 1.9
                for ox, oy in ((0, 0), (0.07, 0.04), (-0.04, 0.07)):
                    sx, sy = p(cx + ox, cy + oy)
                    s.fill((70, 54, 40), (int(sx), int(sy) - 3, 2, 4))
                    s.fill((120, 96, 70), (int(sx), int(sy) - 3, 2, 1))

    def dashes(self, s, pts, off, on, period, color, trim, z=0):
        """Dashed (or solid when on >= period) line along a polyline, offset
        sideways by `off`, skipping `trim` around junction vertices."""
        p = self.p
        dist = 0.0
        for i, ((x0, y0), (x1, y1)) in enumerate(zip(pts, pts[1:])):
            dx, dy = x1 - x0, y1 - y0
            L = math.hypot(dx, dy)
            if L < 1e-6:
                continue
            ux, uy = dx / L, dy / L
            ox, oy = -uy * off, ux * off
            a0 = trim if tuple(pts[i]) in self.junctions else 0.0
            a1 = L - (trim if tuple(pts[i + 1]) in self.junctions else 0.0)
            if a1 > a0:
                if on >= period:
                    spans = [(a0, a1)]
                else:
                    spans = []
                    k = math.floor((dist + a0) / period)
                    while k * period - dist < a1:
                        st = max(a0, k * period - dist)
                        en = min(a1, k * period + on - dist)
                        if en > st:
                            spans.append((st, en))
                        k += 1
                for st, en in spans:
                    pygame.draw.line(s, color, p(x0 + ux * st + ox, y0 + uy * st + oy, z),
                                     p(x0 + ux * en + ox, y0 + uy * en + oy, z))
            dist += L

    @staticmethod
    def on_ground(pts, profs):
        """The stretches of a line that aren't raised."""
        key = lambda q: (round(q[0], 2), round(q[1], 2))
        runs, cur = [], [pts[0]]
        for a, b in zip(pts, pts[1:]):
            prof = profs.get((key(a), key(b)))
            if not prof:
                cur.append(b)
                continue
            at = lambda t: (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            for (t0, z0), (t1, z1) in zip(prof, prof[1:]):
                if z0 > 0 or z1 > 0:
                    runs.append(cur)
                    cur = [b if t1 >= 1 else at(t1)]
                else:
                    cur.append(b if t1 >= 1 else at(t1))
        runs.append(cur)
        return [r for r in runs if len(r) > 1]

    def flat_roads(self):
        """Road lines (and their meta) without the stretches raised on overpasses."""
        if not self.over.prof:
            return self.road_lines, self.road_meta
        roads, meta = [], []
        for (rc, pts), m in zip(self.road_lines, self.road_meta):
            for r in self.on_ground(pts, self.over.prof):
                roads.append((rc, r))
                meta.append(m)
        return roads, meta

    def overpass(self, s, x, y):
        """Raised road in this tile: walls (open where it spans something), deck,
        asphalt, markings and parapets."""
        p = self.p
        pcs = self.over.pieces.get((x, y))
        if not pcs:
            return
        conc, face = (158, 154, 146), (122, 118, 111)

        def edge(pc, end, off, dz=0.0):
            q, nv, z = (pc["a"], pc["na"], pc["za"]) if end == 0 else (pc["b"], pc["nb"], pc["zb"])
            return p(q[0] + nv[0] * off, q[1] + nv[1] * off, max(0.0, z + dz))

        def strip(pc, w, color):
            pygame.draw.polygon(s, color, [edge(pc, 0, w), edge(pc, 1, w), edge(pc, 1, -w), edge(pc, 0, -w)])
        for top in sorted({pc["top"] for pc in pcs}):
            lot = [pc for pc in pcs if pc["top"] == top]
            near = {}
            for pc in lot:
                w = ROAD_W[pc["rc"]] + 0.12
                nx, ny = -pc["d"][1], pc["d"][0]
                sd = 1 if nx + ny > 0 else -1                  # the side turned to the viewer
                near[id(pc)] = sd * w
                col = shade(face, 0.8 if sd * nx > sd * ny else 1.0)
                a, b = edge(pc, 0, sd * w), edge(pc, 1, sd * w)
                if pc["span"]:
                    pygame.draw.polygon(s, col, [a, b, edge(pc, 1, sd * w, -3), edge(pc, 0, sd * w, -3)])
                else:
                    pygame.draw.polygon(s, col, [a, b, edge(pc, 1, sd * w, -99), edge(pc, 0, sd * w, -99)])
            for pc in lot:
                strip(pc, ROAD_W[pc["rc"]] + 0.12, conc)
            # this tile's concrete edging may have run over a parallel roadway
            # drawn with an earlier tile: lay that asphalt again too
            lay = [o for dx, dy in ((-1, -1), (0, -1), (-1, 0), (1, -1), (-1, 1))
                   for o in self.over.pieces.get((x + dx, y + dy), ())
                   if o["top"] == top and any(
                       math.hypot(o["a"][0] - pc["a"][0], o["a"][1] - pc["a"][1]) <
                       ROAD_W[o["rc"]] + ROAD_W[pc["rc"]] + 0.35 for pc in lot)] + lot
            for pc in lay:
                strip(pc, ROAD_W[pc["rc"]], ASPHALT_HW if pc["rc"] == 3 else ASPHALT)
            for pc in lay:
                for off, on, period, col in self.lane_lines(pc["rc"], pc["ow"], pc["lanes"]):
                    if on >= period or pc["dist"] % period < on:
                        pygame.draw.line(s, col, edge(pc, 0, off), edge(pc, 1, off))
            for pc in lot:
                w = ROAD_W[pc["rc"]] + 0.1
                for off in (-w, w):
                    mx = (pc["a"][0] + pc["b"][0]) / 2 - pc["d"][1] * off
                    my = (pc["a"][1] + pc["b"][1]) / 2 + pc["d"][0] * off
                    if any(o["line"] != pc["line"] and seg_dist(mx, my, o["a"], o["b"]) < ROAD_W[o["rc"]] + 0.08
                           for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                           for o in self.over.pieces.get((x + dx, y + dy), ())):
                        continue                               # opens onto a merging road
                    pygame.draw.line(s, (206, 204, 196), edge(pc, 0, off, 1), edge(pc, 1, off, 1))

    def lane_lines(self, rc, oneway, lanes):
        """(offset, on, period, color) of each lane line; same rules as markings()."""
        white, yellow = (220, 220, 210), (226, 192, 60)
        w = ROAD_W[rc]
        if oneway:
            n = min(lanes or (3 if rc == 3 else 2 if rc == 2 else 1), max(1, int(2 * w / 0.2)))
            return [(-w + 2 * w * k / n, 0.2, 0.5, white) for k in range(1, n)]
        per = min(max(1, (lanes or 2) // 2), max(1, int(w / 0.2)))
        if self.yellow_center and rc >= 2:
            out = [(-0.035, 1, 1, yellow), (0.035, 1, 1, yellow)]
        else:
            out = [(0, 0.2, 0.45, yellow if self.yellow_center else white)]
        return out + [(sg * o, 0.2, 0.5, white) for o in two_way_dividers(w, per) for sg in (-1, 1)]

    def country(self, gx, gy):
        """Open country here: lanes without sidewalks, markings or lamps."""
        if getattr(self, "_busy", None) is None:
            self._busy = built_up(self.data)
        n = self.n
        return self._busy[min(n - 1, max(0, int(gy))), min(n - 1, max(0, int(gx)))] < 0.15

    def runs(self, pts, rural):
        """A polyline cut where it passes between town and open country."""
        out, cur, flag = [], [pts[0]], None
        for a, b in zip(pts, pts[1:]):
            f = self.country((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            if flag is not None and f != flag:
                out.append((cur, flag))
                cur = [a]
            cur.append(b)
            flag = f
        out.append((cur, bool(flag)))
        return [p for p, f in out if f == rural and len(p) > 1]

    PATH_SKIP = {WATER, POOL, PLAZA, PARKING, PIER} | BUILDING

    def span_water(self, pts):
        """A footbridge stretched to the banks: the water is drawn in whole 20 m tiles, so a
        short bridge over a narrow canal would stop partway across.  Each end that lies on
        the water carries on the same way until it reaches land, if land is near."""
        n = self.n
        wet = lambda q: 0 <= q[0] < n and 0 <= q[1] < n and self.t[int(q[1])][int(q[0])] in (WATER, POOL)

        def reach(end, inner):
            if not wet(end):
                return end
            dx, dy = end[0] - inner[0], end[1] - inner[1]
            L = math.hypot(dx, dy)
            if L < 1e-6:
                return end
            dx, dy = dx / L, dy / L
            for i in range(1, 31):                       # up to 1.5 tiles
                q = (end[0] + dx * 0.05 * i, end[1] + dy * 0.05 * i)
                if not (0 <= q[0] < n and 0 <= q[1] < n):
                    return end
                if not wet(q):
                    return (end[0] + dx * (0.05 * i + 0.1), end[1] + dy * (0.05 * i + 0.1))
            return end                                   # open water: leave it as mapped
        pts = [tuple(q) for q in pts]
        if len(pts) < 2:
            return pts
        pts[0] = reach(pts[0], pts[1])
        pts[-1] = reach(pts[-1], pts[-2])
        return pts

    def path_runs(self, pts, kind):
        """The stretches of a footpath, track or lane worth drawing: not on a building,
        paved square or the water (unless on a bridge), and not a sidewalk or verge
        running along a street or railway."""
        n, bridge = self.n, kind & 4
        lane = (kind & 3) == 2
        runs, cur = [], []
        for a, b in zip(pts, pts[1:]):
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            k = max(1, int(L / 0.25 + 0.999))
            for j in range(k):
                q0 = (a[0] + (b[0] - a[0]) * j / k, a[1] + (b[1] - a[1]) * j / k)
                q1 = (a[0] + (b[0] - a[0]) * (j + 1) / k, a[1] + (b[1] - a[1]) * (j + 1) / k)
                mx, my = (q0[0] + q1[0]) / 2, (q0[1] + q1[1]) / 2
                x, y = int(mx), int(my)
                ok = 0 <= mx < n and 0 <= my < n
                if ok:
                    t = self.t[y][x]
                    ok = not (t in self.PATH_SKIP and not (bridge and t in (WATER, POOL)))
                if ok:
                    near = 0.06 if lane else 0.2
                    ok = not any(seg_dist(mx, my, c, d) < w + near
                                 for c, d, w, _rc in self.seg_index.get((x, y), ())) and \
                        not any(seg_dist(mx, my, c, d) < 0.3 for c, d in self.rail_index.get((x, y), ()))
                if ok:
                    if not cur:
                        cur = [q0]
                    cur.append(q1)
                elif cur:
                    runs.append(cur)
                    cur = []
        if cur:
            runs.append(cur)
        return [r for r in runs if math.dist(r[0], r[-1]) > 0.3 or len(r) > 2 or bridge]

    FOOTBRIDGE_C = (166, 158, 144)

    def footbridge_decks(self, run):
        """The part of a footbridge over the water, a little raised, in short pieces for
        the back-to-front pass, so that boats pass beneath it."""
        wet = [self.t[int((a[1] + b[1]) / 2)][int((a[0] + b[0]) / 2)] in (WATER, POOL)
               for a, b in zip(run, run[1:])]
        i = 0
        while i < len(wet):
            if not wet[i]:
                i += 1
                continue
            j = i
            while j < len(wet) and wet[j]:
                j += 1
            at = [0.0]                                    # tiles along from the bank
            for a, b in zip(run[i:j], run[i + 1:j + 1]):
                at.append(at[-1] + math.dist(a, b))
            z = [min(4.0, 8 * v, 8 * (at[-1] - v)) for v in at]
            for k in range(i, j):
                a, b = run[k], run[k + 1]
                self.footbridges.append(["footbridge", (a[0] + b[0]) / 2, (a[1] + b[1]) / 2,
                                         (a, b, z[k - i], z[k - i + 1])])
            i = j

    def draw_footbridge(self, s, depth, gx, gy, rec):
        a, b, za, zb = rec
        sx, sy = self.p(gx, gy)

        def draw(tmp):
            p = self.p
            L = math.dist(a, b) or 1e-6
            nx, ny = -(b[1] - a[1]) / L * 0.06, (b[0] - a[0]) / L * 0.06
            self.quad(tmp, [p(a[0] + nx, a[1] + ny, za), p(b[0] + nx, b[1] + ny, zb),
                            p(b[0] - nx, b[1] - ny, zb), p(a[0] - nx, a[1] - ny, za)], self.FOOTBRIDGE_C)
            pa, pb = p(*a, za), p(*b, zb)
            pygame.draw.line(tmp, self.FOOTBRIDGE_C, pa, pb)
            pygame.draw.line(tmp, (110, 104, 96), (pa[0], pa[1] + 1), (pb[0], pb[1] + 1))
        self.stamp(s, depth, int(sx) - 14, int(sy) - 16, 28, 26, int(gx) + int(gy) + 1, draw)

    def draw_paths(self, s):
        """Footpaths, steps, farm tracks and service lanes: drawn, never driven."""
        snow = self.season == "snow"
        path_c = (232, 234, 238) if snow else (220, 210, 180)
        track_c = (204, 206, 208) if snow else (196, 178, 138)
        deck_c = self.FOOTBRIDGE_C
        self.footbridges = []
        lines = self.data.get("paths") or []
        # lanes (under), then tracks, then footpaths on top
        for want in (2, 1, 0):
            for kind, pts in lines:
                if kind & 3 != want:
                    continue
                if kind & 4:
                    pts = self.span_water(pts)
                for run in self.path_runs(pts, kind):
                    if want == 2:
                        self.ribbon(s, run, 0.13, ASPHALT)
                    elif want == 1:
                        self.ribbon(s, run, 0.075, track_c, caps=False)
                    elif kind & 4:                   # a footbridge: a narrow deck with its shadow
                        sh = [(x, y) for x, y in ((q[0] + 0.12, q[1] + 0.12) for q in run)]
                        self.ribbon(s, sh, 0.06, (40, 70, 120), caps=False)
                        for a, b in zip(run, run[1:]):
                            if self.t[int((a[1] + b[1]) / 2)][int((a[0] + b[0]) / 2)] not in (WATER, POOL):
                                self.ribbon(s, [a, b], 0.06, deck_c, caps=False)
                                pygame.draw.line(s, (110, 104, 96), self.p(*a), self.p(*b))
                        self.footbridge_decks(run)
                    else:
                        pygame.draw.lines(s, path_c, False, [self.p(*q) for q in run])

    def medians(self):
        """Grass strips between the two halves of a divided road (two one-ways side by
        side, running opposite ways), outside dense city centers, where the map has
        nothing else there: ([grid-coord quads], [tree spots])."""
        if getattr(self, "_medians", None) is not None:
            return self._medians
        roads, road_meta = self.flat_roads()
        if getattr(self, "_busy", None) is None:
            self._busy = built_up(self.data)
        busy, n = self._busy, self.n
        segs, index = [], {}
        for (rc, pts), (ow, _l) in zip(roads, road_meta):
            if not ow:
                continue
            for a, b in zip(pts, pts[1:]):
                L = math.dist(a, b)
                if L < 1e-6:
                    continue
                k = len(segs)
                segs.append((a, b, ((b[0] - a[0]) / L, (b[1] - a[1]) / L), ROAD_W[rc]))
                for x in range(int(min(a[0], b[0])) - 1, int(max(a[0], b[0])) + 2):
                    for y in range(int(min(a[1], b[1])) - 1, int(max(a[1], b[1])) + 2):
                        index.setdefault((x, y), []).append(k)
        quads, trees = [], []
        rng = random.Random(self.name + "medians")
        ok_under = (ROAD, GRASS, LU_RES, LU_COM, LU_IND, HIGHWAY)
        for (rc, pts), (ow, _l) in zip(roads, road_meta):
            if not ow:
                continue
            wa = ROAD_W[rc]
            prev = None
            for a, b in zip(pts, pts[1:]):
                L = math.dist(a, b)
                if L < 1e-6:
                    prev = None
                    continue
                d = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
                steps = max(1, int(L / 0.25))
                for i in range(steps + 1):
                    f = i / steps
                    P = (a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f)
                    best = None
                    for k in index.get((int(P[0]), int(P[1])), ()):
                        qa, qb, e, wb = segs[k]
                        if d[0] * e[0] + d[1] * e[1] > -0.9:
                            continue
                        vx, vy = qb[0] - qa[0], qb[1] - qa[1]
                        t = max(0.0, min(1.0, ((P[0] - qa[0]) * vx + (P[1] - qa[1]) * vy) / (vx * vx + vy * vy)))
                        Q = (qa[0] + vx * t, qa[1] + vy * t)
                        sep = math.dist(P, Q)
                        gap = sep - wa - wb
                        if 0.1 < gap < 1.6 and (best is None or sep < best[0]):
                            best = (sep, Q, wb, gap)
                    cur = None
                    if best:
                        sep, Q, wb, gap = best
                        mx, my = (P[0] + Q[0]) / 2, (P[1] + Q[1]) / 2
                        ix, iy = int(mx), int(my)
                        if 0 <= ix < n and 0 <= iy < n and busy[iy, ix] < 0.6 and \
                                self.t[iy][ix] in ok_under and not self.is_bridge(ix, iy):
                            ux, uy = (Q[0] - P[0]) / sep, (Q[1] - P[1]) / sep
                            ia = (P[0] + ux * (wa + 0.04), P[1] + uy * (wa + 0.04))
                            ib = (Q[0] - ux * (wb + 0.04), Q[1] - uy * (wb + 0.04))
                            cur = (ia, ib, Q, gap, (mx, my))
                    if cur and prev and math.dist(cur[2], prev[2]) < 0.5:
                        quads.append([prev[0], cur[0], cur[1], prev[1]])
                        if cur[3] > 0.45 and rng.random() < 0.12:
                            trees.append(cur[4])
                    prev = cur
        self._medians = (quads, trees)
        return self._medians

    def draw_network(self, s):
        roads, road_meta = self.flat_roads()
        up = self.over.zn
        # rail beds first (roads cross over them)
        rails = [r for pts in self.rail_lines for r in self.on_ground(pts, self.over.rail_prof)]
        for pts in rails:
            self.ribbon(s, pts, 0.2, GRAVEL)
        for pts in rails:
            self.ties(s, pts)
            for off in (-0.07, 0.07):
                self.dashes(s, pts, off, 1, 1, (190, 190, 196), 0)
        # sidewalks, then asphalt, then markings
        for rc, pts in roads:
            if rc < 3:
                for run in self.runs(pts, False):          # no sidewalks out in the country
                    self.ribbon(s, run, ROAD_W[rc] + 0.12, SIDEWALK)
        grass = DRY_C[self.dry][0] if self.dry else mix(PARK_C[0], GRASS_C[0], 0.5)   # (sand or dry grass in deserts)
        for q in self.medians()[0]:            # grass between the halves of divided roads
            pygame.draw.polygon(s, grass, [self.p(x, y) for x, y in q])
        for rc, pts in sorted(roads, key=lambda r: r[0]):
            self.ribbon(s, pts, ROAD_W[rc], ASPHALT_HW if rc == 3 else ASPHALT)
        self.street_tracks(s)
        white = (220, 220, 210)
        for (rc, pts), (ow, lanes) in zip(roads, road_meta):
            if rc == 1:                                    # country lanes: no lines
                for run in self.runs(pts, False):
                    self.markings(s, rc, run, ow, lanes, ROAD_W[rc] + 0.15)
            else:
                self.markings(s, rc, pts, ow, lanes, ROAD_W[rc] + 0.15)
        self.slip_ramps(s)
        # clear markings out of junction boxes (center lines shouldn't cross them)
        for (jx, jy), (deg, wmax, rcmax) in self.junctions.items():
            if up.get((round(jx, 2), round(jy, 2)), 0) > 0:
                continue
            self.disc(s, jx, jy, wmax * 0.98, ASPHALT_HW if rcmax == 3 else ASPHALT)
        # crosswalks only at simple, isolated street junctions (not
        # divided-road tangles, not on bridges)
        jl = list(self.junctions)
        jgrid = {}
        for q in jl:
            jgrid.setdefault((int(q[0]), int(q[1])), []).append(q)

        def crowded(q):
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for o in jgrid.get((int(q[0]) + dx, int(q[1]) + dy), ()):
                        if o != q and (o[0] - q[0]) ** 2 + (o[1] - q[1]) ** 2 < 1.1 ** 2:
                            return True
            return False

        def on_road(x, y, mine):
            for a, b, w, _rc in self.seg_index.get((int(x), int(y)), ()):
                if (a, b) in mine:
                    continue
                if seg_dist(x, y, a, b) < w + 0.05:
                    return True
            return False
        at = {}
        for rc, pts in roads:
            for i, q in enumerate(pts):
                if tuple(q) in self.junctions:
                    at.setdefault(tuple(q), []).append((rc, pts, i))
        for (jx, jy), (deg, wmax, rcmax) in self.junctions.items():
            if rcmax >= 3 or deg < 3 or crowded((jx, jy)) or self.is_bridge(int(jx), int(jy)) or \
                    self.country(jx, jy) or \
                    up.get((round(jx, 2), round(jy, 2)), 0) > 0:
                continue
            arms = at.get((jx, jy), ())
            mine = set()
            for rc, pts, i in arms:
                for k in (i - 1, i + 1):
                    if 0 <= k < len(pts):
                        mine.add((tuple(pts[min(i, k)]), tuple(pts[max(i, k)])))
            for rc, pts, i in arms:
                if True:
                    for k in (i - 1, i + 1):
                        if not 0 <= k < len(pts):
                            continue
                        dx, dy = pts[k][0] - jx, pts[k][1] - jy
                        L = math.hypot(dx, dy)
                        if L < wmax + 0.4:
                            continue
                        ux, uy = dx / L, dy / L
                        nx, ny = -uy, ux
                        w = ROAD_W[rc]
                        b0 = wmax + 0.08
                        cxm, cym = jx + ux * (b0 + 0.06), jy + uy * (b0 + 0.06)
                        if on_road(cxm + nx * w, cym + ny * w, mine) or \
                                on_road(cxm - nx * w, cym - ny * w, mine) or \
                                self.is_bridge(int(cxm), int(cym)):
                            continue
                        # stripes at least two pixels apart on screen, whichever way the
                        # road runs (else they fill in to a white block)
                        step = max(0.09, 2 * max(abs(ux - uy) * HW, abs(ux + uy) * HH) / (2 * HW * HH))
                        n_ = int((2 * w - 0.07) / step)
                        o = -n_ * step / 2
                        for _ in range(n_ + 1):
                            a = (jx + ux * b0 + nx * o, jy + uy * b0 + ny * o)
                            b = (jx + ux * (b0 + 0.12) + nx * o, jy + uy * (b0 + 0.12) + ny * o)
                            pygame.draw.line(s, white, self.p(*a), self.p(*b))
                            o += step

    def street_tracks(self, s):
        """Tram rails let into the asphalt, where a line runs along or across a street."""
        rails = self.data.get("rails") or []
        layers = self.data.get("rail_layer") or [0] * len(rails)
        for line, tram, l in zip(rails, self.data.get("rail_tram") or (), layers):
            if not tram or l:
                continue
            for pts in clip_polyline(line, self.n):
                for a, b in zip(pts, pts[1:]):
                    L = math.dist(a, b)
                    if L < 1e-6:
                        continue
                    ox, oy = -(b[1] - a[1]) / L * 0.07, (b[0] - a[0]) / L * 0.07
                    k = max(1, int(L / 0.2 + 0.999))
                    for j in range(k):
                        q0 = (a[0] + (b[0] - a[0]) * j / k, a[1] + (b[1] - a[1]) * j / k)
                        q1 = (a[0] + (b[0] - a[0]) * (j + 1) / k, a[1] + (b[1] - a[1]) * (j + 1) / k)
                        x, y = (q0[0] + q1[0]) / 2, (q0[1] + q1[1]) / 2
                        if any(seg_dist(x, y, c, d) < w for c, d, w, _rc in self.seg_index.get((int(x), int(y)), ())):
                            for e in (-1, 1):
                                pygame.draw.line(s, (142, 142, 150), self.p(q0[0] + ox * e, q0[1] + oy * e),
                                                 self.p(q1[0] + ox * e, q1[1] + oy * e))

    def deck_shadows(self, s):
        """The street in the shade of a raised railway."""
        if not self.over.decks:
            return
        dark = pygame.Surface(s.get_size())
        dark.fill((255, 255, 255))
        for (x, y), pcs in self.over.decks.items():
            if self.t[y][x] == WATER or self.is_bridge(x, y):
                continue
            for pc in pcs:
                if max(pc["za"], pc["zb"]) >= 4:
                    pygame.draw.polygon(dark, (168, 168, 184), [
                        self.p(q[0] + nv[0] * w + 0.1, q[1] + nv[1] * w + 0.1)
                        for q, nv, w in ((pc["a"], pc["na"], 0.24), (pc["b"], pc["nb"], 0.24),
                                         (pc["b"], pc["nb"], -0.24), (pc["a"], pc["na"], -0.24))])
        s.blit(dark, (0, 0), special_flags=pygame.BLEND_MULT)

    def viaduct(self, s, x, y):
        """Raised railway in this tile: on steel legs along a street, else a brick
        wall with arches, open where a street goes through."""
        p = self.p
        steel, brick = (92, 88, 86), (150, 108, 84)
        around = [o for dx in (-1, 0, 1) for dy in (-1, 0, 1) for o in self.over.decks.get((x + dx, y + dy), ())]

        def edge(pc, end, off, dz=0.0):
            q, nv, z = (pc["a"], pc["na"], pc["za"]) if end == 0 else (pc["b"], pc["nb"], pc["zb"])
            return p(q[0] + nv[0] * off, q[1] + nv[1] * off, max(0.0, z + dz))

        def inner(pc, q):              # beside or under another track of the same viaduct
            return any(o["line"] != pc["line"] and abs(max(o["za"], o["zb"]) - max(pc["za"], pc["zb"])) < 2 and
                       seg_dist(q[0], q[1], o["a"], o["b"]) < RAIL_W - 0.02 for o in around)

        def tracks(pc):
            a, b = pc["a"], pc["b"]
            m = [(a[i] + b[i]) / 2 for i in (0, 1)]
            z = (pc["za"] + pc["zb"]) / 2
            nx, ny = -pc["d"][1] * 0.13, pc["d"][0] * 0.13
            pygame.draw.line(s, (96, 70, 48), p(m[0] + nx, m[1] + ny, z), p(m[0] - nx, m[1] - ny, z), 2)
            for off in (-0.07, 0.07):
                pygame.draw.line(s, (190, 190, 196), edge(pc, 0, off), edge(pc, 1, off))
        for top in sorted({pc["top"] for pc in self.over.decks[(x, y)]}):
            lot = [pc for pc in self.over.decks[(x, y)] if pc["top"] == top]
            for pc in lot:
                (dx, dy), w = pc["d"], RAIL_W
                sd = 1 if dx - dy > 0 else -1                  # the side turned to the viewer
                light = 0.8 if -dy * sd > dx * sd else 1.0
                m = [(pc["a"][i] + pc["b"][i]) / 2 for i in (0, 1)]
                z = (pc["za"] + pc["zb"]) / 2
                step = int(pc["dist"] / 0.2 + 0.5)
                if pc["steel"] or pc["span"]:
                    if pc["steel"] and step % 4 == 0 and z >= 5:
                        for side in (-sd, sd):                 # a pair of legs, clear of cross traffic
                            q = (m[0] - dy * w * side, m[1] + dx * w * side)
                            if inner(pc, q) or any(
                                    seg_dist(q[0], q[1], c, d) < rw + 0.02 and
                                    abs((d[0] - c[0]) * dx + (d[1] - c[1]) * dy) < 0.85 * math.dist(c, d)
                                    for c, d, rw, _rc in self.seg_index.get((int(q[0]), int(q[1])), ())):
                                continue
                            foot = WATER_Z if self.tile(int(q[0]), int(q[1])) == WATER else 0
                            pygame.draw.line(s, shade(steel, 0.8), p(*q, foot), p(*q, z - 2))
                    pygame.draw.polygon(s, shade(steel, light), [
                        edge(pc, 0, sd * w), edge(pc, 1, sd * w), edge(pc, 1, sd * w, -2), edge(pc, 0, sd * w, -2)])
                else:
                    pygame.draw.polygon(s, shade(brick, light), [
                        edge(pc, 0, sd * w), edge(pc, 1, sd * w), edge(pc, 1, sd * w, -99), edge(pc, 0, sd * w, -99)])
                    if z >= 5 and step % 3:                    # arches
                        pygame.draw.polygon(s, shade(brick, 0.42), [
                            edge(pc, 0, sd * w, -3), edge(pc, 1, sd * w, -3), edge(pc, 1, sd * w, -99), edge(pc, 0, sd * w, -99)])
            for pc in lot:
                pygame.draw.polygon(s, (112, 104, 96), [edge(pc, 0, RAIL_W), edge(pc, 1, RAIL_W),
                                                       edge(pc, 1, -RAIL_W), edge(pc, 0, -RAIL_W)])
            # (this tile's deck may have run over the next track, drawn with an earlier tile)
            for dx, dy in ((-1, -1), (0, -1), (-1, 0), (1, -1), (-1, 1)):
                for o in self.over.decks.get((x + dx, y + dy), ()):
                    if o["top"] == top and self.t[y + dy][x + dx] not in BUILDING and any(
                            math.dist(o["a"], pc["a"]) < 2 * RAIL_W + 0.1 for pc in lot):
                        tracks(o)
            for pc in lot:
                tracks(pc)
            for pc in lot:
                for off in (-RAIL_W, RAIL_W):
                    q = ((pc["a"][0] + pc["b"][0]) / 2 - pc["d"][1] * off, (pc["a"][1] + pc["b"][1]) / 2 + pc["d"][0] * off)
                    if not inner(pc, q):
                        pygame.draw.line(s, (150, 144, 136), edge(pc, 0, off, 1), edge(pc, 1, off, 1))

    def markings(self, s, rc, pts, oneway, lanes, trim, z=0):
        """Lane markings.  One-way roads: white lane dividers only.
        Two-way: a center line (double solid yellow on main roads in the
        Americas, dashed white elsewhere) plus white lane dividers each side."""
        white, yellow = (220, 220, 210), (226, 192, 60)
        w = ROAD_W[rc]
        if oneway:
            # only as many lanes as fit legibly in the drawn width (~0.2 tile each)
            n = min(lanes or (3 if rc == 3 else 2 if rc == 2 else 1), max(1, int(2 * w / 0.2)))
            for k in range(1, n):
                self.dashes(s, pts, -w + 2 * w * k / n, 0.2, 0.5, white, trim, z)
            return
        per = min(max(1, (lanes or 2) // 2), max(1, int(w / 0.2)))   # lanes each way
        if self.yellow_center:
            if rc >= 2:
                self.dashes(s, pts, -0.035, 1, 1, yellow, trim, z)
                self.dashes(s, pts, 0.035, 1, 1, yellow, trim, z)
            else:
                self.dashes(s, pts, 0, 0.2, 0.45, yellow, trim, z)
        else:
            if rc >= 2:
                self.dashes(s, pts, 0, 0.3, 0.5, white, trim, z)
            else:
                self.dashes(s, pts, 0, 0.2, 0.45, white, trim, z)
        for o in two_way_dividers(w, per):
            for sgn in (-1, 1):
                self.dashes(s, pts, sgn * o, 0.2, 0.5, white, trim, z)

    def ties(self, s, pts, z=0):
        p = self.p
        dist = 0.0
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            dx, dy = x1 - x0, y1 - y0
            L = math.hypot(dx, dy)
            if L < 1e-6:
                continue
            ux, uy = dx / L, dy / L
            t = (0.2 - dist % 0.2) % 0.2
            while t < L:
                cx, cy = x0 + ux * t, y0 + uy * t
                pygame.draw.line(s, (96, 70, 48), p(cx - uy * 0.13, cy + ux * 0.13, z),
                                 p(cx + uy * 0.13, cy - ux * 0.13, z), 2)
                t += 0.2
            dist += L

    def restore_bridges(self, s):
        """Bridge tiles get water back under them (ribbons were drawn flat)."""
        for y in range(self.n):
            for x in range(self.n):
                if self.is_bridge(x, y):
                    self.ground(s, x, y)
        for y in range(self.n):
            for x in range(self.n):
                if self.is_bridge(x + 1, y) or self.is_bridge(x, y + 1):
                    if not self.is_bridge(x, y) and self.tile(x, y) not in (WATER, PIER):
                        self.drop_faces(s, x, y)

    def drop_faces(self, s, x, y):
        p = self.p
        for (dx, dy), ((ax, ay), (bx, by)), col in (((1, 0), ((1, 0), (1, 1)), DIRT_D),
                                                     ((0, 1), ((0, 1), (1, 1)), DIRT)):
            if self.is_bridge(x + dx, y + dy):
                a, b = p(x + ax, y + ay, 0), p(x + bx, y + by, 0)
                self.quad(s, [a, b, (b[0], b[1] - WATER_Z), (a[0], a[1] - WATER_Z)], col)

    # ============================================================ shorelines
    REFINE = None    # tile classes whose water/land edge follows the fine outline

    def shores(self, s):
        """Redraw shorelines along the 5 m water outline (marching squares), so
        coasts, river banks and canals run straight or at 45 degrees instead of
        stepping tile by tile.  Buildings, roads, rail, piers and bridges keep
        their tiles."""
        import base64
        import numpy as np
        enc = self.data.get("water_hr")
        if not enc:
            return
        K = self.data.get("water_ss", 4)
        n = self.n
        N = n * K
        H = np.unpackbits(np.frombuffer(base64.b64decode(enc), np.uint8))[:N * N].reshape(N, N).astype(bool)
        T = np.array(self.t)
        refine = np.isin(T, [WATER, GRASS, PARK, FOREST, BEACH, LU_RES, LU_COM, LU_IND, PLAZA,
                             CEMETERY, CONSTRUCTION])
        bridge = np.zeros((n, n), bool)
        for y, x in zip(*np.nonzero(np.isin(T, [ROAD, RAIL]))):
            bridge[y, x] = bool(self.is_bridge(x, y))
        if self.bids:
            refine &= np.array(self.bids) == 0
        refine &= ~bridge
        # leave edges tile-aligned next to streets, rail and buildings (city canals
        # line up with their quays); smooth coasts, beaches and park banks
        built = ~refine & (T != WATER)
        near = built.copy()
        near[1:, :] |= built[:-1, :]; near[:-1, :] |= built[1:, :]
        near[:, 1:] |= built[:, :-1]; near[:, :-1] |= built[:, 1:]
        refine &= ~near
        # drop 5 m specks: 3x3 majority
        Hp = np.pad(H, 1, mode="edge").astype(np.int8)
        votes = sum(Hp[1 + dy:1 + dy + N, 1 + dx:1 + dx + N] for dy in (-1, 0, 1) for dx in (-1, 0, 1))
        H = votes >= 5
        drawn = (T == WATER) | (T == PIER) | bridge          # what pass 1 drew as water
        up = lambda a: np.repeat(np.repeat(a, K, 0), K, 1)
        W = np.where(up(refine), H, up(drawn))                # wanted water, per 5 m sample
        Dw = up(drawn)
        # marching cells sit between sample centers; process mixed cells and
        # cells whose samples disagree with what was drawn
        c4 = [W[:-1, :-1], W[:-1, 1:], W[1:, 1:], W[1:, :-1]]
        mixed = (c4[0] != c4[1]) | (c4[1] != c4[2]) | (c4[2] != c4[3])
        wrong = (W != Dw)
        wrong4 = wrong[:-1, :-1] | wrong[:-1, 1:] | wrong[1:, 1:] | wrong[1:, :-1]
        todo = np.argwhere(mixed | wrong4)
        if not len(todo):
            return
        todo = todo[np.argsort(todo[:, 0] + todo[:, 1], kind="stable")]   # back to front

        # land color per tile, sampled from what pass 1 drew
        p = self.p
        col_cache = {}

        def land_col(tx, ty):
            key = (tx, ty)
            if key not in col_cache:
                t = self.t[ty][tx]
                if t == BEACH:
                    c = SAND
                elif t == WATER or self.is_bridge(tx, ty) or t == PIER:
                    c = None
                else:
                    sx, sy = p(tx + 0.5, ty + 0.5, 0)
                    px = [tuple(s.get_at((int(sx) + dx, int(sy) + dy)))[:3]
                          for dx, dy in ((0, 0), (-3, 0), (3, 0), (0, -2), (0, 2))]
                    px.sort(key=sum)
                    c = px[2]
                col_cache[key] = c
            return col_cache[key]

        cells = []
        for j, i in todo:
            # corners: a=(i,j) b=(i+1,j) c=(i+1,j+1) d=(i,j+1), in 5 m sample units
            corners = [(i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1)]
            wet = [bool(W[cy, cx]) for cx, cy in corners]
            g = [((cx + 0.5) / K, (cy + 0.5) / K) for cx, cy in corners]
            land, water, edges = [], [], []
            mids = []
            for k in range(4):
                a, b = g[k], g[(k + 1) % 4]
                (water if wet[k] else land).append(a)
                if wet[k] != wet[(k + 1) % 4]:
                    m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                    land.append(m)
                    water.append(m)
                    mids.append((m, k))
            # contour segments: pair up the crossing points (saddles: two segments)
            if len(mids) == 2:
                edges.append((mids[0][0], mids[1][0]))
            elif len(mids) == 4:
                edges.append((mids[0][0], mids[1][0]))
                edges.append((mids[2][0], mids[3][0]))
            # color: the tile under a land corner (prefer one drawn as land)
            lc = None
            for k in range(4):
                if not wet[k]:
                    cx, cy = corners[k]
                    lc = land_col(cx // K, cy // K)
                    if lc:
                        break
            if lc is None:
                for dx, dy in ((0, 0), (-1, 0), (0, -1), (1, 0), (0, 1), (-1, -1), (1, 1)):
                    tx, ty = i // K + dx, j // K + dy
                    if 0 <= tx < n and 0 <= ty < n and land_col(tx, ty):
                        lc = land_col(tx, ty)
                        break
            cells.append((g, land, water, edges, lc or (110, 150, 80), wet))

        beach_t = up(T == BEACH)
        sand = beach_t & ~W

        def grow(m, steps):
            out = [m]
            cur = m.copy()
            for _ in range(steps):
                nxt = cur.copy()
                nxt[1:, :] |= cur[:-1, :]; nxt[:-1, :] |= cur[1:, :]
                nxt[:, 1:] |= cur[:, :-1]; nxt[:, :-1] |= cur[:, 1:]
                out.append(nxt)
                cur = nxt
            return out

        rings = grow(sand, 4)          # water within 1..4 samples (5-20 m) of sand: shallows
        # A: water (at street level too, to wipe the old stepped banks) and land
        for g, land, water, edges, lc, wet in cells:
            if len(water) >= 3:
                self.quad(s, [p(x, y, 0) for x, y in water], WATER_C)
                self.quad(s, [p(x, y, WATER_Z) for x, y in water], WATER_C)
            if len(land) >= 3:
                self.quad(s, [p(x, y, 0) for x, y in land], lc)
        # shallows: lighter, greener water close to the sand (paler nearer the beach)
        shallow = (96, 168, 196)
        for k in range(4, 0, -1):
            band = rings[k] & W & ~rings[k - 1]
            col = mix(WATER_C, shallow, 0.25 + 0.15 * (4 - k))
            for j, i in np.argwhere(band):
                x0, y0 = i / K, j / K
                self.quad(s, [p(x0, y0, WATER_Z), p(x0 + 1 / K, y0, WATER_Z),
                              p(x0 + 1 / K, y0 + 1 / K, WATER_Z), p(x0, y0 + 1 / K, WATER_Z)], col)
        # B: bank faces where the water side faces the viewer
        for g, land, water, edges, lc, wet in cells:
            cx = sum(x for x, _ in g) / 4
            cy = sum(y for _, y in g) / 4
            for a, b in edges:
                ex, ey = b[0] - a[0], b[1] - a[1]
                nx, ny = ey, -ex                      # a normal; point it land -> water
                lx = [q for q, w in zip(g, wet) if not w]
                if lx:
                    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
                    if (lx[0][0] - mx) * nx + (lx[0][1] - my) * ny > 0:
                        nx, ny = -nx, -ny
                if nx + ny <= 0:
                    continue
                col = DIRT_D if nx > ny else DIRT
                self.quad(s, [p(*a, 0), p(*b, 0), p(*b, WATER_Z), p(*a, WATER_Z)], col)
                if lc != SAND:
                    pygame.draw.line(s, shade(lc, 0.72), p(*a, 0), p(*b, 0))
        # C: land in front covers bank faces and the lowered water behind it;
        # that includes plain land cells just in front of a shoreline cell
        done = {(int(j), int(i)) for j, i in todo}
        front = set()
        for j, i in done:
            for dj, di in ((0, 1), (1, 0), (1, 1)):
                q = (j + dj, i + di)
                if q not in done and q[0] < N - 1 and q[1] < N - 1:
                    front.add(q)
        extra = []
        for j, i in front:
            if W[j, i] or W[j, i + 1] or W[j + 1, i] or W[j + 1, i + 1]:
                continue
            g = [((i + 0.5) / K, (j + 0.5) / K), ((i + 1.5) / K, (j + 0.5) / K),
                 ((i + 1.5) / K, (j + 1.5) / K), ((i + 0.5) / K, (j + 1.5) / K)]
            lc = land_col(min(n - 1, (i + 1) // K), min(n - 1, (j + 1) // K))
            if lc:
                extra.append((j + i, g, lc))
        order = [(int(j + i), land, lc) for (j, i), (g, land, water, edges, lc, wet) in zip(todo, cells)
                 if len(land) >= 3 and any(wet)] + [(k, g, lc) for k, g, lc in extra]
        for _, poly, lc in sorted(order, key=lambda o: o[0]):
            self.quad(s, [p(x, y, 0) for x, y in poly], lc)
        # wet sand along the waterline
        wet_sand = (186, 166, 116)
        for g, land, water, edges, lc, wet in cells:
            if lc == SAND and any(wet) and len(land) >= 3:
                self.quad(s, [p(x, y, 0) for x, y in land], wet_sand)
        # bank faces again, over the repainted land behind them
        for g, land, water, edges, lc, wet in cells:
            for a, b in edges:
                ex, ey = b[0] - a[0], b[1] - a[1]
                nx, ny = ey, -ex
                lx = [q for q, w in zip(g, wet) if not w]
                if lx:
                    mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
                    if (lx[0][0] - mx) * nx + (lx[0][1] - my) * ny > 0:
                        nx, ny = -nx, -ny
                if nx + ny > 0:
                    if lc == SAND:      # beaches slope into the sea: no dirt bank
                        col = (164, 146, 100) if nx > ny else (176, 158, 110)
                    else:
                        col = DIRT_D if nx > ny else DIRT
                    self.quad(s, [p(*a, 0), p(*b, 0), p(*b, WATER_Z), p(*a, WATER_Z)], col)
        # surf points: water samples touching sand, facing open water
        self.water_fine = W
        touch = rings[1] & W
        for j, i in np.argwhere(touch):
            # face away from the sand around it (a 7x7 window smooths the 5 m steps)
            j0, j1, i0, i1 = max(0, j - 3), min(N, j + 4), max(0, i - 3), min(N, i + 4)
            win = sand[j0:j1, i0:i1]
            dj, di = np.nonzero(win)
            nx = -float((di + i0 - i).sum())
            ny = -float((dj + j0 - j).sum())
            L = math.hypot(nx, ny)
            if not L:
                continue
            nx, ny = nx / L, ny / L
            # open water out to ~40 m: real surf, not a pond or canal edge
            ok = all(0 <= int(j + ny * r) < N and 0 <= int(i + nx * r) < N and W[int(j + ny * r), int(i + nx * r)]
                     for r in (2, 4, 6, 8))
            if ok:
                self.surf.append([round((i + 0.5) / K, 3), round((j + 0.5) / K, 3), round(nx, 2), round(ny, 2)])

    # ================================================================ ground
    # per season: (soil or crop, row color) choices for farm parcels
    FIELDS = {"summer": (((94, 146, 56), (66, 116, 42)), ((122, 164, 72), (92, 138, 54)),
                         ((208, 184, 100), (184, 156, 76))),
              "spring": (((136, 108, 76), (112, 152, 70)), ((128, 100, 70), (106, 82, 56)),
                         ((118, 166, 76), (92, 142, 58))),
              "autumn": (((196, 166, 92), (166, 134, 68)), ((160, 130, 84), (134, 106, 66)),
                         ((178, 150, 80), (206, 182, 112))),
              "winter": (((150, 128, 92), (124, 102, 72)), ((132, 108, 80), (108, 86, 62)),
                         ((160, 142, 104), (136, 118, 84))),
              "snow": (((224, 230, 238), (164, 146, 116)), ((230, 235, 242), (196, 196, 198)),
                       ((208, 206, 202), (142, 120, 90)))}

    PADDY = {"summer": ((104, 168, 70), (128, 190, 84)), "spring": ((122, 148, 150), (112, 158, 96)),
             "autumn": ((206, 178, 84), (184, 152, 64)), "winter": ((150, 130, 96), (126, 106, 76)),
             "snow": ((226, 231, 238), (186, 178, 162))}

    def paddy(self, s, x, y, a):
        """Rice: small level plots between low banks; flooded in spring."""
        base, row = self.PADDY.get(self.season, self.PADDY["summer"])
        f = 0.94 + 0.12 * random.Random((x // 3) * 131 + (y // 2) * 17).random()
        base = tuple(min(255, int(c * f)) for c in base)
        self.diamond(s, x, y, 0, base)
        for i in range(3):
            k = (i + 0.5) / 3
            pygame.draw.line(s, row, self.p(x, y + k), self.p(x + 1, y + k))
        bank = self.sc((96, 124, 60))
        if x % 3 == 0:
            pygame.draw.line(s, bank, self.p(x, y), self.p(x, y + 1), 2)
        if y % 2 == 0:
            pygame.draw.line(s, bank, self.p(x, y), self.p(x + 1, y), 2)
        return base

    def grove(self, s, x, y, a, vines):
        """Orchard floor (the trees are objects), or rows of vines on bare soil."""
        if not vines:
            c = self.sc((104, 150, 66))
            self.diamond(s, x, y, 0, c)
            return c
        soil = {"snow": (226, 231, 238)}.get(self.season, (172, 146, 106))
        leaf = {"autumn": (176, 92, 44), "winter": (104, 80, 56), "snow": (104, 84, 64)}.get(
            self.season, (74, 122, 46))
        self.diamond(s, x, y, 0, soil)
        across = random.Random(a * 7919).random() < 0.5
        for i in range(3):
            k = (i + 0.5) / 3
            p0, p1 = ((x, y + k), (x + 1, y + k)) if across else ((x + k, y), (x + k, y + 1))
            a_, b_ = self.p(*p0), self.p(*p1)
            pygame.draw.line(s, shade(leaf, 0.7), a_, b_)
            pygame.draw.line(s, leaf, (a_[0], a_[1] - 1), (b_[0], b_[1] - 1))
        return soil

    def pasture(self, s, x, y, a):
        """Grazed grass inside a post-and-wire fence (the cattle are drawn live)."""
        rng = self.rng
        c = self.sc(rng.choice(DRY_C[1]) if self.dry else rng.choice(((104, 158, 70), (99, 152, 66))))
        self.diamond(s, x, y, 0, c)
        self.speckle(s, x, y, 0, [shade(c, 0.86), shade(c, 1.12)], 5)
        post = (122, 100, 74)
        for dx, dy, q0, q1 in ((-1, 0, (0, 0), (0, 1)), (0, -1, (0, 0), (1, 0)),
                               (1, 0, (1, 0), (1, 1)), (0, 1, (0, 1), (1, 1))):
            nb = self.tile(x + dx, y + dy)
            if nb == FARM and (self.auxv(x + dx, y + dy) == self.aux[y][x] or
                               (dx + dy > 0 and self.auxv(x + dx, y + dy) // 256 == PASTURE)):
                continue
            inset = 0.06
            pts = [(x + u + (inset if dx < 0 else -inset if dx > 0 else 0),
                    y + v + (inset if dy < 0 else -inset if dy > 0 else 0)) for u, v in (q0, q1)]
            (ax, ay), (bx, by) = self.p(*pts[0]), self.p(*pts[1])
            pygame.draw.line(s, shade(c, 0.74), (ax, ay), (bx, by))
            for k in (0.0, 0.33, 0.67):
                px, py = int(ax + (bx - ax) * k), int(ay + (by - ay) * k)
                s.fill(post, (px, py - 2, 1, 3))
        return c

    def field(self, s, x, y):
        """Farm field: crop rows (stubble in winter), one look per parcel."""
        kind, a = divmod(self.aux[y][x], 256)
        if kind == 1:
            return self.paddy(s, x, y, a)
        if kind in (2, 3):
            return self.grove(s, x, y, a, kind == 3)
        if kind == PASTURE:
            return self.pasture(s, x, y, a)
        looks = self.FIELDS.get(self.season, self.FIELDS["summer"])
        pr = random.Random(a * 7919)
        look = pr.randrange(len(looks))
        base, row = looks[look]
        across = pr.random() < 0.5
        self.diamond(s, x, y, 0, base)
        for i in range(4):
            k = (i + 0.5) / 4
            p0, p1 = ((x, y + k), (x + 1, y + k)) if across else ((x + k, y), (x + k, y + 1))
            pygame.draw.line(s, row, self.p(*p0), self.p(*p1))
        # an unploughed strip where parcels meet
        for dx, dy, q0, q1 in ((-1, 0, (x, y), (x, y + 1)), (0, -1, (x, y), (x + 1, y))):
            if self.tile(x + dx, y + dy) == FARM and self.auxv(x + dx, y + dy) % 256 != a:
                pygame.draw.line(s, self.sc((104, 128, 62)), self.p(*q0), self.p(*q1), 2)
        if look == 2 and self.season in ("summer", "autumn") and not self.hot and random.Random(x * 1009 + y).random() < 0.13:
            bx, by = self.p(x + 0.5, y + 0.5)                # a round hay bale
            bx, by = int(bx), int(by)
            pygame.draw.ellipse(s, shade(base, 0.7), (bx - 2, by, 7, 3))
            s.fill((214, 182, 96), (bx - 2, by - 3, 5, 4))
            s.fill((170, 136, 62), (bx + 1, by - 2, 2, 3))
        return base

    def ground(self, s, x, y):
        t = self.t[y][x]
        rng = self.rng
        p = self.p
        under_water = t == WATER or self.is_bridge(x, y) or t == PIER
        if under_water:
            self.diamond(s, x, y, WATER_Z, WATER_C)
            for _ in range(2):
                sx, sy = p(x + rng.uniform(.1, .9), y + rng.uniform(.1, .9), WATER_Z)
                pygame.draw.line(s, WATER_L, (int(sx) - 2, int(sy)), (int(sx) + 1, int(sy)))
            if t == PIER:
                self.pier(s, x, y)
            if t != WATER and not self.is_bridge(x, y):
                pass
            self.map_edge(s, x, y, WATER_Z, WATER_C)
            return

        c = None
        if (t == ROAD and self.road_lines) or (t == RAIL and self.rail_lines):
            c = self.street_base(x, y)
        if t == FARM:
            c = self.field(s, x, y)
        bare = self.dry and t in (GRASS, LU_RES, RES)
        if bare:
            c = rng.choice(DRY_C[self.dry])
        if t == FOREST and self.auxv(x, y) >= WOOD_MARSH:
            c = c or rng.choice(MARSH_C)
        c = c or {PARK: rng.choice(PARK_C), FOREST: rng.choice(PARK_C), LU_COM: LUCOM_C,
             LU_IND: LUIND_C, LU_RES: LURES_C, BEACH: SAND, PLAZA: PLAZA_C,
             ROAD: SIDEWALK, RAIL: GRAVEL, COM: (150, 150, 146), IND: (136, 128, 112),
             CIVIC: (170, 170, 160), PARKING: ASPHALT, PITCH: (84, 156, 64), POOL: (200, 200, 194),
             CEMETERY: (78, 128, 62), CONSTRUCTION: (150, 118, 82)}.get(t) or rng.choice(GRASS_C)
        if t != FARM:
            self.diamond(s, x, y, 0, c)
        if bare:
            self.speckle(s, x, y, 0, [shade(c, 0.88), shade(c, 1.07)], 5)
            for _ in range(rng.choice((0, 0, 1, 1, 2)) if t == GRASS else 0):      # scrub
                sx, sy = p(x + rng.uniform(.1, .9), y + rng.uniform(.1, .9))
                g = rng.choice(((112, 122, 72), (96, 110, 66), (134, 128, 82)))
                s.fill(shade(g, 0.75), (int(sx) - 1, int(sy), 4, 1))
                s.fill(g, (int(sx) - 1, int(sy) - 2, 3, 2))
        elif t in (GRASS, PARK, FOREST, LU_RES, RES, CEMETERY):
            self.speckle(s, x, y, 0, [shade(c, 0.85), shade(c, 1.15)], 6)
        elif t == PLAZA:
            for i in (0.33, 0.66):
                self.line(s, shade(c, 0.9), (x + i, y), (x + i, y + 1))
                self.line(s, shade(c, 0.9), (x, y + i), (x + 1, y + i))
        elif t in (LU_IND, IND, BEACH, LU_COM):
            self.speckle(s, x, y, 0, [shade(c, 0.9), shade(c, 1.08)], 4)

        # drops to water / map edge
        for (dx, dy), ((ax, ay), (bx, by)), col in (((1, 0), ((1, 0), (1, 1)), DIRT_D),
                                                     ((0, 1), ((0, 1), (1, 1)), DIRT)):
            nb = self.tile(x + dx, y + dy)
            water_nb = nb == WATER or nb == PIER or (nb is not None and self.is_bridge(x + dx, y + dy))
            if nb is None or water_nb:
                dd = EDGE if nb is None else -WATER_Z
                a, b = p(x + ax, y + ay, 0), p(x + bx, y + by, 0)
                self.quad(s, [a, b, (b[0], b[1] + dd), (a[0], a[1] + dd)], col)
                if t != BEACH:
                    pygame.draw.line(s, shade(c, 0.72), a, b)

        if t == ROAD and not self.road_lines:
            self.road(s, x, y)
        elif t == RAIL and not self.rail_lines:
            self.rail(s, x, y, 0)
        elif t == PARKING:
            self.parking(s, x, y)
        elif t == PITCH:
            self.pitch_tile(s, x, y)
        elif t == POOL:
            self.pool(s, x, y)
        elif t == CEMETERY:
            self.graves(s, x, y)
        elif t == CONSTRUCTION:
            self.speckle(s, x, y, 0, [(120, 92, 62), (170, 140, 100)], 8)
            if rng.random() < 0.3:
                self.line(s, (110, 84, 56), (x + 0.2, y + 0.3), (x + 0.8, y + 0.3))

    def graves(self, s, x, y):
        """A churchyard or cemetery: tidy rows of headstones (pale stone, dark
        granite, now and then a cross) each with its shadow, inside a clipped hedge."""
        p, rng = self.p, self.rng
        for v in (0.22, 0.5, 0.78):
            for k in range(5):
                if rng.random() < 0.15:
                    continue                                    # a gap in the row
                sx, sy = p(x + 0.12 + k * 0.19, y + v)
                sx, sy = int(sx), int(sy)
                s.set_at((sx + 2, sy), (52, 84, 44))             # shadow on the grass
                r = rng.random()
                if r < 0.12:                                    # a cross
                    s.fill((214, 212, 204), (sx + 1, sy - 4, 1, 5))
                    s.fill((214, 212, 204), (sx, sy - 3, 3, 1))
                    continue
                face, side = ((62, 62, 68), (40, 40, 46)) if r < 0.32 else ((196, 194, 186), (138, 136, 130))
                s.fill(face, (sx, sy - 3, 1, 3))
                s.fill(side, (sx + 1, sy - 3, 1, 3))
                s.set_at((sx, sy - 4), mix(face, (255, 255, 255), 0.25))
        # a low hedge where the cemetery ends
        hedge, top = (30, 62, 34), (60, 104, 54)
        for (dx, dy), (a, b) in (((1, 0), ((x + 1, y), (x + 1, y + 1))), ((-1, 0), ((x, y), (x, y + 1))),
                                 ((0, 1), ((x, y + 1), (x + 1, y + 1))), ((0, -1), ((x, y), (x + 1, y)))):
            if self.tile(x + dx, y + dy) not in (CEMETERY, None):
                for z in (0, 1, 2, 3):
                    self.line(s, top if z == 3 else hedge, a, b, z)

    def map_edge(self, s, x, y, z, c):
        p = self.p
        for (dx, dy), ((ax, ay), (bx, by)), col in (((1, 0), ((1, 0), (1, 1)), DIRT_D),
                                                     ((0, 1), ((0, 1), (1, 1)), DIRT)):
            if self.tile(x + dx, y + dy) is None:
                a, b = p(x + ax, y + ay, z), p(x + bx, y + by, z)
                dd = EDGE + z
                self.quad(s, [a, b, (b[0], b[1] + dd), (a[0], a[1] + dd)], shade(c, 0.6))

    # ---- roads
    def road_conn(self, x, y):
        conn = set()
        for d in DIRS:
            nb = self.tile(x + d[0], y + d[1])
            if nb is None or nb in ROADLIKE:
                conn.add(d)
        return conn

    def road_surface(self, s, x, y, z):
        """Asphalt band(s) and markings for a road tile at height z."""
        rc = self.auxv(x, y) & 3 or 1
        conn = self.road_conn(x, y)
        hw = {1: 0.30, 2: 0.36, 3: 0.43}[rc]
        a0, a1 = 0.5 - hw, 0.5 + hw
        asph = ASPHALT_HW if rc == 3 else ASPHALT
        self.sub(s, x, y, z, asph, a0, a0, a1, a1)
        arms = {(1, 0): (a1, a0, 1, a1), (-1, 0): (0, a0, a0, a1),
                (0, 1): (a0, a1, a1, 1), (0, -1): (a0, 0, a1, a0)}
        for d in conn:
            self.sub(s, x, y, z, asph, *arms[d])

        white = (220, 220, 210)
        yellow = (226, 192, 60)
        straight_x = conn >= {(1, 0), (-1, 0)} and not ({(0, 1), (0, -1)} & conn)
        straight_y = conn >= {(0, 1), (0, -1)} and not ({(1, 0), (-1, 0)} & conn)
        # part of a wide (multi-tile) road? then no crossings / center lines
        wide = any(self.tile(x + ax, y + ay) in ROADLIKE and self.tile(x + bx, y + by) in ROADLIKE
                   and self.tile(x + ax + bx, y + ay + by) in ROADLIKE
                   for (ax, ay), (bx, by) in (((1, 0), (0, 1)), ((1, 0), (0, -1)),
                                              ((-1, 0), (0, 1)), ((-1, 0), (0, -1))))
        inter = len(conn) >= 3 and not wide
        if wide:
            # merge with neighbors into one roadway: fill the full tile
            self.sub(s, x, y, z, asph, 0, 0, 1, 1)
            for d, (u0, v0, u1, v1) in (((1, 0), (1, 0, 1, 1)), ((-1, 0), (0, 0, 0, 1)),
                                        ((0, 1), (0, 1, 1, 1)), ((0, -1), (0, 0, 1, 0))):
                if d not in conn:
                    self.line(s, SIDEWALK, (x + u0, y + v0), (x + u1, y + v1), z, 3)
            # lane dashes along the dominant direction
            if conn >= {(1, 0), (-1, 0)}:
                self.line(s, (210, 210, 200), (x + 0.2, y + 0.5), (x + 0.55, y + 0.5), z)
            elif conn >= {(0, 1), (0, -1)}:
                self.line(s, (210, 210, 200), (x + 0.5, y + 0.2), (x + 0.5, y + 0.55), z)
            return

        def center(u0, v0, u1, v1):
            if rc == 1:
                self.line(s, white, (x + u0, y + v0), (x + u0 + (u1 - u0) * 0.45, y + v0 + (v1 - v0) * 0.45), z)
            elif rc == 2:
                ox, oy = (0, 0.035) if v0 == v1 else (0.035, 0)
                self.line(s, yellow, (x + u0 - ox, y + v0 - oy), (x + u1 - ox, y + v1 - oy), z)
                self.line(s, yellow, (x + u0 + ox, y + v0 + oy), (x + u1 + ox, y + v1 + oy), z)
            else:
                for off in (-0.2, 0.2):
                    ox, oy = (0, off) if v0 == v1 else (off, 0)
                    self.line(s, white, (x + u0 + ox, y + v0 + oy),
                              (x + u0 + ox + (u1 - u0) * 0.4, y + v0 + oy + (v1 - v0) * 0.4), z)
                self.line(s, yellow, (x + u0, y + v0), (x + u1, y + v1), z)

        if straight_x:
            center(0.0, 0.5, 1.0, 0.5)
        elif straight_y:
            center(0.5, 0.0, 0.5, 1.0)
        else:
            for d in conn:
                if d == (1, 0):
                    center(a1, 0.5, 1.0, 0.5)
                elif d == (-1, 0):
                    center(0.0, 0.5, a0, 0.5)
                elif d == (0, 1):
                    center(0.5, a1, 0.5, 1.0)
                else:
                    center(0.5, 0.0, 0.5, a0)
        if inter and rc < 3 and z == 0:
            # crosswalks on each approach
            for d in conn:
                for k in range(int(hw * 2 / 0.09)):
                    w = a0 + 0.05 + k * 0.09
                    if w > a1 - 0.03:
                        break
                    if d[1] == 0:
                        u = a1 + 0.03 if d[0] > 0 else a0 - 0.13
                        self.line(s, white, (x + u, y + w), (x + u + 0.1, y + w), z)
                    else:
                        v = a1 + 0.03 if d[1] > 0 else a0 - 0.13
                        self.line(s, white, (x + w, y + v), (x + w, y + v + 0.1), z)

    def road(self, s, x, y):
        # sidewalk speckle + curb line, then asphalt
        self.speckle(s, x, y, 0, [(158, 156, 150), (186, 184, 176)], 3)
        self.road_surface(s, x, y, 0)

    def rail(self, s, x, y, z):
        nb = [d for d in DIRS if self.tile(x + d[0], y + d[1]) == RAIL]
        horiz = any(d[1] == 0 for d in nb) or not nb
        vert = any(d[0] == 0 for d in nb)
        tie, steel = (96, 70, 48), (190, 190, 196)
        if z:
            self.diamond(s, x, y, z, GRAVEL)
        if horiz:
            for i in range(5):
                u = 0.1 + i * 0.2
                self.line(s, tie, (x + u, y + 0.3), (x + u, y + 0.7), z, 2)
            for v in (0.4, 0.6):
                self.line(s, steel, (x, y + v), (x + 1, y + v), z)
        if vert:
            for i in range(5):
                v = 0.1 + i * 0.2
                self.line(s, tie, (x + 0.3, y + v), (x + 0.7, y + v), z, 2)
            for u in (0.4, 0.6):
                self.line(s, steel, (x + u, y), (x + u, y + 1), z)

    def bridge(self, s, x, y):
        if self.road_lines or self.rail_lines:
            return self.bridge_ribbon(s, x, y)
        return self.bridge_tile(s, x, y)

    def bridge_ribbon(self, s, x, y):
        """Raised deck following the real street line, clipped to this tile."""
        p = self.p
        z = 0           # street level: cars drive on it, no step at either end
        box = (x - 0.001, y - 0.001, x + 1.001, y + 1.001)
        roads = [(rc, pc, self.seg_meta.get((tuple(a), tuple(b)), (0, 0)))
                 for a, b, w, rc in self.seg_index.get((x, y), ())
                 for pc in clip_box([a, b], *box)]
        key = lambda q: (round(q[0], 2), round(q[1], 2))
        rails = [pc for a, b in self.rail_index.get((x, y), ()) if (key(a), key(b)) not in self.over.rail_prof
                 for pc in clip_box([a, b], *box)]
        if not roads and not rails:
            return
        deck = (120, 116, 110)
        for zz in range(WATER_Z, z):    # solid side face down to the water
            for rc, pc, _m in roads:
                self.ribbon(s, pc, ROAD_W[rc] + 0.14, shade(deck, 0.55), zz, caps=False)
            for pc in rails:
                self.ribbon(s, pc, 0.24, shade(deck, 0.55), zz, caps=False)
        for rc, pc, _m in roads:
            self.ribbon(s, pc, ROAD_W[rc] + 0.14, deck, z, caps=False)
        for pc in rails:
            self.ribbon(s, pc, 0.24, deck, z, caps=False)
            self.ties(s, pc, z)
            for off in (-0.07, 0.07):
                self.dashes(s, pc, off, 1, 1, (190, 190, 196), 0, z)
        for rc, pc, (ow, ln) in roads:
            self.ribbon(s, pc, ROAD_W[rc], ASPHALT_HW if rc == 3 else ASPHALT, z, caps=False)
            self.markings(s, rc, pc, ow, ln, 0, z)
        rail_c = (214, 214, 208)
        decks = [(pc[0], pc[-1], ROAD_W[rc] + 0.14) for rc, pc, _m in roads] + \
                [(pc[0], pc[-1], 0.24) for pc in rails]
        for j, (a, b, hw) in enumerate(decks):
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 1e-6:
                continue
            ux, uy = dx / L, dy / L
            for off in (-(hw - 0.02), hw - 0.02):
                n = max(1, int(L / 0.05))
                for i in range(n + 1):
                    x = a[0] + ux * L * i / n - uy * off
                    y = a[1] + uy * L * i / n + ux * off
                    if any(k != j and seg_dist(x, y, c, d) < w2 - 0.03
                           for k, (c, d, w2) in enumerate(decks)):
                        continue
                    sx, sy = p(x, y, z + 2)
                    s.fill(rail_c, (int(sx), int(sy), 1, 2))

    def bridge_tile(self, s, x, y):
        """Raised deck over water; called in the object pass."""
        p = self.p
        z = BRIDGE_Z
        is_rail = self.t[y][x] == RAIL
        deck = (120, 116, 110)
        # pier below the deck
        cx, cy = p(x + 0.5, y + 0.5, WATER_Z)
        s.fill((96, 92, 86), (int(cx) - 2, int(cy) - (z - WATER_Z), 4, z - WATER_Z))
        top = self.diamond(s, x, y, z, deck)
        # deck sides
        for (dx, dy), ((ax, ay), (bx, by)), f in (((1, 0), ((1, 0), (1, 1)), 0.6),
                                                   ((0, 1), ((0, 1), (1, 1)), 0.8)):
            nb = self.tile(x + dx, y + dy)
            if not (nb is not None and self.is_bridge(x + dx, y + dy)):
                a, b = p(x + ax, y + ay, z), p(x + bx, y + by, z)
                self.quad(s, [a, b, (b[0], b[1] + 3), (a[0], a[1] + 3)], shade(deck, f))
        if is_rail:
            self.rail(s, x, y, z)
        else:
            self.road_surface(s, x, y, z)
        # railings along the sides that are not continuing as bridge/road
        rail_c = (210, 210, 205)
        for d, (u0, v0, u1, v1) in (((1, 0), (1, 0, 1, 1)), ((-1, 0), (0, 0, 0, 1)),
                                    ((0, 1), (0, 1, 1, 1)), ((0, -1), (0, 0, 1, 0))):
            nb = self.tile(x + d[0], y + d[1])
            if nb is None or nb in ROADLIKE or nb == RAIL:
                continue
            a = p(x + u0, y + v0, z + 2)
            b = p(x + u1, y + v1, z + 2)
            pygame.draw.line(s, rail_c, a, b)
            for k in range(4):
                t = (k + 0.5) / 4
                q = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                pygame.draw.line(s, shade(rail_c, 0.7), q, (q[0], q[1] + 2))

    def parking(self, s, x, y):
        """Empty bays; City.park_cars fills them to suit the hour."""
        line_c = BAY_LINE
        for d, (u0, v0, u1, v1) in (((1, 0), (1, 0, 1, 1)), ((-1, 0), (0, 0, 0, 1)),
                                    ((0, 1), (0, 1, 1, 1)), ((0, -1), (0, 0, 1, 0))):
            if self.tile(x + d[0], y + d[1]) not in (PARKING, ROAD):
                self.line(s, SIDEWALK, (x + u0, y + v0), (x + u1, y + v1), 0, 2)
        for row in ((0.08, 0.36), (0.64, 0.92)):
            for k in range(7):
                u = 0.1 + k * 0.13
                self.line(s, line_c, (x + u, y + row[0]), (x + u, y + row[1]))
                if k < 6:
                    sx, sy = self.p(x + u + 0.065, y + (row[0] + row[1]) / 2)
                    self.spaces.append((int(sx), int(sy), x + u + 0.065, y + (row[0] + row[1]) / 2))

    def pitch_tile(self, s, x, y):
        a = self.auxv(x, y)
        if self.fields is not None:   # just the ground: field_marks draws the rest
            self.diamond(s, x, y, 0, {2: (64, 132, 104), 3: (176, 112, 74)}.get(a, (88, 160, 66)))
            return
        p = self.p
        same = lambda d: self.tile(x + d[0], y + d[1]) == PITCH and self.auxv(x + d[0], y + d[1]) == a
        white = (236, 236, 230)
        if a in (0, 1, 4):           # grass fields: mowing stripes
            self.sub(s, x, y, 0, (96, 170, 72), 0, 0, 0.5, 1)
            self.sub(s, x, y, 0, (84, 154, 64), 0.5, 0, 1, 1)
        elif a == 2:                 # tennis
            surf = (64, 132, 104) if (x // 3 + y // 3) % 3 else (184, 96, 64)
            self.diamond(s, x, y, 0, shade(surf, 0.85))
            self.sub(s, x, y, 0, surf, 0.12, 0.22, 0.88, 0.78)
            pts = [p(x + 0.12, y + 0.22), p(x + 0.88, y + 0.22), p(x + 0.88, y + 0.78), p(x + 0.12, y + 0.78)]
            pygame.draw.lines(s, white, True, pts)
            self.line(s, white, (x + 0.3, y + 0.5), (x + 0.7, y + 0.5))
            self.line(s, (40, 40, 40), (x + 0.5, y + 0.16), (x + 0.5, y + 0.84))
            return
        elif a == 3:                 # hard courts
            self.diamond(s, x, y, 0, (186, 116, 72))
            self.sub(s, x, y, 0, (60, 100, 150), 0.15, 0.15, 0.85, 0.85)
        elif a == 5:                 # running track
            self.diamond(s, x, y, 0, (176, 82, 60))
            for v in (0.25, 0.5, 0.75):
                self.line(s, (214, 150, 130), (x, y + v), (x + 1, y + v))
            return
        for d, (u0, v0, u1, v1) in (((1, 0), (1, 0, 1, 1)), ((-1, 0), (0, 0, 0, 1)),
                                    ((0, 1), (0, 1, 1, 1)), ((0, -1), (0, 0, 1, 0))):
            if not same(d):
                k = 0.06
                uu0, uu1 = (u0 - k if u0 else u0 + k), (u1 - k if u1 else u1 + k)
                vv0, vv1 = (v0 - k if v0 else v0 + k), (v1 - k if v1 else v1 + k)
                self.line(s, white, (x + uu0, y + vv0), (x + uu1, y + vv1))

    def on_field(self, gx, gy):
        for cx, cy, c, sn, hl, hw in self.marked:
            dx, dy = gx - cx, gy - cy
            if abs(dx * c + dy * sn) < hl and abs(-dx * sn + dy * c) < hw:
                return True
        return False

    def field_marks(self, s):
        """Every sports ground drawn from its real rectangle (center, length, width,
        angle): stripes, lines, courts, tracks.  Each is painted on a scrap picture
        and kept only where the ground is sports ground, so nothing spills onto the
        streets or buildings round it."""
        p = self.p
        white = (236, 236, 230)
        order = sorted(self.fields, key=lambda f: f[5] != 5)      # tracks under their infields
        self.marked = []
        centers = [(f[0], f[1]) for f in self.fields if f[5] != 5]
        for cx, cy, L, W, ang, sport, home in order:
            if self.tile(int(cx), int(cy)) != PITCH:
                continue
            c, sn = math.cos(ang), math.sin(ang)
            self.marked.append((cx, cy, c, sn, L / 2 + 0.12, W / 2 + 0.12))

            def g(u, v):
                return cx + u * c - v * sn, cy + u * sn + v * c
            corners = [g(su * L / 2, sv * W / 2) for su, sv in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
            xs = [q[0] for q in corners]
            ys = [q[1] for q in corners]
            tx0, tx1 = max(0, int(min(xs))), min(self.n - 1, int(max(xs)))
            ty0, ty1 = max(0, int(min(ys))), min(self.n - 1, int(max(ys)))
            scr = [p(x, y) for x, y in ((tx0, ty0), (tx1 + 1, ty0), (tx0, ty1 + 1), (tx1 + 1, ty1 + 1))]
            left = int(min(q[0] for q in scr)) - 1
            top = int(min(q[1] for q in scr)) - 1
            w = int(max(q[0] for q in scr)) - left + 2
            h = int(max(q[1] for q in scr)) - top + 2
            art = pygame.Surface((w, h), pygame.SRCALPHA)
            mask = pygame.Surface((w, h), pygame.SRCALPHA)
            for ty in range(ty0, ty1 + 1):
                for tx in range(tx0, tx1 + 1):
                    if self.t[ty][tx] in (PITCH, PARK, GRASS):    # a field may run onto lawn
                        pygame.draw.polygon(mask, (255, 255, 255, 255),
                                            [(q[0] - left, q[1] - top) for q in
                                             (p(tx, ty), p(tx + 1, ty), p(tx + 1, ty + 1), p(tx, ty + 1))])

            def at(u, v):
                q = p(*g(u, v))
                return (q[0] - left, q[1] - top)

            def box(u0, v0, u1, v1, col, fill=True):
                pts = [at(u0, v0), at(u1, v0), at(u1, v1), at(u0, v1)]
                if fill:
                    pygame.draw.polygon(art, col, pts)
                else:
                    pygame.draw.lines(art, col, True, pts)

            def line(u0, v0, u1, v1, col=white):
                pygame.draw.line(art, col, at(u0, v0), at(u1, v1))

            def ring(u, v, r, col=white, fill=False, k=20):
                pts = [at(u + r * math.cos(i * 2 * math.pi / k), v + r * math.sin(i * 2 * math.pi / k))
                       for i in range(k)]
                if fill:
                    pygame.draw.polygon(art, col, pts)
                else:
                    pygame.draw.lines(art, col, True, pts)

            def oval(l, wd, col, fill=True):
                """A running-track shape: straights l - wd long, round ends."""
                r, half = wd / 2, max(0.0, (l - wd) / 2)
                pts = [at(half + r * math.sin(i * math.pi / 12), -r * math.cos(i * math.pi / 12))
                       for i in range(13)]
                pts += [at(-half - r * math.sin(i * math.pi / 12), r * math.cos(i * math.pi / 12))
                        for i in range(13)]
                if fill:
                    pygame.draw.polygon(art, col, pts)
                else:
                    pygame.draw.lines(art, col, True, pts)

            def grass(l, wd):
                strips = max(2, round(l / 0.45))
                for i in range(strips):
                    u0 = -l / 2 + l * i / strips
                    box(u0, -wd / 2, u0 + l / strips, wd / 2,
                        (98, 172, 74) if i % 2 else (84, 154, 64))

            def football(l, wd):
                m = min(0.1, 0.05 * wd)
                hl, hw = l / 2 - m, wd / 2 - m
                box(-hl, -hw, hl, hw, white, False)
                if wd < 0.55:
                    return
                line(0, -hw, 0, hw)
                if wd >= 1.0:
                    ring(0, 0, min(0.46, 0.14 * wd))
                if l >= 2.5 and wd >= 1.6:
                    d, bw = min(0.82, 0.16 * l), min(1.0, 0.3 * wd)
                    box(-hl, -bw, -hl + d, bw, white, False)
                    box(hl - d, -bw, hl, bw, white, False)

            def courts(cl, cw, surround, court, net):
                """A block of courts, laid along whichever way fits them best."""
                fits = []
                for along in (True, False):
                    a, b = (L, W) if along else (W, L)
                    m, k = max(1, round(a / cl)), max(1, round(b / cw))
                    fits.append((abs(a / cl - m) + abs(b / cw - k), along, m, k))
                _e, along, m, k = min(fits)
                box(-L / 2, -W / 2, L / 2, W / 2, surround)
                for i in range(m):
                    for j in range(k):
                        if along:
                            u0, u1 = -L / 2 + L * i / m, -L / 2 + L * (i + 1) / m
                            v0, v1 = -W / 2 + W * j / k, -W / 2 + W * (j + 1) / k
                        else:
                            v0, v1 = -W / 2 + W * i / m, -W / 2 + W * (i + 1) / m
                            u0, u1 = -L / 2 + L * j / k, -L / 2 + L * (j + 1) / k
                        mu, mv = (u0 + u1) / 2, (v0 + v1) / 2
                        du, dv = (u1 - u0) / 2, (v1 - v0) / 2
                        long_u = (du >= dv)
                        fu, fv = (0.68, 0.62) if long_u else (0.62, 0.68)
                        box(mu - du * fu, mv - dv * fv, mu + du * fu, mv + dv * fv, court)
                        box(mu - du * fu, mv - dv * fv, mu + du * fu, mv + dv * fv, white, False)
                        if long_u:
                            line(mu, mv - dv * fv, mu, mv + dv * fv, net)
                        else:
                            line(mu - du * fu, mv, mu + du * fu, mv, net)

            if sport == 1:
                grass(L, W)
                football(L, W)
            elif sport == 0:                          # some other game: just its edge
                grass(L, W)
                m = min(0.1, 0.05 * W)
                box(-L / 2 + m, -W / 2 + m, L / 2 - m, W / 2 - m, white, False)
            elif sport == 6:                          # riding arena: sand and a rail
                box(-L / 2, -W / 2, L / 2, W / 2, (196, 176, 136))
                m = min(0.08, 0.04 * W)
                box(-L / 2 + m, -W / 2 + m, L / 2 - m, W / 2 - m, (236, 226, 206), False)
            elif sport == 4:
                grass(L, W)
                side = min(L, W)
                b = min(1.37, 0.32 * side)
                dirt = (190, 140, 90)
                if home >= 0:
                    su, sv = ((-1, -1), (1, -1), (1, 1), (-1, 1))[home]
                    hu, hv = su * L / 2, sv * W / 2

                    def hp(du, dv):     # du, dv: distance in from home along each foul line
                        return hu - su * du, hv - sv * dv
                    pts = [at(*hp(0, 0))] + [at(*hp(1.45 * b * math.cos(t), 1.45 * b * math.sin(t)))
                                             for t in [i * math.pi / 24 for i in range(13)]]
                    pygame.draw.polygon(art, dirt, pts)
                    inner = [at(*hp(0.12, 0.12)), at(*hp(b - 0.1, 0.12)), at(*hp(b - 0.1, b - 0.1)),
                             at(*hp(0.12, b - 0.1))]
                    pygame.draw.polygon(art, (98, 172, 74), inner)
                    # the outfield edge: a dirt warning track from one foul line to the
                    # other, open where two diamonds share an outfield
                    others = [f for f in self.fields if f[5] == 4 and (f[0], f[1]) != (cx, cy)]
                    far = side * 0.95
                    prev = None
                    for i in range(25):
                        t = i * math.pi / 48
                        q = hp(far * math.cos(t), far * math.sin(t))
                        gx, gy = g(*q)
                        shared = any(abs((gx - f[0]) * math.cos(f[4]) + (gy - f[1]) * math.sin(f[4])) < f[2] / 2 and
                                     abs(-(gx - f[0]) * math.sin(f[4]) + (gy - f[1]) * math.cos(f[4])) < f[3] / 2
                                     for f in others)
                        if prev and not shared:
                            pygame.draw.line(art, dirt, at(*prev), at(*q), 2)
                        prev = None if shared else q
                    pygame.draw.line(art, white, at(*hp(0, 0)), at(*hp(side * 0.95, 0)))
                    pygame.draw.line(art, white, at(*hp(0, 0)), at(*hp(0, side * 0.95)))
                    for q in (hp(b, 0), hp(b, b), hp(0, b), hp(0.05, 0.05)):
                        sx, sy = at(*q)
                        art.fill(white, (int(sx), int(sy), 2, 1))
                else:                    # no telling where home is: an infield in the middle,
                    r = b * 0.62         # squared to the map so it shows as a diamond
                    ox, oy = cx - math.floor(cx), cy - math.floor(cy)

                    def mp(gx, gy):
                        q = p(math.floor(cx) + ox + gx, math.floor(cy) + oy + gy)
                        return (q[0] - left, q[1] - top)
                    pygame.draw.polygon(art, dirt, [mp(-r, -r), mp(r, -r), mp(r, r), mp(-r, r)])
                    r2 = r * 0.62
                    pygame.draw.polygon(art, (98, 172, 74), [mp(-r2, -r2), mp(r2, -r2), mp(r2, r2), mp(-r2, r2)])
                    mx_, my_ = mp(0, 0)
                    art.fill(dirt, (int(mx_) - 1, int(my_), 3, 1))
                    for q in (mp(-r * 0.8, -r * 0.8), mp(r * 0.8, -r * 0.8), mp(r * 0.8, r * 0.8),
                              mp(-r * 0.8, r * 0.8)):
                        art.fill(white, (int(q[0]), int(q[1]), 2, 1))
            elif sport == 2:
                clay = (int(cx * 7 + cy * 3) % 3 == 0)
                courts(1.8, 0.9, (64, 132, 104) if not clay else (176, 92, 62),
                       (88, 150, 112) if not clay else (196, 108, 72), (40, 40, 40))
            elif sport == 3:
                courts(1.6, 0.9, (176, 112, 74), (60, 100, 150), white)
            elif sport == 5:
                red, lane = (176, 82, 60), (214, 150, 130)
                if W < 1.5:                          # a straight sprint track
                    box(-L / 2, -W / 2, L / 2, W / 2, red)
                    for f in (0.25, 0.5, 0.75):
                        line(-L / 2, -W / 2 + W * f, L / 2, -W / 2 + W * f, lane)
                else:
                    tw = min(0.42, 0.11 * W)
                    oval(L, W, red)
                    oval(L - tw * 0.66, W - tw * 0.66, lane, False)
                    oval(L - tw * 1.33, W - tw * 1.33, lane, False)
                    il, iw = L - 2 * tw, W - 2 * tw
                    oval(il, iw, (88, 160, 66))
                    if not any(abs((qx - cx) * c + (qy - cy) * sn) < il / 2 and
                               abs(-(qx - cx) * sn + (qy - cy) * c) < iw / 2 for qx, qy in centers):
                        fl, fw = min(il - iw * 0.5, iw * 1.6), iw * 0.8
                        grass(fl, fw)
                        football(fl, fw)
            art.blit(mask, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
            s.blit(art, (left, top))

    def pitch_overlays(self, s):
        """Center circles / baseball diamonds, drawn once per pitch area."""
        if self.fields is not None:
            self.field_marks(s)
            return
        seen = set()
        p = self.p
        for y in range(self.n):
            for x in range(self.n):
                if self.t[y][x] != PITCH or (x, y) in seen:
                    continue
                a = self.aux[y][x]
                comp, stack = [], [(x, y)]
                seen.add((x, y))
                while stack:
                    cx, cy = stack.pop()
                    comp.append((cx, cy))
                    for dx, dy in DIRS:
                        nx, ny = cx + dx, cy + dy
                        if (nx, ny) not in seen and self.tile(nx, ny) == PITCH and self.aux[ny][nx] == a:
                            seen.add((nx, ny))
                            stack.append((nx, ny))
                if len(comp) < 4:
                    continue
                mx = sum(c[0] for c in comp) / len(comp) + 0.5
                my = sum(c[1] for c in comp) / len(comp) + 0.5
                xs = [c[0] for c in comp]
                ys = [c[1] for c in comp]
                white = (236, 236, 230)
                if a in (0, 1):
                    r = min(1.2, 0.18 * min(max(xs) - min(xs) + 1, max(ys) - min(ys) + 1))
                    pts = [p(mx + r * math.cos(t), my + r * math.sin(t)) for t in
                           [i * math.pi / 10 for i in range(20)]]
                    pygame.draw.lines(s, white, True, pts)
                    if max(xs) - min(xs) >= max(ys) - min(ys):
                        self.line(s, white, (mx, min(ys) + 0.06), (mx, max(ys) + 0.94))
                    else:
                        self.line(s, white, (min(xs) + 0.06, my), (max(xs) + 0.94, my))
                elif a == 4:
                    r = min(1.6, 0.3 * math.sqrt(len(comp)))
                    dirt = (190, 140, 90)
                    pts = [p(mx, my - r), p(mx + r, my), p(mx, my + r), p(mx - r, my)]
                    pygame.draw.polygon(s, dirt, pts)
                    r2 = r * 0.55
                    pygame.draw.polygon(s, (96, 170, 72), [p(mx, my - r2), p(mx + r2, my), p(mx, my + r2),
                                                           p(mx - r2, my)])
                    for q in (p(mx, my - r * 0.78), p(mx + r * 0.78, my), p(mx, my + r * 0.78),
                              p(mx - r * 0.78, my)):
                        s.fill(white, (int(q[0]), int(q[1]), 2, 1))

    def pool(self, s, x, y):
        same = lambda d: self.tile(x + d[0], y + d[1]) == POOL
        x0 = 0.0 if same((-1, 0)) else 0.15
        x1 = 1.0 if same((1, 0)) else 0.85
        y0 = 0.0 if same((0, -1)) else 0.15
        y1 = 1.0 if same((0, 1)) else 0.85
        self.sub(s, x, y, -1, (70, 180, 214), x0, y0, x1, y1)
        for _ in range(2):
            sx, sy = self.p(x + self.rng.uniform(x0 + .1, x1 - .1), y + self.rng.uniform(y0 + .1, y1 - .1), -1)
            pygame.draw.line(s, (170, 230, 245), (int(sx) - 1, int(sy)), (int(sx) + 1, int(sy)))

    def pier(self, s, x, y):
        p = self.p
        z = 1
        wood = (146, 110, 74)
        for (dx, dy), ((ax, ay), (bx, by)), f in (((1, 0), ((1, 0), (1, 1)), 0.55),
                                                   ((0, 1), ((0, 1), (1, 1)), 0.7)):
            if self.tile(x + dx, y + dy) != PIER:
                a, b = p(x + ax, y + ay, z), p(x + bx, y + by, z)
                self.quad(s, [a, b, (b[0], b[1] + 4), (a[0], a[1] + 4)], shade(wood, f))
        self.diamond(s, x, y, z, wood)
        for i in range(1, 5):
            self.line(s, shade(wood, 0.8), (x + i * 0.2, y), (x + i * 0.2, y + 1), z)

    # ============================================================ buildings
    def components(self):
        """Group building tiles into buildings: by OSM id when available,
        otherwise by adjacent tiles of the same zone and height."""
        n = self.n
        comp = [[-1] * n for _ in range(n)]
        info = []
        bids = self.bids
        for y in range(n):
            for x in range(n):
                t = self.t[y][x]
                if t not in BUILDING or comp[y][x] >= 0:
                    continue
                key = (bids[y][x] if bids else 0) or (t, self.h[y][x])
                cid = len(info)
                stack = [(x, y)]
                comp[y][x] = cid
                tiles = []
                while stack:
                    cx, cy = stack.pop(0)
                    tiles.append((cx, cy))
                    if len(tiles) >= 12 and not (bids and bids[y][x]):
                        continue
                    for dx, dy in DIRS:
                        nx, ny = cx + dx, cy + dy
                        if 0 <= nx < n and 0 <= ny < n and comp[ny][nx] < 0 and \
                                self.t[ny][nx] in BUILDING and \
                                ((bids[ny][nx] if bids else 0) or (self.t[ny][nx], self.h[ny][nx])) == key:
                            comp[ny][nx] = cid
                            stack.append((nx, ny))
                rec = self.brecs[bids[y][x]] if (bids and self.brecs and bids[y][x]) else None
                info.append(self.describe(t, self.h[y][x], tiles, rec, cid))
        # A church mapped in parts (nave, transepts, tower...) is one church: of the
        # church buildings that touch, only the tallest -- the tower -- gets a spire.
        seen = set()
        for cid, b in enumerate(info):
            if b.get("kind") != "church" or cid in seen:
                continue
            group, todo = [], [cid]
            seen.add(cid)
            while todo:
                c = todo.pop()
                group.append(c)
                for x, y in info[c]["tiles"]:
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            nx, ny = x + dx, y + dy
                            if 0 <= nx < n and 0 <= ny < n:
                                o = comp[ny][nx]
                                if o >= 0 and o not in seen and info[o].get("kind") == "church":
                                    seen.add(o)
                                    todo.append(o)
            top = max(group, key=lambda c: (info[c]["levels"], -info[c]["size"]))
            main = info[max(group, key=lambda c: info[c]["size"])]
            for c in group:
                info[c]["spire"] = c == top
                info[c]["walls"], info[c]["roof"] = main["walls"], main["roof"]   # one church, one stone
        return comp, info

    def pick_tall(self, info):
        """The few towers with colored light around the top, and those with a red
        warning light: the tallest first, none close to another."""
        for what, least, gap, most in (("crown", 18, 16, 9), ("warn", 22, 9, 40)):
            chosen = []
            for b in sorted((b for b in info if b["kind"] == "tower" and b["levels"] >= least),
                            key=lambda b: (-b["levels"], b["center"])):
                x, y = b["center"]
                if all(math.hypot(x - qx, y - qy) >= gap for qx, qy in chosen):
                    chosen.append((x, y))
                    b[what] = 1 + (len(chosen) - 1) % 4
                    if len(chosen) == most:
                        break

    def nearby_levels(self, mx, my, r=15):
        """Median mapped height (levels) of the buildings within r tiles (300 m),
        or None if fewer than 4 nearby buildings have a mapped height.  Works the
        same anywhere: unmapped buildings take after their mapped neighbors."""
        if getattr(self, "_known", None) is None:
            self._known = {}
            bids, recs = self.bids, self.brecs
            acc = {}
            if bids and recs:
                for y in range(self.n):
                    for x in range(self.n):
                        b = bids[y][x]
                        if b and recs[b] and recs[b].get("lv"):
                            a_ = acc.setdefault(b, [0, 0, 0])
                            a_[0] += x; a_[1] += y; a_[2] += 1
            for b, (sx, sy, k) in acc.items():
                cx, cy = sx / k, sy / k
                self._known.setdefault((int(cx) // 8, int(cy) // 8), []).append((cx, cy, recs[b]["lv"]))
        found = []
        for cx in range(int(mx - r) // 8, int(mx + r) // 8 + 1):
            for cy in range(int(my - r) // 8, int(my + r) // 8 + 1):
                for x, y, lv in self._known.get((cx, cy), ()):
                    d2 = (x - mx) ** 2 + (y - my) ** 2
                    if d2 <= r * r:
                        found.append((d2, lv))
        if len(found) < 4:
            return None
        # the 8 nearest mapped buildings; a bit under their median, because the
        # buildings people bother to map heights for skew tall
        vals = sorted(lv for _, lv in sorted(found)[:8])
        return vals[int(len(vals) * 0.4)]

    def local_density(self, mx, my, r=3):
        n, cnt, tot = self.n, 0, 0
        for y in range(max(0, int(my) - r), min(n, int(my) + r + 1)):
            for x in range(max(0, int(mx) - r), min(n, int(mx) + r + 1)):
                tot += 1
                cnt += self.t[y][x] in BUILDING
        return cnt / tot if tot else 0

    def describe(self, zone, h, tiles, rec, cid):
        rng = random.Random(f"{self.name}:{cid}")
        b = {"zone": zone, "tiles": tiles, "size": len(tiles)}
        xs = [t[0] for t in tiles]
        ys = [t[1] for t in tiles]
        b["bbox"] = (min(xs), min(ys), max(xs), max(ys))
        b["rect"] = (max(xs) - min(xs) + 1) * (max(ys) - min(ys) + 1) == len(tiles)
        b["last"] = max(tiles, key=lambda t: (t[0] + t[1], t[0]))
        b["first"] = min(tiles, key=lambda t: (t[0] + t[1], t[0]))
        mx = sum(xs) / len(xs)
        my = sum(ys) / len(ys)
        b["center"] = min(tiles, key=lambda t: (t[0] - mx) ** 2 + (t[1] - my) ** 2)
        kind = rec.get("kind") if rec else None
        lv = (rec or {}).get("lv") or h
        guessed = not lv
        near = self.nearby_levels(mx, my) if guessed and zone in (RES, COM) and not kind else None
        # a big shop on one floor: supermarket, furniture store, warehouse club.  (In the
        # middle of a city one with no mapped height is as tall as its neighbors.)
        store = bool(rec and rec.get("shop")) and zone == COM and not kind and len(tiles) >= 8 and \
            (near is None or near < 3.5 if guessed else lv <= 2)
        if store:
            lv = 2
        elif guessed and zone in (RES, COM) and not kind and self.country(mx, my):
            # out in open country the nearest mapped heights may be the town's: a farmhouse
            lv = rng.choice((1.6, 2, 2, 2.5))
        elif guessed and near:
            # like the neighbors whose heights are mapped (Copacabana's towers,
            # a street of row houses), give or take
            lv = max(1.6, round(near * rng.uniform(0.75, 1.2), 1))
        elif guessed:
            dense = self.local_density(mx, my)
            if kind in ("church", "mosque", "temple"):
                lv = 4
            elif kind == "stadium":
                lv = 5
            elif zone == RES and dense > 0.5:
                lv = rng.choice((3, 4, 5, 5, 6, 7))     # packed blocks: apartments, not cottages
            elif zone == RES:
                lv = rng.choice((2, 2, 3, 3, 4, 5)) if len(tiles) > 3 else rng.choice((1.6, 2, 2))
            elif zone == COM:
                lv = rng.choice((3, 4, 4, 5, 5, 6, 7))
            elif zone == IND:
                lv = rng.choice((1, 2, 2, 3))
            else:
                lv = rng.choice((2, 3, 4))
        b["levels"] = lv
        b["px"] = level_px(lv)
        wall = tame(rec["wall"]) if rec and rec.get("wall") else None
        roof = tame(rec["roof"]) if rec and rec.get("roof") else None
        shape = (rec or {}).get("shape")

        if kind in ("church", "mosque", "temple"):
            b["kind"] = kind
            b["walls"] = wall or rng.choice(STONE)
            b["roof"] = roof or ((96, 160, 140) if kind == "mosque" else rng.choice(((90, 90, 100), (96, 150, 130),
                                                                                   (150, 70, 50))))
        elif kind == "stadium":
            b["kind"] = "stadium"
            b["walls"] = wall or (200, 200, 196)
            b["roof"] = roof or (180, 180, 176)
        elif store:
            b["kind"] = "store"
            b["walls"] = wall or rng.choice(STORE_WALLS)
            b["roof"] = roof or rng.choice(((196, 194, 186), (178, 178, 174), (206, 200, 186)))
            b["band"] = rng.choice(AWNINGS)
        elif kind in ("hospital", "station", "greenhouse", "garage"):
            b["kind"] = kind
            b["walls"] = wall or {"hospital": (236, 236, 232), "station": rng.choice(STONE),
                                  "greenhouse": (170, 210, 190), "garage": (160, 160, 156)}[kind]
            b["roof"] = roof or {"hospital": (200, 200, 196), "station": (150, 170, 180),
                                 "greenhouse": (190, 226, 210), "garage": (130, 130, 128)}[kind]
        elif zone == RES and lv <= 2.6 and (self.dry == 2 or self.dry and self.hot) and not shape:
            b["kind"] = "house"                 # hot dry country: flat roofs, earth and stone
            b["walls"] = wall or rng.choice(EARTH_WALLS)
            b["roof"] = roof or shade(b["walls"], 0.88)
            b["flat"] = True
        elif zone == RES and lv <= 2.6:
            b["kind"] = "house"
            b["walls"] = wall or rng.choice(RES_WALLS)
            b["roof"] = roof or rng.choice(RES_ROOFS)
        elif zone == RES:
            b["kind"] = "apt"
            b["walls"] = wall or rng.choice(BRICK + STONE[:2])
            b["roof"] = roof or shade(b["walls"], 0.75)
        elif zone == COM and (guessed or (lv < 8 and rng.random() < 0.75)):
            b["kind"] = "apt"
            b["walls"] = wall or rng.choice(BRICK + STONE)
            b["roof"] = roof or rng.choice([shade(b["walls"], 0.75), (150, 70, 50), (120, 110, 100)])
            b["shops"] = True
        elif zone == COM:
            b["kind"] = "tower"
            b["walls"] = wall or rng.choice(COM_WALLS)
            b["roof"] = roof or mix(b["walls"], (120, 120, 120), 0.5)
        elif zone == IND:
            b["kind"] = "ind"
            b["walls"] = wall or rng.choice(IND_WALLS)
            b["roof"] = roof or shade(b["walls"], 0.82)
        else:
            b["kind"] = "civic"
            b["walls"] = wall or rng.choice(STONE)
            b["roof"] = roof or rng.choice(CIVIC_ROOFS)
        # soften OSM colors a touch so they sit in the palette
        if wall:
            b["walls"] = mix(b["walls"], (170, 168, 160), 0.15)

        pitched = shape in ("gabled", "hipped", "pyramidal", "gambrel", "saltbox", "half-hipped",
                            "side_hipped", "mansard", "round") or \
            (shape is None and b["kind"] in ("house", "church") and not b.get("flat"))
        if b["kind"] == "house" and not b["rect"] and not b.get("flat"):
            b["roofmode"] = "tilehip"
        elif pitched and b["rect"] and b["size"] <= 40:
            b["roofmode"] = "hip" if shape in ("hipped", "pyramidal", "half-hipped", "side_hipped") \
                or (shape is None and b["kind"] == "house" and rng.random() < 0.5) else "gable"
        elif shape in ("dome", "onion") or b["kind"] == "mosque":
            b["roofmode"] = "dome"
        elif shape == "mansard":
            b["roofmode"] = "mansard"
        else:
            b["roofmode"] = "flat"
        if rec and rec.get("rotunda"):
            b["rotunda"], b["roofmode"] = rec["rotunda"], "dome"
            b["walls"], b["roof"] = wall or (228, 224, 214), roof or (214, 210, 200)
        b["lit"] = rng.uniform(0.05, 0.35)
        b["rng"] = rng
        return b

    def windows(self, s, a, b, h, wall, lit_p, rng, step_y=3, kind="tower", start=4):
        """Rows of windows up a wall.  start: height of the lowest row, or a function
        giving it for each column (pixels from the left end of the wall)."""
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        n = int(abs(dx))
        if n < 4 or h < 6:
            return
        sgn = 1 if dx > 0 else -1
        dark = shade(wall, 0.55) if kind != "tower" else mix(shade(wall, 0.6), (40, 60, 90), 0.4)
        lit = (250, 230, 150)
        for i in range(2, n - 1, 3):
            fx = a[0] + sgn * i
            fy = a[1] + dy * i / abs(dx)
            yy = start(i) if callable(start) else start
            while yy < h - 2:
                s.fill(lit if rng.random() < lit_p else dark, (int(fx), int(fy - yy - 2), 1, 2))
                yy += step_y

    def building(self, s, x, y, comp, info):
        cid = comp[y][x]
        b = info[cid]
        if b.get("rotunda"):
            if (x, y) == b["last"]:
                self.rotunda(s, b)
            return
        p = self.p
        rng = b["rng"]
        h = b["px"]
        kind = b["kind"]

        def same(nx, ny):
            return 0 <= nx < self.n and 0 <= ny < self.n and comp[ny][nx] == cid

        ins = 0.14 if kind != "house" else 0.2
        x0 = 0.0 if same(x - 1, y) else ins
        x1 = 1.0 if same(x + 1, y) else 1 - ins
        y0 = 0.0 if same(x, y - 1) else ins
        y1 = 1.0 if same(x, y + 1) else 1 - ins
        wall = b["walls"]
        left_c = wall
        right_c = shade(wall, 0.72)
        top_c = b["roof"] if kind != "tower" else shade(wall, 1.12)

        lf = [p(x + x0, y + y1), p(x + x1, y + y1), p(x + x1, y + y1, h), p(x + x0, y + y1, h)]
        rf = [p(x + x1, y + y0), p(x + x1, y + y1), p(x + x1, y + y1, h), p(x + x1, y + y0, h)]
        self.quad(s, lf, left_c)
        self.quad(s, rf, right_c)
        wr = random.Random(hash((self.name, x, y)))
        win_kind = {"tower": "tower", "apt": "apt", "civic": "apt", "hospital": "apt",
                    "church": None, "mosque": None, "temple": None, "stadium": None,
                    "station": "apt", "greenhouse": None, "garage": None, "ind": None, "store": None,
                    "house": None}[kind]
        for face, visible, col, litf in ((lf, not same(x, y + 1), left_c, 1.0),
                                         (rf, not same(x + 1, y), right_c, 0.7)):
            if not visible:
                continue
            if win_kind:
                start = 4
                if b.get("shops") and self.near_road(x, y):
                    start = self.shopfronts(s, x, y, b, face, col, face is rf)
                self.windows(s, face[0], face[1], h, col, b["lit"] * litf, wr,
                             3 if win_kind == "tower" else 4, win_kind, start)
                self.neon_sign(s, x, y, b, face, h, wr)
                if kind == "tower":
                    ox, oy = self.org
                    (ax, ay), (bx, by) = face[0], face[1]
                    line = [int(ax) + ox, int(ay) + oy, int(bx) + ox, int(by) + oy]
                    if b.get("crown"):                          # colored light around the top at night
                        self.life.setdefault("strips", []).append([*line, int(h), x + y + 1, b["crown"]])
                    if self.near_road(x, y):                    # a bright lobby
                        self.life.setdefault("strips", []).append([*line, 0, x + y + 1, 0])
            elif kind == "store":
                # plain walls with a painted band, and a wide glass entrance in the middle
                (ax, ay), (bx, by) = face[0], face[1]
                band = b["band"] if face is lf else shade(b["band"], 0.8)
                pygame.draw.line(s, band, (ax, ay - h + 2), (bx, by - h + 2), 2)
                if (x == b["center"][0]) if face is lf else (y == b["center"][1]):
                    n = int(abs(bx - ax))
                    for i in range(2, n - 2):
                        fx, fy = int(ax + (bx - ax) * i / n), int(ay + (by - ay) * i / n)
                        s.fill(band, (fx, fy - 6, 1, 2))
                        s.fill(shade(col, 0.45) if i % 4 == 0 else SHOP_GLASS, (fx, fy - 4, 1, 4))
            elif kind == "garage":
                for k in range(4, int(h) - 1, 5):
                    pygame.draw.line(s, (60, 60, 64), (face[0][0], face[0][1] - k), (face[1][0], face[1][1] - k), 2)
            elif kind in ("church", "mosque", "temple", "civic"):
                # tall arched windows
                dx = face[1][0] - face[0][0]
                for i in range(3, int(abs(dx)) - 2, 5):
                    fx = face[0][0] + (i if dx > 0 else -i)
                    fy = face[0][1] + (face[1][1] - face[0][1]) * i / abs(dx)
                    s.fill(shade(col, 0.5), (int(fx), int(fy - h * 0.75), 1, int(h * 0.5)))
            elif kind == "house":
                mx, my = ((face[0][0] + face[1][0]) / 2, (face[0][1] + face[1][1]) / 2)
                s.fill((70, 60, 50) if face is lf else shade(right_c, 0.6), (int(mx) - 1, int(my) - 5, 2, 4))
                for f in (0.24, 0.8):
                    wx = int(face[0][0] + (face[1][0] - face[0][0]) * f) - 1
                    wy = int(face[0][1] + (face[1][1] - face[0][1]) * f) - 5
                    s.fill(HOUSE_WINDOW, (wx, wy, 2, 2))
                    self.life.setdefault("homes", []).append([wx + self.org[0], wy + self.org[1]])
            elif kind == "stadium":
                for k in range(3, int(h) - 1, 3):
                    pygame.draw.line(s, shade(col, 0.82), (face[0][0], face[0][1] - k), (face[1][0], face[1][1] - k))

        mode = b["roofmode"]
        if mode == "tilehip":
            self.tile_hip(s, x, y, x0, y0, x1, y1, h, b["roof"])
        elif mode in ("gable", "hip"):
            pass   # whole-building roof drawn after the last tile
        else:
            top = [p(x + x0, y + y0, h), p(x + x1, y + y0, h), p(x + x1, y + y1, h), p(x + x0, y + y1, h)]
            self.quad(s, top, top_c)
            if not same(x, y + 1):
                pygame.draw.line(s, shade(top_c, 1.2), top[3], top[2])
            if not same(x + 1, y):
                pygame.draw.line(s, shade(top_c, 0.85), top[1], top[2])
            if not same(x, y - 1):
                pygame.draw.line(s, shade(top_c, 0.8), top[0], top[1])
            if not same(x - 1, y):
                pygame.draw.line(s, shade(top_c, 0.8), top[0], top[3])
            if mode == "mansard":
                inner = [p(x + x0 + (0.12 if x0 else 0), y + y0 + (0.12 if y0 else 0), h + 3),
                         p(x + x1 - (0.12 if x1 < 1 else 0), y + y0 + (0.12 if y0 else 0), h + 3),
                         p(x + x1 - (0.12 if x1 < 1 else 0), y + y1 - (0.12 if y1 < 1 else 0), h + 3),
                         p(x + x0 + (0.12 if x0 else 0), y + y1 - (0.12 if y1 < 1 else 0), h + 3)]
                self.quad(s, inner, shade(top_c, 1.15))
            self.roof_details(s, x, y, b, h, top_c, wall)

        for face, t, w, rail in self.arches().get((x, y), ()):
            self.arch(s, x, y, face, t, w, h, rail)
        if kind == "church" and (x, y) == b["first"] and b.get("spire", True):
            self.spire(s, x + 0.5, y + 0.5, h, b)
        if kind == "mosque" and (x, y) == b["first"] and b["size"] > 1:
            self.minaret(s, x + 0.3, y + 0.3, h, b)
        if (x, y) == b["last"]:
            if mode in ("gable", "hip"):
                self.big_roof(s, b, mode)
            if mode == "dome" or (kind == "church" and b["size"] >= 12 and mode == "flat"):
                cx, cy = b["center"]
                self.dome(s, cx + 0.5, cy + 0.5, h, min(12, 4 + 1.6 * math.sqrt(b["size"])), b["roof"])
            if kind == "hospital":
                cx, cy = b["center"]
                sx, sy = p(cx + 0.5, cy + 0.5, h)
                s.fill((210, 40, 40), (int(sx) - 3, int(sy) - 1, 7, 2))
                s.fill((210, 40, 40), (int(sx) - 1, int(sy) - 3, 2, 6))

    def arches(self):
        """Where a covered street runs in under a building through one of the two
        walls we see (the x+1 and y+1 sides): {tile: [(face, place along it, half width)]}."""
        if getattr(self, "_arches", None) is not None:
            return self._arches
        self._arches = {}
        cov = {tuple(c) for c in self.data.get("covered", ())}
        if not cov:
            return self._arches
        lines = [(ROAD_W.get(rc, 0.3), pts, False) for rc, pts in self.road_lines] + \
            [(0.2, pts, True) for pts in self.rail_lines]          # (and tracks going in under a station)
        for w, pts, rail in lines:
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                for axis in (0, 1):                     # crossing a line x = k, or y = k
                    a0, a1 = (x0, x1) if axis == 0 else (y0, y1)
                    for k in range(int(math.ceil(min(a0, a1))), int(math.floor(max(a0, a1))) + 1):
                        if a1 == a0:
                            continue
                        f = (k - a0) / (a1 - a0)
                        if not 0 < f < 1:
                            continue
                        other = (y0 + (y1 - y0) * f) if axis == 0 else (x0 + (x1 - x0) * f)
                        tile = (k - 1, int(other)) if axis == 0 else (int(other), k - 1)
                        out = (k, int(other)) if axis == 0 else (int(other), k)
                        if tile in cov and self.tile(*tile) in BUILDING and self.tile(*out) not in BUILDING:
                            self._arches.setdefault(tile, []).append((axis, other - int(other), w, rail))
        return self._arches

    def arch(self, s, x, y, face, t, w, h, rail=False):
        """A dark opening at street level in a wall, where the street (or the
        railway) goes in under."""
        p = self.p
        top = min(h - 2, 13)
        if top < 6:
            return
        a, b = max(0.04, t - w * 1.1), min(0.96, t + w * 1.1)
        if face == 0:
            q = lambda v, z: p(x + 1, y + v, z)
        else:
            q = lambda v, z: p(x + v, y + 1, z)
        pygame.draw.polygon(s, (26, 26, 30), [q(a, 0), q(b, 0), q(b, top), q(a, top)])
        pygame.draw.polygon(s, (52, 44, 38) if rail else (44, 44, 50),
                            [q(a, 0), q(b, 0), q(b, 3), q(a, 3)])                       # the road or tracks going in
        pygame.draw.line(s, (150, 146, 138), q(a, top + 1), q(b, top + 1))            # lintel

    def neon_sign(self, s, x, y, b, face, h, rng):
        """Now and then a sign on a shopping/commercial street: a vertical blade on
        mid-rise blocks, a strip over the shopfront otherwise.  More of them where
        the city is dense; none on quiet residential streets."""
        if not (b["zone"] == COM or b.get("shops")) or not self.near_road(x, y):
            return
        if "neon_p" not in b:
            cx, cy = b["center"]
            b["neon_p"] = 0.04 + 0.16 * self.local_density(cx, cy) ** 1.5
        if rng.random() >= b["neon_p"]:
            return
        (ax, ay), (bx, by) = face[0], face[1]
        u = rng.uniform(0.2, 0.75)
        px, py = ax + (bx - ax) * u, ay + (by - ay) * u
        col = NEON[rng.randrange(len(NEON))]
        if 3 <= b["levels"] <= 14 and h >= 18 and rng.random() < 0.6:
            L = int(min(h - 8, rng.randint(8, 16)))
            s.fill((40, 40, 46), (int(px) - 1, int(py) - 6 - L, 4, L + 1))          # the blade
            s.fill(col, (int(px), int(py) - 6 - L + 1, 2, L - 1))
        else:
            v = min(0.95, u + 0.28)
            qx, qy = ax + (bx - ax) * v, ay + (by - ay) * v
            pygame.draw.line(s, col, (int(px), int(py) - 6), (int(qx), int(qy) - 6), 2)

    def shopfronts(self, s, x, y, b, face, wall, shady):
        """The ground floor of one tile of a shopping street: a row of separate shops,
        each with its own awning or sign, and between them plain house fronts with a
        window or a street door.  Busy streets are nearly all shops, quiet ones have
        one here and there.  Returns where the windows above start, per column."""
        if "shop_p" not in b:
            cx, cy = b["center"]
            b["shop_p"] = 0.35 + 0.45 * min(1, self.local_density(cx, cy) * 1.3)
        rng = random.Random(f"{self.name}/{x}/{y}/{shady}")
        (ax, ay), (bx, by) = face[0], face[1]
        n = int(abs(bx - ax))
        sgn = 1 if bx > ax else -1
        tone = 0.8 if shady else 1.0
        taken = set()

        def put(i, up, tall, c):
            s.fill(c, (int(ax + sgn * i), int(ay + (by - ay) * i / max(1, n)) - up, 1, tall))

        i = 0
        while i < n:
            w = rng.randint(4, 7)
            if n - i - w < 4:
                w = n - i                                   # no slivers at the end
            if rng.random() >= b["shop_p"]:                 # somebody's front door, or just windows
                if rng.random() < 0.4:
                    put(i + w // 2, 4, 4, shade(wall, 0.42))
                    taken.update((i + w // 2 - 1, i + w // 2, i + w // 2 + 1))
                i += w
                continue
            style = rng.random()
            c = shade(rng.choice(AWNINGS), tone)
            door = i + rng.choice((1, w - 2))
            for k in range(i, i + w):
                taken.add(k)
                if k == i + w - 1:                          # the pier between two shops
                    continue
                put(k, 3, 3, shade(wall, 0.5))
                if k != door:
                    put(k, 2, 2 if style > 0.55 else 1, SHOP_GLASS)
                if style < 0.3:                             # striped awning
                    put(k, 5, 2, c if (k - i) % 2 else shade((236, 232, 220), tone))
                elif style < 0.75:                          # plain awning
                    put(k, 5, 2, c)
                else:                                       # no awning: a painted sign board
                    put(k, 5, 1, mix(c, wall, 0.35))
            i += w
        return lambda k: 8 if k in taken else 4

    def near_road(self, x, y):
        return any(self.tile(x + dx, y + dy) == ROAD for dx, dy in ((1, 0), (0, 1)))

    def roof_details(self, s, x, y, b, h, top_c, wall):
        rng = b["rng"]
        p = self.p
        kind = b["kind"]
        # remember some roof vents (grid coords + roof height) for winter steam
        # (not where the middle of the roof is taken: a skyscraper's helipad or mast,
        # a hospital's cross, a dome)
        if (x, y) == b.get("center") and kind not in ("stadium", "greenhouse", "garage", "hospital",
                                                      "church", "mosque", "temple") and \
                not (kind == "tower" and b["levels"] >= 40) and b.get("roofmode") != "dome" and \
                (x * 131 + y * 71) % 100 < 40 and steam_pick(x + 0.5, y + 0.5):
            self.flue(s, x + 0.5, y + 0.5, h)
        if kind == "tower":
            if rng.random() < 0.07:
                self.box(s, x + 0.35, y + 0.35, x + 0.6, y + 0.6, h, 4, (170, 170, 170))
            if b["levels"] >= 40 and (x, y) == b["center"]:
                if b["size"] >= 6 and rng.random() < 0.5:
                    cx, cy = p(x + 0.5, y + 0.5, h)
                    pygame.draw.ellipse(s, (230, 230, 220), (int(cx) - 6, int(cy) - 3, 12, 6), 1)
                    s.fill((230, 230, 220), (int(cx) - 1, int(cy) - 1, 3, 2))
                elif rng.random() < 0.6:
                    ax, ay = p(x + 0.5, y + 0.5, h)
                    ln = rng.randint(12, 30)
                    pygame.draw.line(s, (70, 70, 70), (ax, ay), (ax, ay - ln))
                    s.set_at((int(ax), int(ay - ln)), (255, 60, 60))
                    if b.get("warn"):
                        self.beacon(ax, ay - ln, x, y)
                elif b.get("warn"):
                    ax, ay = p(x + 0.5, y + 0.5, h)
                    s.fill((90, 90, 96), (int(ax), int(ay) - 3, 1, 3))
                    self.beacon(ax, ay - 4, x, y)
            elif b.get("warn") and (x, y) == b["center"]:
                ax, ay = p(x + 0.5, y + 0.5, h)
                s.fill((90, 90, 96), (int(ax), int(ay) - 3, 1, 3))
                self.beacon(ax, ay - 4, x, y)
        elif kind == "apt":
            r = rng.random()
            if r < 0.05:
                self.box(s, x + 0.4, y + 0.4, x + 0.62, y + 0.62, h, 3, shade(wall, 0.8))
            elif r < 0.09 and b["levels"] >= 5:
                self.water_tank(s, x + 0.55, y + 0.5, h)
            elif r < 0.12:
                self.sub(s, x, y, h, self.sc((80, 140, 70)), 0.25, 0.25, 0.7, 0.7)   # roof garden
        elif kind == "store":
            if (x + 2 * y) % 5 == 0 and rng.random() < 0.6:          # skylights
                self.sub(s, x, y, h, (150, 176, 190), 0.3, 0.4, 0.7, 0.6)
        elif kind == "ind":
            for i in range(3):
                u = 0.2 + i * 0.25
                self.line(s, shade(top_c, 0.7), (x + u, y + 0.1), (x + u, y + 0.9), h)
            if rng.random() < 0.04:
                self.chimney(s, x + 0.65, y + 0.35, h, 24)
        elif kind == "stadium":
            self.sub(s, x, y, h, (110, 110, 120), 0.1, 0.1, 0.9, 0.9)
            for k in range(3):
                self.line(s, rng.choice(((180, 40, 40), (40, 70, 160), (200, 200, 200))),
                          (x + 0.1, y + 0.25 + k * 0.25), (x + 0.9, y + 0.25 + k * 0.25), h)
        elif kind == "station":
            for k in range(4):
                self.line(s, shade(top_c, 0.8), (x + 0.12 + k * 0.25, y), (x + 0.12 + k * 0.25, y + 1), h)
        elif kind == "greenhouse":
            for k in range(3):
                self.line(s, (240, 250, 245), (x + 0.25 + k * 0.25, y), (x + 0.25 + k * 0.25, y + 1), h)
        elif kind == "garage":
            for _ in range(2):
                if rng.random() < 0.6:
                    sx, sy = p(x + rng.uniform(.2, .8), y + rng.uniform(.2, .8), h)
                    s.fill(rng.choice(CAR_COLORS), (int(sx) - 1, int(sy) - 1, 3, 2))

        self.roof_clutter(s, x, y, b, h, top_c)

    def roof_clutter(self, s, x, y, b, h, top_c):
        """Air-conditioning units and solar panels on flat roofs (sparingly)."""
        kind = b["kind"]
        if kind in ("stadium", "greenhouse", "garage", "station", "church", "mosque", "temple"):
            return
        r = random.Random(hash((self.name, "roof", x, y)))
        big = kind in ("tower", "ind", "civic", "hospital") or b["zone"] == COM
        if r.random() < (0.22 if big else 0.07):
            for _ in range(r.choice((1, 1, 2))):            # AC units: a box with a fan
                gx, gy = x + r.uniform(0.2, 0.7), y + r.uniform(0.2, 0.7)
                self.box(s, gx, gy, gx + 0.12, gy + 0.12, h, 2, (176, 178, 182))
                fx, fy = self.p(gx + 0.06, gy + 0.06, h + 2)
                s.fill((90, 92, 96), (int(fx) - 1, int(fy), 2, 1))
        low = b["levels"] <= 5
        if (kind == "ind" and r.random() < 0.2) or (low and kind == "apt" and r.random() < 0.05):
            # a small array of solar panels in rows
            for k in range(3):
                v = 0.22 + k * 0.2
                self.sub(s, x, y, h, (44, 62, 104), 0.2, v, 0.8, v + 0.13)
                self.line(s, (92, 118, 170), (x + 0.2, y + v), (x + 0.8, y + v), h)

    def tile_hip(self, s, x, y, x0, y0, x1, y1, h, r):
        p = self.p
        rh = 5
        cx, cy = p(x + (x0 + x1) / 2, y + (y0 + y1) / 2, h + rh)
        ov = 0.04
        c00 = p(x + x0 - ov, y + y0 - ov, h)
        c10 = p(x + x1 + ov, y + y0 - ov, h)
        c11 = p(x + x1 + ov, y + y1 + ov, h)
        c01 = p(x + x0 - ov, y + y1 + ov, h)
        self.quad(s, [c00, c10, (cx, cy)], shade(r, 1.15))
        self.quad(s, [c00, c01, (cx, cy)], shade(r, 1.25))
        self.quad(s, [c01, c11, (cx, cy)], shade(r, 1.0))
        self.quad(s, [c10, c11, (cx, cy)], shade(r, 0.72))
        pygame.draw.line(s, shade(r, 0.55), c01, c11)
        pygame.draw.line(s, shade(r, 0.5), c10, c11)

    def big_roof(self, s, b, mode):
        """Gable or hip roof spanning a rectangular building."""
        p = self.p
        bx0, by0, bx1, by1 = b["bbox"]
        ins = 0.14 if b["kind"] != "house" else 0.2
        ov = 0.05
        X0, Y0 = bx0 + ins - ov, by0 + ins - ov
        X1, Y1 = bx1 + 1 - ins + ov, by1 + 1 - ins + ov
        h = b["px"]
        w_x, w_y = X1 - X0, Y1 - Y0
        along_x = w_x >= w_y
        short = min(w_x, w_y)
        rh = min(22, 3 + 7 * short)
        r = b["roof"]
        if along_x:
            cy = (Y0 + Y1) / 2
            ra = (X0 + (short / 2 if mode == "hip" else 0), cy)
            rb = (X1 - (short / 2 if mode == "hip" else 0), cy)
            back = [p(X0, Y0, h), p(X1, Y0, h), p(*rb, h + rh), p(*ra, h + rh)]
            front = [p(X0, Y1, h), p(X1, Y1, h), p(*rb, h + rh), p(*ra, h + rh)]
            end_l = [p(X0, Y0, h), p(X0, Y1, h), p(*ra, h + rh)]
            end_r = [p(X1, Y0, h), p(X1, Y1, h), p(*rb, h + rh)]
            self.quad(s, back, shade(r, 1.2))
            self.quad(s, end_l, shade(r, 1.1) if mode == "hip" else shade(b["walls"], 1.0))
            self.quad(s, front, shade(r, 0.95))
            self.quad(s, end_r, shade(r, 0.72) if mode == "hip" else shade(b["walls"], 0.72))
            pygame.draw.line(s, shade(r, 1.35), p(*ra, h + rh), p(*rb, h + rh))
            pygame.draw.line(s, shade(r, 0.55), p(X0, Y1, h), p(X1, Y1, h))
            # roof tile rows
            for k in (0.33, 0.66):
                yy = cy + (Y1 - cy) * k
                zz = h + rh * (1 - k)
                pygame.draw.line(s, shade(r, 0.85), p(X0 + (ra[0] - X0) * (1 - k), yy, zz),
                                 p(X1 - (X1 - rb[0]) * (1 - k), yy, zz))
        else:
            cx = (X0 + X1) / 2
            ra = (cx, Y0 + (short / 2 if mode == "hip" else 0))
            rb = (cx, Y1 - (short / 2 if mode == "hip" else 0))
            back = [p(X0, Y0, h), p(X0, Y1, h), p(*rb, h + rh), p(*ra, h + rh)]
            front = [p(X1, Y0, h), p(X1, Y1, h), p(*rb, h + rh), p(*ra, h + rh)]
            end_b = [p(X0, Y0, h), p(X1, Y0, h), p(*ra, h + rh)]
            end_f = [p(X0, Y1, h), p(X1, Y1, h), p(*rb, h + rh)]
            self.quad(s, back, shade(r, 1.25))
            self.quad(s, end_b, shade(r, 1.1) if mode == "hip" else shade(b["walls"], 0.9))
            self.quad(s, front, shade(r, 0.75))
            self.quad(s, end_f, shade(r, 1.0) if mode == "hip" else shade(b["walls"], 1.0))
            pygame.draw.line(s, shade(r, 1.35), p(*ra, h + rh), p(*rb, h + rh))
            pygame.draw.line(s, shade(r, 0.5), p(X1, Y0, h), p(X1, Y1, h))
            for k in (0.33, 0.66):
                xx = cx + (X1 - cx) * k
                zz = h + rh * (1 - k)
                pygame.draw.line(s, shade(r, 0.62), p(xx, Y0 + (ra[1] - Y0) * (1 - k), zz),
                                 p(xx, Y1 - (Y1 - rb[1]) * (1 - k), zz))

    def dome(self, s, gx, gy, z, r, col):
        sx, sy = self.p(gx, gy, z)
        sx, sy = int(sx), int(sy)
        r = int(r)
        # drum
        s.fill(shade(col, 0.7), (sx - r, sy - 3, 2 * r, 3))
        rect = pygame.Rect(sx - r, sy - 3 - r, 2 * r, 2 * r)
        pygame.draw.ellipse(s, shade(col, 0.75), rect.move(0, 1))
        pygame.draw.ellipse(s, col, rect)
        pygame.draw.ellipse(s, shade(col, 1.3), (sx - r // 2 - 1, sy - 3 - r + 1, r, r))
        s.fill(shade(col, 1.0), (sx - r, sy - 3, 2 * r, 2))  # cut the dome's lower half flat
        pygame.draw.line(s, (220, 190, 90), (sx, sy - 3 - r), (sx, sy - 7 - r))

    def spire(self, s, gx, gy, z, b):
        p = self.p
        w = 0.22
        tower_h = 10 + min(14, b["size"])
        c = b["walls"]
        self.box(s, gx - w, gy - w, gx + w, gy + w, z, tower_h, c)
        # louvred belfry openings
        sx, sy = p(gx, gy + w, z + tower_h - 4)
        s.fill(shade(c, 0.4), (int(sx) - 4, int(sy) - 1, 2, 3))
        sx, sy = p(gx + w, gy, z + tower_h - 4)
        s.fill(shade(c, 0.3), (int(sx) + 2, int(sy) - 1, 2, 3))
        apex = p(gx, gy, z + tower_h + 20 + min(10, b["size"]))
        base = z + tower_h
        r = b["roof"]
        self.quad(s, [p(gx - w, gy + w, base), p(gx + w, gy + w, base), apex], shade(r, 1.1))
        self.quad(s, [p(gx + w, gy - w, base), p(gx + w, gy + w, base), apex], shade(r, 0.7))
        pygame.draw.line(s, (230, 200, 100), apex, (apex[0], apex[1] - 4))
        pygame.draw.line(s, (230, 200, 100), (apex[0] - 1, apex[1] - 3), (apex[0] + 1, apex[1] - 3))

    def minaret(self, s, gx, gy, z, b):
        p = self.p
        c = b["walls"]
        bx, by = p(gx, gy, 0)
        top = z + 26
        tx, ty = p(gx, gy, top)
        s.fill(c, (int(bx) - 1, int(ty), 3, int(by - ty)))
        s.fill(shade(c, 0.7), (int(bx) + 1, int(ty), 1, int(by - ty)))
        s.fill(shade(c, 0.85), (int(bx) - 2, int(ty) + 8, 5, 2))
        pygame.draw.polygon(s, b["roof"], [(tx - 2, ty), (tx + 2, ty), (tx, ty - 6)])

    def box(self, s, x0, y0, x1, y1, z, h, c):
        p = self.p
        self.quad(s, [p(x0, y1, z), p(x1, y1, z), p(x1, y1, z + h), p(x0, y1, z + h)], c)
        self.quad(s, [p(x1, y0, z), p(x1, y1, z), p(x1, y1, z + h), p(x1, y0, z + h)], shade(c, 0.75))
        self.quad(s, [p(x0, y0, z + h), p(x1, y0, z + h), p(x1, y1, z + h), p(x0, y1, z + h)],
                  shade(c, 1.15))

    def beacon(self, sx, sy, gx, gy):
        """Note a red aircraft warning light (blinks at night)."""
        self.life.setdefault("beacons", []).append(
            [int(sx) + self.org[0], int(sy) + self.org[1], int(gx) + int(gy) + 1])

    def water_tank(self, s, gx, gy, z):
        sx, sy = self.p(gx, gy, z)
        sx, sy = int(sx), int(sy)
        wood = (120, 84, 56)
        for dx in (-2, 2):
            pygame.draw.line(s, (60, 50, 44), (sx + dx, sy), (sx + dx, sy - 3))
        s.fill(wood, (sx - 3, sy - 9, 6, 6))
        s.fill(shade(wood, 0.7), (sx + 1, sy - 9, 2, 6))
        pygame.draw.polygon(s, (70, 60, 52), [(sx - 4, sy - 9), (sx + 3, sy - 9), (sx, sy - 12)])

    def flue(self, s, gx, gy, z):
        """A small metal rooftop stack: the source of a winter steam plume."""
        sx, sy = self.p(gx, gy, z)
        sx, sy = int(sx), int(sy)
        s.fill((122, 124, 130), (sx - 2, sy - 4, 2, 5))     # lit side
        s.fill((92, 94, 100), (sx, sy - 4, 2, 5))           # shaded side
        s.fill((150, 152, 158), (sx - 3, sy - 6, 6, 2))     # rain cap
        s.fill((60, 60, 64), (sx - 2, sy - 5, 4, 1))
        self.emitters.append((gx, gy, int(z) + 7, int(gx) + int(gy) + 1, 0))

    def chimney(self, s, gx, gy, z, height, mapped=False):
        # a real, tall smokestack always gives off steam; the others only now and then
        if mapped or steam_pick(gx, gy):
            self.emitters.append((gx, gy, int(z + height) + 1, int(gx) + int(gy) + 1, int(mapped)))
        sx, sy = self.p(gx, gy, z)
        sx, sy = int(sx), int(sy)
        hh = int(height)
        s.fill((150, 80, 60), (sx - 2, sy - hh, 4, hh))
        s.fill((110, 60, 46), (sx + 1, sy - hh, 1, hh))
        for k in range(6, hh - 2, 10):
            s.fill((200, 200, 200), (sx - 2, sy - hh + k, 4, 2))
        s.fill((50, 50, 50), (sx - 2, sy - hh - 1, 4, 2))

    # ============================================================== objects
    def oriented_box(self, s, e, u, hw, t, h, side, top):
        """A slab standing across a line: centered on e, half-width hw across the
        direction u, thickness t along u, h px tall.  Returns the near face corners."""
        p = self.p
        ex, ey = e
        ux, uy = u
        nx, ny = -uy, ux
        A = (ex + nx * hw, ey + ny * hw)
        B = (ex - nx * hw, ey - ny * hw)
        C = (B[0] + ux * t, B[1] + uy * t)
        D = (A[0] + ux * t, A[1] + uy * t)
        ring = [A, B, C, D]
        for i in range(4):
            a, b = ring[i], ring[(i + 1) % 4]
            # outward normal of edge a->b; faces turned toward the viewer (+x/+y) are visible
            mx, my = (a[0] + b[0]) / 2 - (ex + ux * t / 2), (a[1] + b[1]) / 2 - (ey + uy * t / 2)
            if mx + my > 0:
                shadef = 0.8 if mx > my else 1.0
                self.quad(s, [p(*a), p(*b), p(b[0], b[1], h), p(a[0], a[1], h)], shade(side, shadef))
        self.quad(s, [p(q[0], q[1], h) for q in ring], top)
        return A, B

    def portal_groups(self):
        """Tunnel mouths as drawn: see tunnel_mouths."""
        return [g[:8] for g in tunnel_mouths(self.data)]

    def draw_portal(self, s, depth, kind, rec):
        """Tunnel mouth: a cutting (low parapets, the way dropping into the dark,
        the opening below street level), or a rail buffer stop."""
        p = self.p
        ex, ey, dx, dy = rec[:4]
        sx, sy = p(ex, ey)
        left, top = int(sx) - 70, int(sy) - 50

        if kind == "buffer":
            def draw(tmp):
                self.oriented_box(tmp, (ex, ey), (dx, dy), 0.16, 0.08, 4, (196, 44, 40), (230, 230, 226))
            self.stamp(s, depth, left, top, 140, 100, int(ex) + int(ey) + 1, draw)
            return

        hw = rec[6]
        nx, ny = -dy, dx
        L = rec[7]                    # length of the cutting
        conc, conc_d, lip = (150, 146, 138), (120, 116, 110), (184, 180, 172)

        def draw(tmp):
            facing = -(dx + dy) > 0   # the cutting is on the viewer's side of the mouth
            if facing:
                # looking down the cutting at the portal face, below street level
                a_, b_ = (ex + nx * hw, ey + ny * hw), (ex - nx * hw, ey - ny * hw)
                self.quad(tmp, [p(*a_), p(*b_), p(b_[0], b_[1], -8), p(a_[0], a_[1], -8)], conc_d)
                i_, j_ = (ex + nx * (hw - 0.08), ey + ny * (hw - 0.08)), (ex - nx * (hw - 0.08), ey - ny * (hw - 0.08))
                self.quad(tmp, [p(i_[0], i_[1], -2), p(j_[0], j_[1], -2), p(j_[0], j_[1], -8), p(i_[0], i_[1], -8)],
                          (12, 12, 16))

            def parapet(sd):
                o = hw + 0.04
                P0 = (ex - dx * L + nx * o * sd, ey - dy * L + ny * o * sd)
                P1 = (ex + nx * o * sd, ey + ny * o * sd)
                self.quad(tmp, [p(*P0), p(*P1), p(P1[0], P1[1], 3), p(P0[0], P0[1], 3)],
                          conc if sd * (nx + ny) > 0 else conc_d)
                pygame.draw.line(tmp, lip, p(P0[0], P0[1], 3), p(P1[0], P1[1], 3))

            sides = sorted((1, -1), key=lambda sd: sd * (nx + ny))      # far side first
            if facing:
                parapet(sides[0])
                # the lip over the mouth
                self.oriented_box(tmp, (ex, ey), (dx, dy), hw + 0.06, 0.12, 3, conc, lip)
                parapet(sides[1])
            else:
                parapet(sides[0])
                parapet(sides[1])
                self.oriented_box(tmp, (ex, ey), (dx, dy), hw + 0.06, 0.12, 3, conc, lip)

        self.stamp(s, depth, left, top, 140, 100, int(ex) + int(ey) + 1, draw)

    def portal_ramps(self, s):
        """The road/track darkens as it dips into each tunnel mouth."""
        p = self.p
        dark = (16, 16, 20)
        for ex, ey, dx, dy, k, rc, hw, L in self.portal_groups():
            base = (ASPHALT_HW if rc == 3 else ASPHALT) if k == "road" else GRAVEL
            nx, ny = -dy, dx
            for i in range(8):
                a0, a1 = L * (1 - i * 0.123), L * (1 - (i + 1) * 0.123)
                c = mix(base, dark, ((i + 1) / 8) ** 1.3)
                q = [(ex - dx * a0 + nx * hw, ey - dy * a0 + ny * hw),
                     (ex - dx * a0 - nx * hw, ey - dy * a0 - ny * hw),
                     (ex - dx * a1 - nx * hw, ey - dy * a1 - ny * hw),
                     (ex - dx * a1 + nx * hw, ey - dy * a1 + ny * hw)]
                self.quad(s, [p(*v) for v in q], c)

    BEACH_COLS = ((220, 60, 50), (240, 200, 60), (60, 120, 200), (240, 240, 236), (60, 170, 120),
                  (240, 130, 40), (200, 80, 160))

    def beach_thing(self, s, kind, gx, gy, r):
        p = self.p
        sx, sy = p(gx, gy, 0)
        sx, sy = int(sx), int(sy)
        c1 = self.BEACH_COLS[int(r * 997) % len(self.BEACH_COLS)]
        if kind == "towel":
            q = [p(gx, gy, 0), p(gx + 0.07, gy, 0), p(gx + 0.07, gy + 0.13, 0), p(gx, gy + 0.13, 0)]
            if r > 0.5:
                q = [p(gx, gy, 0), p(gx + 0.13, gy, 0), p(gx + 0.13, gy + 0.07, 0), p(gx, gy + 0.07, 0)]
            self.quad(s, q, c1)
        elif kind == "umbrella":
            c2 = (240, 240, 236) if c1 != (240, 240, 236) else (220, 60, 50)
            pygame.draw.ellipse(s, shade(SAND, 0.82), (sx - 3, sy - 1, 8, 3))      # shadow
            pygame.draw.line(s, (236, 236, 230), (sx, sy), (sx, sy - 7))
            pygame.draw.polygon(s, c1, [(sx - 5, sy - 7), (sx, sy - 10), (sx + 5, sy - 7)])
            pygame.draw.polygon(s, c2, [(sx - 2, sy - 7), (sx, sy - 10), (sx + 2, sy - 7)])
            pygame.draw.line(s, shade(c1, 0.7), (sx - 5, sy - 7), (sx + 5, sy - 7))
        elif kind == "lifeguard":
            for dx in (-3, 3):
                pygame.draw.line(s, (200, 200, 196), (sx + dx, sy), (sx + dx, sy - 7))
            s.fill((236, 236, 230), (sx - 4, sy - 13, 9, 6))
            s.fill((200, 200, 196), (sx + 1, sy - 13, 4, 6))
            pygame.draw.polygon(s, (210, 56, 46), [(sx - 5, sy - 13), (sx, sy - 16), (sx + 6, sy - 13)])
            pygame.draw.line(s, (40, 40, 44), (sx + 6, sy - 13), (sx + 6, sy - 20))    # flag pole
            s.fill((230, 70, 60), (sx + 7, sy - 20, 3, 2))

    def draw_object(self, s, depth, o, ox, oy):
        kind, gx, gy, hm = o[:4]
        if kind in ("portal", "buffer"):
            return self.draw_portal(s, depth, kind, hm)
        if kind == "footbridge":
            return self.draw_footbridge(s, depth, gx, gy, hm)
        if kind == "lifeguard":
            return self.beach_thing(s, kind, gx, gy, hm)
        p = self.p
        rng = self.rng
        if kind == "tree":
            sx, sy = p(gx, gy)
            if not hm and self.tile(int(gx), int(gy)) not in (GRASS, PARK, FOREST, LU_RES, RES,
                                                              CEMETERY, FARM, PITCH, BEACH):
                # a street tree: in its square of soil, edged with stone, not straight out of the paving
                x0, y0 = int(sx), int(sy)
                edge = (196, 194, 186)
                soil = (214, 218, 224) if self.season == "snow" else (58, 46, 38)
                # pixel by pixel, stopping at the curb: no soil out in the roadway
                segs = self.seg_index.get((int(gx), int(gy)), ()) if self.road_lines else ()
                ox, oy = self.p.ox, self.p.oy
                for py in range(-3, 4):
                    for px in range(-5, 6):
                        r = abs(px) / 5 + abs(py) / 3
                        if r > 1:
                            continue
                        u, v = (x0 + px - ox) / HW, (y0 + py - oy) / HH
                        qx, qy = (u + v) / 2, (v - u) / 2
                        if any(seg_dist(qx, qy, sa, sb) < w + 0.01 for sa, sb, w, _rc in segs):
                            continue
                        s.set_at((x0 + px, y0 + py), soil if abs(px) / 4 + abs(py) / 2 <= 1 else edge)
            self.tree(s, sx, sy, 0.85, tile=(int(gx), int(gy)))
            return
        if kind == "fountain":
            sx, sy = p(gx, gy)
            sx, sy = int(sx), int(sy)
            if not hm:                       # (hm: size of one that has its own pool tiles)
                pygame.draw.ellipse(s, (180, 180, 176), (sx - 5, sy - 3, 10, 6))
                pygame.draw.ellipse(s, (90, 180, 220), (sx - 4, sy - 2, 8, 4))
            return                           # the water is drawn live
        hpx = level_px(hm / 3.2)
        pad = 70 if kind == "crane" else 10

        def draw(tmp):
            sx, sy = p(gx, gy)
            sx, sy = int(sx), int(sy)
            hh = int(hpx)
            if kind != "crane" and self.data["tiles"][int(gy)][int(gx)] == WATER:
                # out in the water (the end of a mole too thin for the map): a stone footing
                pygame.draw.ellipse(tmp, (112, 104, 94), (sx - 9, sy - 2, 18, 9))
                tmp.fill((112, 104, 94), (sx - 9, sy - 1, 18, 4))
                pygame.draw.ellipse(tmp, (184, 176, 160), (sx - 9, sy - 5, 18, 9))
            if kind == "mast":
                pygame.draw.line(tmp, (150, 150, 156), (sx - 2, sy), (sx, sy - hh))
                pygame.draw.line(tmp, (110, 110, 116), (sx + 2, sy), (sx, sy - hh))
                for k in range(4, hh, 6):
                    w = max(0, int(2 * (1 - k / hh)))
                    pygame.draw.line(tmp, (130, 130, 136), (sx - w, sy - k), (sx + w, sy - k))
                tmp.set_at((sx, sy - hh - 1), (255, 60, 60))
                if hm >= 45:
                    self.beacon(sx, sy - hh - 1, gx, gy)
            elif kind in ("obelisk", "column", "statue"):
                self.monument(tmp, kind, sx, sy, hh, o[4])
                if hm >= 100:
                    self.beacon(sx, sy - hh - 1, gx, gy)
            elif kind == "lighthouse":
                for k in range(hh):
                    w = 3 if k < hh * 0.6 else 2
                    col = (236, 236, 230) if (k // 5) % 2 == 0 else (200, 50, 46)
                    tmp.fill(col, (sx - w, sy - k, 2 * w, 1))
                tmp.fill((40, 40, 44), (sx - 3, sy - hh - 4, 6, 4))
                tmp.fill((255, 230, 120), (sx - 2, sy - hh - 3, 4, 2))
                self.life.setdefault("lighthouses", []).append([sx + self.org[0], sy + self.org[1] - hh - 2])
                pygame.draw.polygon(tmp, (200, 50, 46), [(sx - 3, sy - hh - 4), (sx + 3, sy - hh - 4),
                                                         (sx, sy - hh - 7)])
            elif kind == "chimney":
                # (a tall stack: rooftop chimney pots, mapped too in some cities, don't count)
                self.chimney(tmp, gx, gy, 0, hh, mapped=hm >= 25)
                if hm >= 45:
                    self.beacon(sx, sy - hh - 2, gx, gy)
            elif kind == "water_tower":
                for dx in (-4, -1, 2, 4):
                    pygame.draw.line(tmp, (90, 90, 96), (sx + dx, sy), (sx + dx // 2, sy - hh + 8))
                pygame.draw.ellipse(tmp, (150, 160, 170), (sx - 6, sy - hh - 4, 12, 12))
                pygame.draw.ellipse(tmp, (190, 200, 206), (sx - 5, sy - hh - 3, 6, 6))
            elif kind == "crane":
                yellow = (230, 180, 40)
                tmp.fill((120, 120, 120), (sx - 3, sy - 2, 6, 3))
                tmp.fill(yellow, (sx - 1, sy - hh, 3, hh))
                for k in range(3, hh, 4):
                    tmp.set_at((sx, sy - k), (150, 110, 20))
                d = 1 if (int(gx * 7 + gy * 3) % 2) else -1
                jib = 52
                pygame.draw.line(tmp, yellow, (sx, sy - hh), (sx + d * jib, sy - hh + d * 0 + 6), 2)
                pygame.draw.line(tmp, yellow, (sx, sy - hh), (sx - d * 16, sy - hh - 3), 2)
                tmp.fill((90, 90, 96), (sx - d * 16 - 2, sy - hh - 3, 4, 4))
                self.beacon(sx, sy - hh - 9, gx, gy)
                pygame.draw.line(tmp, yellow, (sx, sy - hh - 8), (sx, sy - hh))
                pygame.draw.line(tmp, (60, 60, 60), (sx, sy - hh - 8), (sx + d * jib, sy - hh + 6))
                hx = sx + d * int(jib * 0.6)
                pygame.draw.line(tmp, (50, 50, 50), (hx, sy - hh + 4), (hx, sy - hh + 24))
                tmp.fill((200, 60, 40), (hx - 1, sy - hh + 24, 3, 3))

        left = int(p(gx, gy)[0]) - TW // 2 - pad
        top = int(p(gx, gy)[1] - hpx) - 30
        self.stamp(s, depth, left, top, TW + 2 * pad, int(hpx) + 50, int(gx) + int(gy) + 1, draw,
                   LANDMARK if kind in ("obelisk", "column") else 0)

    def monument(self, s, kind, sx, sy, hh, side):
        """A free-standing monument, light from the left like the buildings."""
        stone = (226, 220, 206) if kind != "statue" else (190, 184, 172)
        lit, dark = stone, shade(stone, 0.72)

        def shaft(y0, y1, w0, w1):         # two faces, narrowing from half width w0 to w1
            pygame.draw.polygon(s, lit, [(sx - w0, y0 - w0 // 2), (sx, y0), (sx, y1), (sx - w1, y1 - w1 // 2)])
            pygame.draw.polygon(s, dark, [(sx, y0), (sx + w0, y0 - w0 // 2), (sx + w1, y1 - w1 // 2), (sx, y1)])
        if kind == "obelisk":
            w = max(2, min(9, round(side * 0.5)))
            top = max(1, round(w * 0.65))
            tip = max(3, top * 2)
            shaft(sy, sy - hh + tip, w, top)
            pygame.draw.polygon(s, shade(stone, 1.08), [(sx - top, sy - hh + tip - top // 2), (sx, sy - hh + tip), (sx, sy - hh)])
            pygame.draw.polygon(s, dark, [(sx, sy - hh + tip), (sx + top, sy - hh + tip - top // 2), (sx, sy - hh)])
        elif kind == "column":
            w = max(2, min(5, round(side * 0.3)))
            base = max(5, hh // 6)
            shaft(sy, sy - base, w + 3, w + 3)
            pygame.draw.polygon(s, shade(stone, 1.06), [(sx, sy - base), (sx + w + 3, sy - base - (w + 3) // 2),
                                                        (sx, sy - base - w - 3), (sx - w - 3, sy - base - (w + 3) // 2)])
            for x in range(-w, w + 1):                       # round: shaded across
                s.fill(shade(stone, 1.0 - 0.32 * (x + w) / (2 * w)), (sx + x, sy - hh + 5, 1, hh - base - 5 - w // 2))
            s.fill(shade(stone, 1.05), (sx - w - 1, sy - hh + 4, 2 * w + 3, 2))
            s.fill((86, 120, 104), (sx - 1, sy - hh - 1, 2, 5))
        else:
            shaft(sy, sy - 4, 3, 3)
            pygame.draw.polygon(s, shade(stone, 1.06), [(sx, sy - 4), (sx + 3, sy - 5), (sx, sy - 7), (sx - 3, sy - 5)])
            s.fill((74, 100, 88), (sx - 1, sy - 10, 2, 5))
            s.fill((92, 120, 106), (sx - 1, sy - 11, 1, 5))

    def rotunda(self, s, b):
        """A round building with a colonnade and one big dome."""
        gx, gy, r, share, _h = b["rotunda"]
        sx, sy = (int(v) for v in self.p(gx, gy))
        k = 2 ** 0.5
        stone, h = b["walls"], int(b["px"] * 0.55)

        def disc(z, f, col):
            w, d = int(r * f * HW * k), int(r * f * HH * k)
            pygame.draw.ellipse(s, col, (sx - w, sy - z - d, 2 * w, 2 * d))
            return w, d
        for i in range(3):                                   # steps
            disc(i, 1.12 - 0.04 * i, shade(stone, 0.86 + 0.07 * i))
        w, d = int(r * 0.92 * HW * k), int(r * 0.92 * HH * k)
        for x in range(-w, w):
            foot = d * math.sqrt(max(0.0, 1 - (x / w) ** 2))
            col = shade(stone, 1.0 - 0.3 * (x + w) / (2 * w))
            gap = int(math.asin(x / w) * w) % 5 >= 3         # columns closer together around the side
            s.fill(col, (sx + x, int(sy + foot) - h - 2, 1, h))
            if gap:
                s.fill(shade(col, 0.55), (sx + x, int(sy + foot) - h + 3, 1, h - 6))
        disc(h + 2, 0.96, shade(stone, 1.04))
        w = int(r * share * HW * k)
        drum = 4
        for z in range(drum):
            disc(h + 2 + z, share, shade(stone, 0.82))
        top = b["roof"]
        tall = max(6, min(w, int(b["px"] - h)))
        d = int(r * share * HH * k)
        for x in range(-w, w):
            f = math.sqrt(max(0.0, 1 - (x / w) ** 2))
            y0, y1 = sy - h - 2 - drum - int(tall * f), sy - h - 2 - drum + int(d * f)
            s.fill(shade(top, 1.08 - 0.34 * (x + w) / (2 * w)), (sx + x, y0, 1, max(1, y1 - y0)))

    def snap_tree(self, gx, gy):
        x, y = int(gx), int(gy)
        t = self.tile(x, y)
        if t is None or t in BUILDING or t in (WATER, POOL, PIER, PITCH, PARKING):
            return None
        if t == RAIL and not self.road_lines:
            return None
        if self.road_lines:
            if self.is_bridge(x, y):
                return None
            for a, b, w, _rc in self.seg_index.get((x, y), ()):
                dx, dy = b[0] - a[0], b[1] - a[1]
                L2 = dx * dx + dy * dy or 1e-9
                t = max(0.0, min(1.0, ((gx - a[0]) * dx + (gy - a[1]) * dy) / L2))
                cx, cy = a[0] + dx * t, a[1] + dy * t
                dd = math.hypot(gx - cx, gy - cy)
                need = w + 0.1
                if dd < need:
                    if dd < 1e-6:
                        return None
                    gx, gy = cx + (gx - cx) / dd * need, cy + (gy - cy) / dd * need
            if self.tile(int(gx), int(gy)) in BUILDING or self.tile(int(gx), int(gy)) in (WATER, None):
                return None
            return (gx, gy)
        if t == ROAD:
            if self.is_bridge(x, y):
                return None
            rc = self.auxv(x, y) & 3 or 1
            margin = (0.5 - {1: 0.30, 2: 0.36, 3: 0.43}[rc]) / 2
            u, v = gx - x, gy - y
            u = margin if u < 0.5 else 1 - margin
            v = margin if v < 0.5 else 1 - margin
            return (x + u, y + v)
        return (gx, gy)

    def spot(self, gx, gy):
        sx, sy = self.p(gx, gy, 0)
        return int(sx), int(sy)

    def street_lamps(self, s, depth):
        """Lamp posts along the streets and in town parks.  Tall ones with a long
        arm on main roads, lanterns in side streets and parks; out in the country
        only near junctions.  life["lamps"]: where each sheds its light."""
        n = self.n
        W, H = s.get_size()
        busy = built_up(self.data)
        crossings = {}
        ends = {}
        for rc, pts in self.road_lines:
            for i, q in enumerate(pts):
                k = (round(q[0], 2), round(q[1], 2))
                ends[k] = ends.get(k, 0) + (1 if i in (0, len(pts) - 1) else 2)
        for (x, y), c in ends.items():
            if c > 2:
                crossings.setdefault((int(x), int(y)), []).append((x, y))
        taken = {}
        out = self.life["lamps"] = []

        def post(gx, gy, z, ax, style, aim=None):
            """ax: which way the arm reaches on screen, -1 or 1; aim: the spot it
            lights, if not the ground below"""
            x, y = int(gx), int(gy)
            if not (0 <= gx < n and 0 <= gy < n):
                return False
            t = self.t[y][x]
            if t in BUILDING or (t in (WATER, POOL) and not self.is_bridge(x, y)):
                return False
            if any(abs(qx - gx) + abs(qy - gy) < 0.75 for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                   for qx, qy in taken.get((x + dx, y + dy), ())):
                return True                     # (roadways side by side share theirs)
            if any(seg_dist(gx, gy, a, b) < w + 0.03 for a, b, w, _ in self.seg_index.get((x, y), ())) or \
                    any(seg_dist(gx, gy, a, b) < 0.08 for a, b in self.rail_index.get((x, y), ())):
                return False
            sx, sy = (int(v) for v in self.p(gx, gy, z))
            lim = x + y + 1
            if not (8 <= sx < W - 8 and 16 <= sy < H - 2) or depth.get_at((sx, sy - 1))[0] > lim:
                return False
            taken.setdefault((x, y), []).append((gx, gy))
            tall, arm = {0: (6, 0), 1: (9, 2), 2: (11, 3), 3: (5, 0), 4: (19, 1)}[style]
            metal = (62, 66, 72)
            px = [(sx, sy - k) for k in range(tall)] + [(sx + ax * k, sy - tall) for k in range(arm)]
            if arm:
                head = [(sx + ax * arm, sy - tall), (sx + ax * (arm + 1), sy - tall)]
            else:                                # a lantern: glass with a little cap
                head = [(sx, sy - tall), (sx, sy - tall - 1)]
                px.append((sx, sy - tall - 2))
            for col, qs in ((metal, px), ((226, 224, 208), head)):
                for q in qs:
                    if depth.get_at(q)[0] <= lim:
                        s.set_at(q, col)        # (too thin to hide cars: they would flicker)
            lx, ly = (int(v) for v in self.p(*aim)) if aim else (sx + ax * arm, sy)
            out.append([*head[0], *head[1], lx, ly, style, lim])
            return True

        for rc, pts in sorted(self.road_lines, key=lambda r: -r[0]):
            off = ROAD_W[rc] + 0.09
            step = {1: 1.5, 2: 1.4, 3: 1.6}[rc]
            carry, side = step / 2, 1
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                L = math.hypot(x1 - x0, y1 - y0)
                if L < 1e-6:
                    continue
                ux, uy = (x1 - x0) / L, (y1 - y0) / L
                t = carry
                while t < L:
                    cx, cy = x0 + ux * t, y0 + uy * t
                    z = self.over.z((round(x0, 2), round(y0, 2)), (round(x1, 2), round(y1, 2)), t / L)
                    t += step
                    here = busy[min(n - 1, max(0, int(cy))), min(n - 1, max(0, int(cx)))]
                    if here < 0.08 or here < 0.15 and not any(
                            math.hypot(qx - cx, qy - cy) < 1.3 for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                            for qx, qy in crossings.get((int(cx) + dx, int(cy) + dy), ())):
                        continue                        # an unlit country road (deep in it, even the junctions)
                    for sd in (side, -side):            # the other curb if this one won't do
                        gx, gy = cx - uy * off * sd, cy + ux * off * sd
                        # (the arm reaches towards the road, as seen on screen)
                        if not self.over.hides(gx, gy, z) and \
                                not any(seg_dist(gx, gy, o["a"], o["b"]) < 0.45 for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                                        for o in self.over.decks.get((int(gx) + dx, int(gy) + dy), ())) and \
                                post(gx, gy, z, 1 if (ux + uy) * sd > 0 else -1, rc - 1):
                            break
                    side = -side
                carry = t - L
        for x, y, ax, aim in self.sports_masts(busy):
            post(x, y, 0, ax, 4, aim)
        # lanterns where people walk: on plazas, and in parks beside a plaza, a pond or
        # a building.  Scattered, never in rows; open lawns and woods stay dark
        spots = []
        for y in range(n):
            for x in range(n):
                t = self.t[y][x]
                if t == PARKING and x % 3 == 1 and y % 3 == 1:
                    post(x + 0.5, y + 0.5, 0, 1, 2)
                elif t in (PARK, PLAZA) and busy[y, x] > 0.1 and (t == PLAZA or any(
                        self.tile(x + dx, y + dy) in (PLAZA, WATER, POOL, RES, COM, CIVIC) for dx, dy in DIRS)):
                    spots.append((x, y))
        rng = random.Random(self.name + "lanterns")
        rng.shuffle(spots)
        used = set()
        for x, y in spots:
            if not any((x + dx, y + dy) in used for dx in range(-3, 4) for dy in range(-3, 4)):
                if post(x + rng.uniform(0.25, 0.75), y + rng.uniform(0.25, 0.75), 0, 1, 3):
                    used.add((x, y))

    def sports_masts(self, busy):
        """Floodlight masts round some of the sports grounds: at the corners, and
        along the sides of long ones.  Yields (gx, gy, way the
        lamps face on screen, the spot they light)."""
        n = self.n
        left = {(x, y) for y in range(n) for x in range(n) if self.t[y][x] == PITCH}
        while left:
            first = min(left)
            left.discard(first)
            todo, ground = [first], []
            while todo:
                x, y = todo.pop()
                ground.append((x, y))
                for dx, dy in DIRS:
                    q = (x + dx, y + dy)
                    if q in left:
                        left.discard(q)
                        todo.append(q)
            if busy[first[1], first[0]] < 0.04 or (first[0] * 7 + first[1] * 3) % 5 > 2 or \
                    not 3 <= len(ground) <= 80:
                continue
            xs, ys = [q[0] for q in ground], [q[1] for q in ground]
            x0, x1, y0, y1 = min(xs), max(xs) + 1, min(ys), max(ys) + 1
            us = [0, 1] if x1 - x0 < 6 else [0, 0.5, 1]
            vs = [0, 1] if y1 - y0 < 6 else [0, 0.5, 1]
            mid = (x0 + x1 - y0 - y1) / 2                # (screen x goes with x - y)
            for u in us:
                for v in vs:
                    if 0 < u < 1 and 0 < v < 1:
                        continue
                    gx, gy = x0 + (x1 - x0) * u, y0 + (y1 - y0) * v
                    # onto the ground itself if it doesn't reach into this corner
                    tx, ty = min(ground, key=lambda q: abs(q[0] + 0.5 - gx) + abs(q[1] + 0.5 - gy))
                    gx, gy = min(tx + 0.94, max(tx + 0.06, gx)), min(ty + 0.94, max(ty + 0.06, gy))
                    aim = (gx + ((x0 + x1) / 2 - gx) * 0.45, gy + ((y0 + y1) / 2 - gy) * 0.45)
                    yield gx, gy, 1 if gx - gy < mid else -1, aim

    def list_life(self, s, depth, bare, sunners, sand):
        """Note the parking spaces and beach spots that are in plain view, with what
        decides whether each is taken."""
        ids, lots = parking_use(self.data)
        rng = random.Random(self.name + "cars")
        t = self.t
        n = self.n
        walls = {}                           # building tiles around each parking tile
        for x, y in ids:
            walls[(x, y)] = [(x + dx, y + dy) for dx in range(-10, 11) for dy in range(-10, 11)
                             if 0 <= x + dx < n and 0 <= y + dy < n and t[y + dy][x + dx] in BUILDING]
        nearest = [99.0] * len(lots)
        bays = [[] for _ in lots]
        for (sx, sy, gx, gy), c in zip(self.spaces, bare):
            x, y = int(gx), int(gy)
            # how far to walk: the closest bays go first, bar the odd driver who parks anywhere
            walk = min((math.hypot(max(wx - gx, 0, gx - wx - 1), max(wy - gy, 0, gy - wy - 1))
                        for wx, wy in walls[(x, y)]), default=11.0)
            nearest[ids[(x, y)]] = min(nearest[ids[(x, y)]], walk)
            order = walk + rng.random() * 1.6 if rng.random() > 0.06 else rng.random() * 11
            col = rng.randrange(len(CAR_COLORS))
            # still the color it was painted, and no road laid across it?
            # (the middle of a narrow bay may fall on its painted line)
            seen = s.get_at((sx, sy))[:3] == c and (c == BAY_LINE or max(abs(a - b) for a, b in zip(c, ASPHALT)) < 12)
            bays[ids[(x, y)]].append((order, sx, sy, col if seen else -1))
        # (lots a long way from any building are the overflow: emptier)
        self.life["lots"] = [[use, round(rng.uniform(0.6, 1.25) * max(0.15, math.exp(-d / 4)), 2),
                              [q[1:] for q in sorted(b)]] for use, b, d in zip(lots, bays, nearest)]
        out = []
        for (kind, gx, gy, r, lim), c in zip(sunners, sand):
            sx, sy = self.spot(gx, gy)
            top = int(gx) + int(gy) + 1
            pts = ((sx, sy),) if kind == "towel" else ((sx, sy), (sx - 5, sy - 7), (sx + 5, sy - 7), (sx, sy - 10))
            if lim < 1 and s.get_at((sx, sy))[:3] == c and \
                    all(s.get_rect().collidepoint(q) and depth.get_at(q)[0] <= top for q in pts):
                out.append([kind, round(gx, 3), round(gy, 3), round(r, 3), round(lim, 3)])
        self.life["beach"] = out             # (already back to front enough: row by row)
        out.sort(key=lambda o: o[1] + o[2])

    # ============================================================ whole map
    def render(self):
        """Returns (image, depth). depth holds x+y+1 of whatever tall thing covers
        each pixel (0 = nothing), so sprites drawn later (cars, boats) can be
        hidden behind buildings that stand in front of them."""
        size = self.p.size()
        s = pygame.Surface(size)
        s.fill((0, 0, 0))
        depth = pygame.Surface(size)
        depth.fill((0, 0, 0))
        n = self.n

        # pass 1: flat ground
        for d in range(2 * n - 1):
            for x in range(max(0, d - n + 1), min(n, d + 1)):
                self.ground(s, x, d - x)
        self.shores(s)
        self.pitch_overlays(s)
        self.draw_paths(s)
        if self.road_lines or self.rail_lines:
            self.draw_network(s)
            self.restore_bridges(s)
            self.portal_ramps(s)
        self.season_ground(s)
        self.deck_shadows(s)

        # objects per tile
        per_tile = {}
        tree_count = {}
        for o in self.objects:
            kind, gx, gy = o[0], o[1], o[2]
            if kind == "tree":
                pos = self.snap_tree(gx, gy)
                if not pos:
                    continue
                key = (int(pos[0]), int(pos[1]))
                if tree_count.get(key, 0) >= 3:
                    continue
                tree_count[key] = tree_count.get(key, 0) + 1
                o = ["tree", pos[0], pos[1], 0]
            per_tile.setdefault((int(o[1]), int(o[2])), []).append(o)
        if self.road_lines:
            for gx, gy in self.medians()[1]:        # a tree now and then on a wide median
                per_tile.setdefault((int(gx), int(gy)), []).append(["tree", gx, gy, 1])
        # beach life on dry sand: lifeguard towers here, umbrellas and towels listed for later
        busy = beach_busy(self.data)
        brng = random.Random(self.name + "beach")
        n = self.n
        sunners = []                         # (kind, gx, gy, color number, threshold)
        for y in range(n):
            for x in range(n):
                if self.t[y][x] != BEACH or busy[y, x] <= 0:
                    continue
                wet_nb = any(0 <= x + dx < n and 0 <= y + dy < n and self.t[y + dy][x + dx] == WATER
                             for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
                near_sea = any(0 <= x + dx < n and 0 <= y + dy < n and self.t[y + dy][x + dx] == WATER
                               for dx in (-2, 0, 2) for dy in (-2, 0, 2))
                if near_sea and busy[y, x] > 0.25 and (x * 7 + y * 13) % 89 == 0:
                    per_tile.setdefault((x, y), []).append(["lifeguard", x + 0.5, y + 0.5, 0])
                    continue
                if wet_nb:
                    continue
                for _ in range(2):
                    gx, gy = x + brng.uniform(0.15, 0.85), y + brng.uniform(0.15, 0.85)
                    kind = "umbrella" if brng.random() < 0.6 else "towel"
                    # shown while the crowd (0..1) is above this
                    sunners.append((kind, gx, gy, brng.random(), brng.random() * 1.8 / float(busy[y, x])))
        bare = [s.get_at((q[0], q[1]))[:3] for q in self.spaces]      # to see what ends up covered
        sand = [s.get_at(self.spot(gx, gy))[:3] for _, gx, gy, _, _ in sunners]
        for kind, recs in (("portal", self.portal_groups()), ("buffer", self.data.get("buffers", ()))):
            for rec in recs:
                per_tile.setdefault((int(rec[0]), int(rec[1])), []).append([kind, rec[0], rec[1], rec])
        for rec in self.footbridges:
            per_tile.setdefault((int(rec[1]), int(rec[2])), []).append(rec)
        for v in per_tile.values():
            v.sort(key=lambda o: o[1] + o[2])

        # pass 2: everything that sticks up, back to front
        comp, info = self.components()
        self.pick_tall(info)
        rng = self.rng
        for d in range(2 * n - 1):
            for x in range(max(0, d - n + 1), min(n, d + 1)):
                y = d - x
                t = self.t[y][x]
                rail = self.over.decks.get((x, y))
                road = self.over.pieces.get((x, y))
                first = rail and road and max(q["top"] for q in rail) < max(q["top"] for q in road)
                if first:
                    self.viaduct(s, x, y)
                if road:
                    self.overpass(s, x, y)
                if self.is_bridge(x, y):
                    self.stamp_tile(s, depth, x, y, BRIDGE_Z + 4, lambda tmp: self.bridge(tmp, x, y))
                if rail and not first:
                    if t == WATER or self.is_bridge(x, y):        # boats go beneath
                        self.stamp_tile(s, depth, x, y, 20, lambda tmp: self.viaduct(tmp, x, y))
                    else:
                        self.viaduct(s, x, y)
                if self.is_bridge(x, y):
                    pass
                elif t in BUILDING:
                    b = info[comp[y][x]]
                    extra = 50 if b["kind"] in ("church", "mosque") else 26
                    mark = LANDMARK if b["kind"] in ("church", "mosque", "temple") or b["roofmode"] == "dome" \
                        else STADIUM if b["kind"] == "stadium" else 0
                    if b["roofmode"] in ("gable", "hip", "dome") and (x, y) == b["last"]:
                        # the roof spans the whole building: stamp its bounding box
                        bx0, by0, bx1, by1 = b["bbox"]
                        left = int(self.p(bx0, by1 + 1)[0]) - 8
                        right = int(self.p(bx1 + 1, by0)[0]) + 8
                        top = int(self.p(bx0, by0)[1] - b["px"]) - 70
                        bottom = int(self.p(bx1 + 1, by1 + 1)[1]) + 4
                        self.stamp(s, depth, left, top, right - left, bottom - top, x + y + 1,
                                   lambda tmp: self.building(tmp, x, y, comp, info), mark)
                    else:
                        self.stamp_tile(s, depth, x, y, b["px"] + extra,
                                        lambda tmp: self.building(tmp, x, y, comp, info), mark=mark)
                elif t == PARK:
                    for _ in range(rng.choice((0, 1, 1, 2))):
                        gx, gy = x + rng.uniform(0.2, 0.8), y + rng.uniform(0.2, 0.8)
                        if not self.on_field(gx, gy):
                            sx, sy = self.p(gx, gy)
                            self.tree(s, sx, sy, tile=(x, y))
                elif t == FOREST and self.auxv(x, y) >= WOOD_MARSH:
                    self.marsh(s, x, y, self.auxv(x, y) == WOOD_SWAMP)
                elif t == FOREST:
                    for u, v in ((0.25, 0.3), (0.7, 0.3), (0.3, 0.75), (0.75, 0.72), (0.5, 0.5)):
                        if rng.random() < 0.8:
                            sx, sy = self.p(x + u + rng.uniform(-.08, .08), y + v + rng.uniform(-.08, .08))
                            self.wood_tree(s, sx, sy, x, y)
                elif t == CEMETERY and (x + 2 * y) % 3 == 0 and rng.random() < 0.6:
                    # dark clipped evergreens along the rows, green in every season
                    sx, sy = self.p(x + 0.02, y + 0.36 + 0.28 * (x % 2))
                    self.conifer(s, sx, sy, 0.9)
                elif t == LU_RES and rng.random() < 0.25:
                    sx, sy = self.p(x + rng.uniform(0.3, 0.7), y + rng.uniform(0.3, 0.7))
                    self.tree(s, sx, sy, 0.8, tile=(x, y))
                for o in per_tile.get((x, y), ()):
                    self.draw_object(s, depth, o, x, y)
        self.street_lamps(s, depth)
        self.list_life(s, depth, bare, sunners, sand)
        return s, depth


class BeachPainter:
    """Just enough of the renderer to draw beach things on a finished picture."""
    BEACH_COLS = CityRenderer.BEACH_COLS
    beach_thing = CityRenderer.beach_thing
    quad = CityRenderer.quad

    def __init__(self, proj):
        self.p = proj


def curve(x, pts):
    """Piecewise-linear lookup through (x, y) points."""
    if x <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[-1][1]


def recent_weather(name):
    """The last known weather kind at a city, if under two hours old."""
    try:
        with open(os.path.join(CACHE_DIR, "weather.json")) as f:
            hit = json.load(f)[name]
        return hit["w"][0] if time.time() - hit["t"] < 7200 else None
    except (OSError, ValueError, KeyError):
        return None


# ------------------------------------------------------------- city model ---
class City:
    def __init__(self, path):
        with open(path) as f:
            self.data = json.load(f)
        self.name = self.data["name"]
        self.n = self.data["grid"]
        self.tiles = self.data["tiles"]
        self.aux = self.data.get("aux") or [[0] * self.n for _ in range(self.n)]
        self.proj = Proj(self.n)
        os.makedirs(CACHE_DIR, exist_ok=True)
        base = os.path.splitext(os.path.basename(path))[0]
        self.season = ground_season(self.data)
        self.data["_season"] = self.season
        cache = os.path.join(CACHE_DIR, f"{base}-v{RENDER_VERSION}-{self.season}.png")
        dcache = cache.replace(".png", "-depth.png")
        if os.path.exists(cache) and os.path.exists(dcache) and \
                os.path.getmtime(cache) >= os.path.getmtime(path):
            self.surface = pygame.image.load(cache)
            depth = pygame.image.load(dcache)
        else:
            for old in glob.glob(os.path.join(CACHE_DIR, f"{glob.escape(base)}-v*.png")) + \
                    glob.glob(os.path.join(CACHE_DIR, f"{glob.escape(base)}-v*.json")):
                # snow comes and goes: keep both winter pictures
                if self.season in ("winter", "snow") and \
                        any(f"-v{RENDER_VERSION}-{w}" in old for w in ("winter", "snow")):
                    continue
                # (left alone: pictures from a newer version, being drawn while this one runs)
                v = re.search(r"-v(\d+)-[a-z]+[^/]*$", old)
                if v and int(v.group(1)) > RENDER_VERSION:
                    continue
                try:
                    os.remove(old)
                except OSError:
                    pass
            r = CityRenderer(self.data)
            self.surface, depth = r.render()
            pygame.image.save(depth, dcache)
            with open(cache.replace(".png", "-vents.json"), "w") as f:
                json.dump(r.emitters, f)
            with open(cache.replace(".png", "-surf.json"), "w") as f:
                json.dump(r.surf, f)
            with open(cache.replace(".png", "-life.json"), "w") as f:
                json.dump(r.life, f)
            tmp = cache.replace(".png", f".{os.getpid()}.tmp.png")      # last, and all at once:
            pygame.image.save(self.surface, tmp)                       # its presence means "ready"
            os.replace(tmp, cache)
        import numpy as np
        # (tobytes + frombuffer is ~50x faster than surfarray.array_red/array3d here)
        W, H = depth.get_size()
        both = np.frombuffer(pygame.image.tobytes(depth, "RGB"), np.uint8).reshape(H, W, 3)
        self.depth = both[:, :, 0].T.copy()                 # indexed [x, y]
        self._marks = both[:, :, 1].T.copy()                # LANDMARK / STADIUM, until the lights are done
        del both
        try:
            with open(cache.replace(".png", "-vents.json")) as f:
                vents = json.load(f)
        except (OSError, ValueError):
            vents = []
        try:
            with open(cache.replace(".png", "-surf.json")) as f:
                self.surf = json.load(f)
        except (OSError, ValueError):
            self.surf = []
        try:
            with open(cache.replace(".png", "-life.json")) as f:
                self.life = json.load(f)
        except (OSError, ValueError):
            self.life = {}
        self.vents = []
        for v in vents:
            gx, gy, z, lim = v[:4]
            sx, sy = self.proj(gx, gy, z)
            sx, sy = int(sx), int(sy)
            # skip vents hidden behind something nearer
            if 0 <= sx < self.depth.shape[0] and 0 <= sy < self.depth.shape[1] and self.depth[sx, sy] <= lim:
                self.vents.append((sx, sy, (sx * 7 + sy * 13) % 100 / 100.0, v[4] if len(v) > 4 else 0))
        self._lights = None
        self.windows_lit = ()
        self.tvs = []
        self.beacons = [(sx, sy, (sx * 7 + sy * 3) % 10 / 10) for sx, sy, lim in self.life.get("beacons", ())
                        if 0 <= sx < W and 0 <= sy < H and self.depth[sx, sy] <= lim]
        rgb = np.frombuffer(pygame.image.tobytes(self.surface, "RGB"), np.uint8) \
            .reshape(H, W, 3).transpose(1, 0, 2)            # [x, y, c]
        r, g, b = (rgb[..., i].astype(np.int16) for i in range(3))
        self.watermask = (b > r + 50) & (b > g + 20)
        del rgb, r, g, b
        if pygame.display.get_surface() is not None:
            self.surface = self.surface.convert()
        n = self.n
        self.water = [(x, y) for y in range(n) for x in range(n) if self.tiles[y][x] == WATER]
        self.roads = {(x, y) for y in range(n) for x in range(n) if self.tiles[y][x] in ROADLIKE}
        self.rails = {(x, y) for y in range(n) for x in range(n) if self.tiles[y][x] == RAIL}
        self.open_water = [(x, y) for (x, y) in self.water
                           if all(self.is_water(x + dx, y + dy) for dx in (-2, 0, 2) for dy in (-2, 0, 2))]
        self.ferries = stitch_routes(self.data.get("ferries", []))
        self.water_set = set(self.water)
        boating = self.boating_water()
        self.open_water = [q for q in self.open_water if q in boating]
        import numpy as np
        pts = [self.proj(x + 0.5, y + 0.5, WATER_Z) for x, y in self.water]
        self.water_sx = np.array([p[0] for p in pts], dtype=np.float32)
        self.water_sy = np.array([p[1] for p in pts], dtype=np.float32)
        # buoys: a line of swimming-area buoys off beaches, channel markers by ferry routes
        self.buoys = []                      # (gx, gy, kind)
        last = None
        busy = beach_busy(self.data)
        self.busy_sand = {(int(x), int(y)) for y, x in np.argwhere(busy > 0.08)}
        bathing = box_sum(busy > 0.2, 2) > 0         # swimmers and buoys: off popular beaches only
        self.bathing = np.array([bool(bathing[min(n - 1, max(0, int(q[1]))), min(n - 1, max(0, int(q[0])))])
                                 for q in self.surf], dtype=bool)
        for (gx, gy, nx, ny), ok in zip(self.surf, self.bathing):
            if not ok:
                continue
            bx, by = gx + nx * 2.4, gy + ny * 2.4
            if last and math.hypot(bx - last[0], by - last[1]) < 2.2:
                continue
            if self.is_water(int(bx), int(by)):
                self.buoys.append((bx, by, "swim"))
                last = (bx, by)
        pairs = []
        for route in self.ferries:
            acc = 0.0
            for (x0, y0), (x1, y1) in zip(route, route[1:]):
                L = math.hypot(x1 - x0, y1 - y0)
                if L < 1e-6:
                    continue
                ux, uy = (x1 - x0) / L, (y1 - y0) / L
                t = 6.0 - acc
                while t < L:
                    cx, cy = x0 + ux * t, y0 + uy * t
                    # one pair per stretch of channel: overlapping routes share markers
                    if len(pairs) < 24 and all(math.hypot(cx - px, cy - py) > 9 for px, py in pairs):
                        placed = False
                        for sd, kind in ((1, "red"), (-1, "green")):
                            bx, by = cx - uy * 1.1 * sd, cy + ux * 1.1 * sd
                            if all(self.is_water(int(bx + dx), int(by + dy)) for dx, dy in ((0, 0), (1, 0), (0, 1), (-1, 0), (0, -1))):
                                self.buoys.append((bx, by, kind))
                                placed = True
                        if placed:
                            pairs.append((cx, cy))
                    t += 16.0
                acc = (acc + L) % 16.0
        sp = [self.proj(gx, gy, WATER_Z) for gx, gy, _, _ in self.surf]
        self.surf_sx = np.array([q[0] for q in sp], dtype=np.float32)
        self.surf_sy = np.array([q[1] for q in sp], dtype=np.float32)
        open_set = set(self.open_water)
        self.canal_water = [t for t in self.water
                            if t not in open_set and t in boating and sum((t[0] + dx, t[1] + dy) in self.water_set
                                                         for dx, dy in DIRS) >= 2]
        self.road_graph = build_graph([pc for rc, pts in self.data.get("roads") or []
                                       for pc in clip_polyline(pts, n)])
        self.rail_graph = build_graph([pc for pts in self.data.get("rails") or []
                                       for pc in clip_polyline(pts, n)])
        self.tram_edges = set()              # pieces of track that carry trams, not trains
        idx = {q: i for i, q in enumerate(self.rail_graph[0])}
        for line, tram in zip(self.data.get("rails") or [], self.data.get("rail_tram") or ()):
            if tram:
                for pc in clip_polyline(line, n):
                    ids = [idx.get((round(q[0], 2), round(q[1], 2))) for q in pc]
                    for i, j in zip(ids, ids[1:]):
                        self.tram_edges |= {(i, j), (j, i)}
        self.over = Overpasses(self.data)
        self.left_hand = left_hand_traffic(self.data["lat"], self.data["lon"])
        # graph nodes at tunnel mouths: movers that drive in come out of another one
        self.portal_nodes = {}
        for k, graph in (("road", self.road_graph), ("rail", self.rail_graph)):
            idx = {q: i for i, q in enumerate(graph[0])}
            found = []
            for rec in self.data.get("portals", ()):
                i = idx.get((round(rec[0], 2), round(rec[1], 2)))
                if rec[4] == k and i is not None and len(graph[1][i]) == 1:
                    found.append(i)
            self.portal_nodes[k] = found
        # how long the cutting at each is
        self.cutting = {}
        for g in tunnel_mouths(self.data):
            idx = {q: i for i, q in enumerate((self.road_graph if g[4] == "road" else self.rail_graph)[0])}
            for q in g[8]:
                if q in idx:
                    self.cutting[(g[4], idx[q])] = g[7]
        # the unbranched way in to each: directed piece of road -> (tiles left after it, mouth)
        self.way_to = {}
        for k, (nodes, adj) in (("road", self.road_graph), ("rail", self.rail_graph)):
            for m in self.portal_nodes[k]:
                prev, at, far = None, m, 0.0
                while far < 1.5:
                    on = [q for q in adj[at] if q != prev]
                    if len(on) != 1:
                        break
                    self.way_to[(k, on[0], at)] = (far, m)
                    far += math.dist(nodes[at], nodes[on[0]])
                    prev, at = at, on[0]
        # each mouth leads to the one ahead that faces it (nearest, least sideways)
        self.portal_exit = {}
        for k, graph in (("road", self.road_graph), ("rail", self.rail_graph)):
            nodes, adj = graph
            info = []
            for i in self.portal_nodes[k]:
                (ex, ey), (bx, by) = nodes[i], nodes[adj[i][0]]
                L = math.hypot(ex - bx, ey - by) or 1
                info.append((i, ex, ey, (ex - bx) / L, (ey - by) / L))
            for i, ex, ey, dx, dy in info:
                best = None
                for j, ox, oy, qx, qy in info:
                    ahead = (ox - ex) * dx + (oy - ey) * dy
                    if j == i or ahead <= 0 or dx * qx + dy * qy > -0.3:
                        continue
                    cost = ahead + 3 * abs(-(ox - ex) * dy + (oy - ey) * dx)
                    if best is None or cost < best[0]:
                        best = (cost, j)
                if best:
                    self.portal_exit[(k, i)] = best[1]
        # tracks with a road or building standing over them: trains pass underneath
        self.covered = {tuple(c) for c in self.data.get("covered", ())}
        self.cover_segs = {c: [] for c in self.covered}
        for rc, pts in self.data.get("roads") or []:
            for a, b in zip(pts, pts[1:]):
                for tx in range(int(min(a[0], b[0])) - 1, int(max(a[0], b[0])) + 2):
                    for ty in range(int(min(a[1], b[1])) - 1, int(max(a[1], b[1])) + 2):
                        if (tx, ty) in self.cover_segs:
                            self.cover_segs[(tx, ty)].append((a, b, ROAD_W[rc] + 0.12))

        self.herds = self.pastures()
        # fountains in plain view: (sx, sy, jet height in px); shut off while there is snow
        self.fountains = []
        for o in self.data.get("objects", ()) if self.season != "snow" else ():
            if o[0] == "fountain":
                sx, sy = (int(v) for v in self.proj(o[1], o[2]))
                if 0 <= sx < self.depth.shape[0] and 0 <= sy < self.depth.shape[1] and \
                        self.depth[sx, sy] <= int(o[1]) + int(o[2]) + 1:
                    self.fountains.append((sx, sy, 7 + min(7, 2 * int(o[3]))))
        # how busy each stretch of road is, by its class and surroundings
        busy = built_up(self.data)
        index = {q: i for i, q in enumerate(self.road_graph[0])}
        self.traffic = {}                    # (node, node) -> cars per tile
        for rc, pts in self.data.get("roads") or []:
            for pc in clip_polyline(pts, n):
                ids = [index[(round(q[0], 2), round(q[1], 2))] for q in pc]
                for i, j in zip(ids, ids[1:]):
                    if i != j:
                        mx = (self.road_graph[0][i][0] + self.road_graph[0][j][0]) / 2
                        my = (self.road_graph[0][i][1] + self.road_graph[0][j][1]) / 2
                        through, local = TRAFFIC.get(rc, TRAFFIC[1])
                        b = float(busy[min(n - 1, max(0, int(my))), min(n - 1, max(0, int(mx)))])
                        self.traffic[(i, j)] = self.traffic[(j, i)] = through + local * b
        # one-way streets: the steps against the way they run
        self.no_entry = set()
        metas = self.data.get("road_meta") or []
        for (rc, pts), m in zip(self.data.get("roads") or [], metas):
            if not m[0]:
                continue
            for pc in clip_polyline(pts, n):
                ids = [index[(round(q[0], 2), round(q[1], 2))] for q in pc]
                for i, j in zip(ids, ids[1:]):
                    if i != j:
                        self.no_entry.add((j, i))
        two_way = {(i, j) for i, j in self.traffic if (i, j) not in self.no_entry and (j, i) not in self.no_entry}
        self.no_entry -= two_way          # (a one-way and a two-way road sharing a stretch)
        # the lanes each way along each piece of road: offsets from the center line to
        # the driving side, curb lane first, matching the lines painted on it
        self.edge_lanes = {}
        for (rc, pts), m in zip(self.data.get("roads") or [], metas or [[0, 0]] * len(self.data.get("roads") or [])):
            w = ROAD_W.get(rc, ROAD_W[1])
            ow, ln = m[0], m[1]
            if ow:
                k = min(ln or (3 if rc == 3 else 2 if rc == 2 else 1), max(1, int(2 * w / 0.2)))
                offs = tuple(sorted((-w + 2 * w * (j + 0.5) / k for j in range(k)), reverse=True))
            else:
                k = min(max(1, (ln or 2) // 2), max(1, int(w / 0.2)))
                offs = two_way_lane_centers(w, k)
            for pc in clip_polyline(pts, n):
                ids = [index[(round(q[0], 2), round(q[1], 2))] for q in pc]
                for i, j in zip(ids, ids[1:]):
                    if i != j:
                        self.edge_lanes[(i, j)] = self.edge_lanes[(j, i)] = offs
        # where cars come in from beyond the map: an open end at the edge, leading inwards
        adj = self.road_graph[1]
        self.entries = [i for i, q in enumerate(self.road_graph[0]) if len(adj[i]) == 1 and
                        min(q[0], q[1], n - q[0], n - q[1]) < 0.6 and
                        (i, adj[i][0]) not in self.no_entry]

    def place_cars(self, rng):
        """Cars for this hour, spread over the roads by how busy each one is."""
        h, weekend = self.clock()
        k = curve(h, ((0, .35), (3, .22), (5, .3), (8, 1), (10, .8), (15, .85), (17, 1), (20, .6), (24, .3)))
        if weekend:
            k = min(k, 0.75)
        nodes = self.road_graph[0]
        segs = [q for q in self.traffic if q[0] < q[1]]
        load = [self.traffic[q] * math.hypot(nodes[q[0]][0] - nodes[q[1]][0], nodes[q[0]][1] - nodes[q[1]][1])
                for q in segs]
        count = min(MAX_CARS, int(sum(load) * k + 0.5))
        cars = []
        for a, b in (rng.choices(segs, load, k=count) if count else ()):
            car = GraphMover(self, self.road_graph, rng, rng.uniform(0.9, 1.7), 0.11)
            if (a, b) in self.no_entry:
                a, b = b, a
            elif (b, a) not in self.no_entry and rng.random() < 0.5:
                a, b = b, a
            car.a, car.b = a, b
            car.t = rng.random() * car.seg_len()
            car.li = rng.randrange(len(self.edge_lanes.get((a, b), (0,))))
            car.lane = car.lane_target()
            cars.append(car)
        return cars

    def pastures(self):
        """Fenced pastures big enough for cattle, as lists of tiles."""
        n = self.n
        todo = {(x, y) for y in range(n) for x in range(n)
                if self.tiles[y][x] == FARM and self.aux[y][x] // 256 == PASTURE}
        out = []
        while todo:
            first = min(todo)
            todo.remove(first)
            body, stack, a = [], [first], self.aux[first[1]][first[0]]
            while stack:
                x, y = stack.pop()
                body.append((x, y))
                for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                    if q in todo and self.aux[q[1]][q[0]] == a:
                        todo.remove(q)
                        stack.append(q)
            if len(body) >= 12:
                out.append(sorted(body))
        return out

    def clock(self):
        """(hour, weekend?) at this city now."""
        import datetime as _dt
        t = _dt.datetime.now(_dt.timezone.utc) + \
            _dt.timedelta(seconds=city_utc_offset(self.name, self.data.get("lon", 0)))
        h = t.hour + t.minute / 60
        if Saver.hour_override is not None:
            h = Saver.hour_override
        elif Saver.sun_override is not None:             # test pictures: match the light asked for
            h = 13.0 if Saver.sun_override > 0 else 1.0
        return h, t.weekday() >= 5

    def park_cars(self):
        """Fill the parking lots to suit the hour and what stands around them."""
        h, weekend = self.clock()
        work = curve(h, ((0, .04), (6, .06), (9, .75), (12, .9), (16, .85), (19, .45), (22, .12), (24, .04)))
        home = curve(h, ((0, .95), (6, .9), (9, .45), (15, .4), (19, .8), (24, .95)))
        plant = curve(h, ((0, .12), (6, .3), (8, .9), (15, .85), (18, .25), (24, .12)))
        if weekend:
            work, home, plant = work * 0.75, max(home, 0.7), plant * 0.25
        shopping = curve(h, ((6, .02), (9, .35), (11, .8), (13, 1), (17, 1), (19, .7), (20.5, .4), (22, .1), (23, .02)))
        if not weekend:
            shopping *= 0.85
        sun = self.beach_crowd(None)
        s = self.surface
        self.parked = 0
        for (com, res, ind, beach, trade), luck, bays in self.life.get("lots", ()):
            x = (com * work + res * home + ind * plant + beach * sun) * luck
            full = 0.94 * (1 - math.exp(-0.55 * x ** 0.6))
            shoppers = min(0.92, trade * shopping * math.sqrt(luck))
            full = 1 - (1 - full) * (1 - shoppers)
            for sx, sy, col in bays[:int(len(bays) * full + 0.5)]:
                if col >= 0:
                    c = CAR_COLORS[col]
                    s.fill(c, (sx - 1, sy - 2, 3, 2))
                    s.fill(shade(c, 0.6), (sx - 1, sy, 3, 1))
                    self.parked += 1

    def beach_crowd(self, weather):
        """0..1: how good it is to lie on a beach here now: warmth, hour, weather, day."""
        import datetime as _dt
        h, weekend = self.clock()
        cl = self.data.get("climate")
        if cl:
            t = cl["t"][_dt.date.today().month - 1]
            if Saver.season_override == "summer":
                t = max(cl["t"])
            elif Saver.season_override in ("winter", "snow"):
                t = min(cl["t"])
            warm = curve(t, ((14, 0), (17, .2), (20, .6), (23, 1), (31, 1), (35, .45)))
        else:
            warm = {"summer": 0.9, "spring": 0.15, "autumn": 0.1}.get(self.season, 0)
        day = curve(h, ((7, 0), (9, .15), (11, .8), (13, 1), (16, 1), (18, .45), (20, 0)))
        sky = {None: 1, "cloudy": 0.5, "fog": 0.2}.get(weather, 0)
        return warm * day * sky * (1 if weekend else 0.75)

    def set_beach(self, weather):
        """Put out (or pack up) the umbrellas and towels for this weather."""
        crowd = self.beach_crowd(weather)
        if abs(crowd - getattr(self, "_crowd", -1)) < 0.05:
            return
        self._crowd = crowd
        s = self.surface
        for pos, old in reversed(getattr(self, "_sand", ())):
            s.blit(old, pos)
        self._sand = []
        painter = BeachPainter(self.proj)
        for kind, gx, gy, r, lim in self.life.get("beach", ()):
            if lim < crowd:
                sx, sy = self.proj(gx, gy, 0)
                box = pygame.Rect(int(sx) - 8, int(sy) - 12, 18, 19).clip(s.get_rect())
                old = pygame.Surface(box.size, 0, s)     # (subsurface.copy() would blend when put back)
                old.blit(s, (0, 0), box)
                self._sand.append((box.topleft, old))
                painter.beach_thing(s, kind, gx, gy, r)

    def under_building(self, gx, gy):
        """A street-level car on a lane that runs beneath a building."""
        c = (int(gx), int(gy))
        return c in self.covered and 0 <= c[0] < self.n and 0 <= c[1] < self.n and self.tiles[c[1]][c[0]] in BUILDING

    def under_cover(self, gx, gy):
        c = (int(gx), int(gy))
        if c not in self.covered:
            return False
        if self.tiles[c[1]][c[0]] != ROAD:
            return True
        return any(seg_dist(gx, gy, a, b) < w for a, b, w in self.cover_segs[c])

    # light on towers: lobby, then the colors around the top
    # (none of them warm or white: that's what shop fronts look like)
    CROWNS = ((255, 214, 150), (70, 130, 255), (215, 70, 200), (50, 205, 170), (140, 90, 255))
    # street light by kind of lamp: reach in px, color (side street, street, main road, lantern, sports ground)
    LAMP_LIGHT = ((13, (255, 186, 104)), (17, (255, 192, 112)), (21, (244, 226, 196)), (11, (255, 206, 132)),
                  (76, (196, 208, 218)))

    @property
    def lights(self):
        """What to add to the darkened view at night: the ground and walls in the
        light of street lamps and floodlights, lit windows, shop fronts, neon, and
        all of that mirrored in the water.  Built on first use, for the hour it is."""
        if self._lights is None:
            import numpy as np
            h, _ = self.clock()
            evening = curve(h, ((0, .5), (2, .28), (4.5, .28), (7, .85), (9, 1), (17, 1), (22, 1), (23.9, .5)))
            rgb = pygame.surfarray.pixels3d(self.surface)
            # one packed color key, then cheap exact matches for the marker colors
            key = (rgb[..., 0].astype(np.uint32) << 16) | (rgb[..., 1].astype(np.uint32) << 8) | rgb[..., 2]

            signs = np.array([c[0] << 16 | c[1] << 8 | c[2] for c in (*NEON, SHOP_GLASS)], dtype=np.uint32)
            cand = np.nonzero((key >= signs.min()) & (key <= signs.max()) & ((key & 255) != 150))
            ck = key[cand]

            def where(c):
                sel = ck == (c[0] << 16 | c[1] << 8 | c[2])
                return cand[0][sel], cand[1][sel]

            W, H = key.shape
            depth = self.depth
            # 1: light falling on things, as a fraction (of 255) of their daytime color
            shine = np.zeros((W, H, 3), dtype=np.uint8)
            lamps = np.array(self.life.get("lamps") or np.zeros((0, 8)), dtype=np.int32).reshape(-1, 8)
            if not 16 <= h < 22.5:
                lamps = lamps[lamps[:, 6] != 4]         # no game on: the sports ground is dark
            for band, (inner, outer, k) in enumerate(((0.8, 1.0, 0.17), (0.58, 0.8, 0.36), (0.33, 0.58, 0.6),
                                                      (0.0, 0.33, 0.85))):      # dimmest first
                for style, (reach, col) in enumerate(self.LAMP_LIGHT[:4]):
                    L_ = lamps[lamps[:, 6] == style]
                    if not len(L_):
                        continue
                    c = np.array([v * k for v in col], dtype=np.uint8)
                    for dx in range(-reach, reach + 1):
                        for dy in range(-reach // 2, reach // 2 + 1):
                            d = math.hypot(dx, dy * 2) / reach
                            if not (inner <= d < outer or d == inner == 0):
                                continue
                            px, py = L_[:, 4] + dx, L_[:, 5] + dy
                            ok = (px >= 0) & (px < W) & (py >= 0) & (py < H)
                            px, py = px[ok], py[ok]
                            vis = depth[px, py] <= L_[ok, 7]
                            shine[px[vis], py[vis]] = c
            # sports grounds: the masts' light adds up to one even, soft-edged pool
            reach, col = self.LAMP_LIGHT[4]
            flood = {}
            dx, dy = np.meshgrid(np.arange(-reach, reach + 1), np.arange(-reach // 2, reach // 2 + 1), indexing="ij")
            fall = np.clip(1 - np.hypot(dx, dy * 2) / reach, 0, 1) ** 1.2
            for x, y, lim in lamps[lamps[:, 6] == 4][:, [4, 5, 7]].tolist():
                x0, x1 = max(0, x - reach), min(W, x + reach + 1)
                y0, y1 = max(0, y - reach // 2), min(H, y + reach // 2 + 1)
                if x1 <= x0 or y1 <= y0:
                    continue
                f = fall[x0 - x + reach:x1 - x + reach, y0 - y + reach // 2:y1 - y + reach // 2]
                if not flood:
                    flood["all"] = np.zeros((W, H), dtype=np.float32)
                flood["all"][x0:x1, y0:y1] += f * (depth[x0:x1, y0:y1] <= lim)
            if flood:
                px, py = np.nonzero(flood["all"] > 0.06)
                k = np.minimum(1, flood["all"][px, py] / 0.75)
                k = np.ceil(k * 6) / 6 * 0.78                      # in a few steps, like the street lamps
                shine[px, py] = np.maximum(shine[px, py], (k[:, None] * np.array(col)).astype(np.uint8))
                del flood
            # floodlit churches, domes; stadiums and some sports grounds in the evening
            if self._marks is not None:
                if h >= 17 or h < 1.5:
                    self.uplight(shine, LANDMARK, (255, 188, 108))
                if 17 <= h < 23:
                    self.uplight(shine, STADIUM, (196, 210, 235))
            # shop windows spill onto the sidewalk
            sx, sy = where(SHOP_GLASS)
            if h >= 23.5 or h < 6:                      # most have closed
                on = (sx // 24 * 7 + sy // 24 * 5) % 4 == 0
                sx, sy = sx[on], sy[on]
            for dy in range(6, 0, -1):
                py = np.minimum(sy + dy, H - 1)
                free = depth[sx, py] <= depth[sx, sy]
                shine[sx[free], py[free]] = np.maximum(shine[sx[free], py[free]],
                                                       np.array((230, 190, 120)) * (7 - dy) // 8)
            strips = []
            for x0, y0, x1, y1, up, lim, kind in self.life.get("strips", ()):
                m = abs(x1 - x0) + 1
                px = np.linspace(x0, x1, m).astype(np.int32)
                py = np.linspace(y0, y1, m).astype(np.int32) - up
                ok = (px >= 0) & (px < W) & (py >= 20) & (py < H - 20)
                px, py = px[ok], py[ok]
                if not len(px) or (kind == 0 and h >= 1 and h < 6):
                    continue
                c = np.array(self.CROWNS[kind])
                # (down the wall from the top; up the wall and over the sidewalk from a lobby)
                for dy in (range(-7, 6) if kind == 0 else range(0, 22)):
                    k = 1 - abs(dy) / (8 if kind == 0 else 22)
                    qy = py + dy
                    free = depth[px, qy] == lim if dy <= 0 or kind else depth[px, qy] <= lim
                    shine[px[free], qy[free]] = np.maximum(shine[px[free], qy[free]], c * k)
                if kind:
                    free = depth[px, py] == lim
                    strips.append((px[free], py[free], c))
            arr = np.zeros((W, H, 3), dtype=np.uint8)
            for i in range(3):
                arr[..., i] = rgb[..., i].astype(np.uint16) * shine[..., i] >> 8
            del shine
            if self.season == "snow":
                # snow stays bright at night (reflected city light): bluish-white ground
                r, g, b = (rgb[..., i].astype(np.int16) for i in range(3))
                snow = (r > 200) & (b >= r + 4) & (g >= r)
                arr[snow] = np.maximum(arr[snow], (26, 32, 46))
                del r, g, b, snow
            # 2: things that shine themselves
            glow = np.zeros((W, H, 3), dtype=np.uint8)
            glow[sx, sy] = (236, 196, 120)
            for px, py, c in strips:
                glow[px, py] = c * (0.8 if c[0] == 255 else 0.5)
            lit = key == (250 << 16 | 230 << 8 | 150)
            top = lit.copy()
            top[:, 1:] &= ~lit[:, :-1]
            wx, wy = np.nonzero(top)                    # (a window is two pixels tall)
            del lit, top
            dice = (wx * 7919 + wy * 104729) % 1000
            hue = (wx * 31 + wy * 17) % 20
            cols = np.array([(255, 208, 112)] * 11 + [(255, 188, 92)] * 5 + [(226, 232, 226)] * 4, dtype=np.uint8)
            on = dice < evening * 1000
            wx, wy, hue, dice = wx[on], np.minimum(wy[on], H - 2), hue[on], dice[on]
            tv = dice % 45 == 0
            self.tvs = np.stack((wx[tv], wy[tv]), 1).tolist()
            wx, wy, hue = wx[~tv], wy[~tv], hue[~tv]
            glow[wx, wy] = glow[wx, wy + 1] = cols[hue]
            self.windows_lit = np.stack((wx, wy), 1).tolist()
            # homes: someone is in at about two out of three
            hk = HOUSE_WINDOW[0] << 16 | HOUSE_WINDOW[1] << 8 | HOUSE_WINDOW[2]
            for x, y in self.life.get("homes", ()):
                if not (0 <= x < W - 1 and 0 <= y < H - 1) or (x * 13 + y * 29) % 100 >= 68 * evening:
                    continue
                pane = key[x:x + 2, y:y + 2] == hk
                if (x + y) % 11 == 0 and pane.all():
                    self.tvs.append([x, y])
                else:
                    glow[x:x + 2, y:y + 2][pane] = (255, 198, 104)
            for c, shining in zip(NEON, NEON_GLOW):
                px, py = where(c)
                if Saver.calm:
                    glow[px, py] = [v // 2 for v in shining]
                    continue
                halo = np.array([int(v * 0.35) for v in shining], dtype=np.uint16)
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    hx, hy = np.clip(px + dx, 0, W - 1), np.clip(py + dy, 0, H - 1)
                    glow[hx, hy] = np.minimum(255, glow[hx, hy] + halo)
                glow[px, py] = shining
            del key, rgb
            for x0, y0, x1, y1, gx, gy, style, lim in lamps.tolist():
                for x, y in ((x0, y0), (x1, y1)):
                    if depth[x, y] <= lim:
                        glow[x, y] = (255, 244, 214) if style == 2 else (255, 226, 160)
                        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                            q = (x + dx, y + dy)
                            if depth[q] <= lim and not glow[q].any():
                                glow[q] = (84, 62, 34)
            # 3: the shining things again in the water: short streaks from the waterline down
            wet = (self.watermask & (depth == 0)).T.copy()           # (row by row: much faster)
            rows = glow.transpose(1, 0, 2).copy()
            run = np.zeros((W, 3), dtype=np.float32)
            some, shiny = wet.any(1), rows.reshape(H, -1).any(1)
            for y in range(H if some.any() else 0):
                w = wet[y]
                if not some[y]:
                    run *= 0.955
                else:
                    run *= np.where(w, 0.9, 0.955)[:, None]
                if shiny[y]:
                    dry = ~w
                    run[dry] = np.maximum(run[dry], rows[y][dry])
                if some[y] and y % 3 != 1:
                    arr[w, y] = np.maximum(arr[w, y], (run[w] * (0.75 if y % 3 else 0.5)).astype(np.uint8))
            del rows, wet
            np.maximum(arr, glow, out=arr)
            self._lights = pygame.surfarray.make_surface(arr)
            if pygame.display.get_surface() is not None:
                self._lights = self._lights.convert()
            self._marks = None
        return self._lights

    def uplight(self, shine, mark, col):
        """Lamps at the foot of the walls: bright at the bottom, fading upwards in
        a few steps, with the roof and spire left just readable."""
        import numpy as np
        marks, depth = self._marks == mark, self.depth
        cols = np.nonzero(marks.any(1))[0]
        if not len(cols):
            return
        marks, depth = marks[cols], depth[cols]
        fall = np.array([[int(c * max(0.16, round(0.8 * math.exp(-k / 11) * 8) / 8)) for c in col]
                         for k in range(80)], dtype=np.uint8)
        up = np.zeros(len(cols), dtype=np.int32)         # px above the foot of the wall
        below = np.zeros(len(cols), dtype=bool)
        for y in range(marks.shape[1] - 2, -1, -1):
            m = marks[:, y]
            if m.any():
                # (where something nearer hides the foot, we only see the dimmer part)
                start = np.where(depth[:, y + 1] > depth[:, y], 14, 0)
                up = np.where(m, np.where(below, up + 1, start), 0)
                shine[cols[m], y] = fall[np.minimum(up[m], 79)]
            below = m

    BOATING_MIN = 250        # tiles (10 ha): smaller ponds and lakes get no boats

    def boating_water(self):
        """Water tiles of bodies big enough for boats.  Water under bridges and piers
        joins up; a body cut off by the map edge counts from a smaller visible size."""
        n = self.n
        wet = {(x, y) for y in range(n) for x in range(n)
               if self.tiles[y][x] in (WATER, PIER) or
               (self.tiles[y][x] in (ROAD, RAIL) and self.aux[y][x] & BRIDGE_FLAG)}
        out = set()
        while wet:
            body, todo = set(), [wet.pop()]
            while todo:
                x, y = todo.pop()
                body.add((x, y))
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        q = (x + dx, y + dy)
                        if q in wet:
                            wet.remove(q)
                            todo.append(q)
            edge = any(x in (0, n - 1) or y in (0, n - 1) for x, y in body)
            if len(body) >= (100 if edge else self.BOATING_MIN):
                out |= body
        return out

    def is_water(self, x, y):
        return 0 <= x < self.n and 0 <= y < self.n and self.tiles[y][x] == WATER

    def open_in_front(self, x, y):
        """No building in the next two tiles towards the viewer: nothing there that
        should hide a car up on a deck."""
        memo = self.__dict__.setdefault("_open_front", {})
        k = (x, y)
        if k not in memo:
            n, t = self.n, self.tiles
            memo[k] = not any(0 <= x + dx < n and 0 <= y + dy < n and t[y + dy][x + dx] in BUILDING
                              for dx, dy in ((1, 0), (0, 1), (1, 1), (2, 0), (0, 2), (2, 1), (1, 2)))
        return memo[k]

    def bridge(self, x, y):
        return (x, y) in self.roads and self.aux[y][x] & BRIDGE_FLAG or \
            (x, y) in self.rails and self.aux[y][x] & BRIDGE_FLAG


def steam_pick(gx, gy):
    """Which vents/chimneys steam in winter (~10% of candidates: ~4% of buildings)."""
    return (int(gx * 37) + int(gy * 53)) % 10 < 1


def tame(c, lo=46, hi=232):
    """Mapped colors as the shading can show them: 'black' becomes dark glass or
    stone rather than a hole, pure white stops short of glare, neon calms down."""
    r, g, b = c[:3]
    lum = 0.3 * r + 0.59 * g + 0.11 * b
    grey = (lum, lum, lum)
    r, g, b = [x + (gx - x) * 0.2 for x, gx in zip((r, g, b), grey)]     # a touch less saturated
    if lum < lo:
        k = (lo - lum) / max(1, 255 - lum)
        r, g, b = r + (255 - r) * k, g + (255 - g) * k, b + (255 - b) * k + 4
    elif lum > hi:
        k = hi / lum
        r, g, b = r * k, g * k, b * k
    return (int(min(255, r)), int(min(255, g)), int(min(255, b)))


SETTINGS = os.path.expanduser("~/.config/city-scroller/settings.json")


def load_settings():
    """Optional settings file, e.g. {"calm": true, "scale": 3}."""
    try:
        with open(SETTINGS) as f:
            v = json.load(f)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def release_memory():
    """Hand the scratch memory of loading a city (and the last one's maps) back to
    the system: freed memory otherwise stays with the process, and grows each city."""
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass                     # (not glibc: nothing to do)


def on_battery():
    """True when running on battery (Linux sysfs; anything unknown counts as mains)."""
    base = "/sys/class/power_supply"
    try:
        mains = []
        for d in os.listdir(base):
            try:
                with open(os.path.join(base, d, "type")) as f:
                    if f.read().strip() != "Mains":
                        continue
                with open(os.path.join(base, d, "online")) as f:
                    mains.append(f.read().strip() == "1")
            except OSError:
                continue
        return bool(mains) and not any(mains)
    except OSError:
        return False


# neon signs are painted in these exact colors; at night the lights layer finds
# them and makes them glow (so whatever stands in front hides the glow too)
NEON = ((237, 73, 151), (73, 207, 231), (241, 203, 61), (121, 233, 107), (181, 97, 241))
HOUSE_WINDOW = (57, 67, 85)
SHOP_GLASS = (240, 220, 160)
NEON_GLOW = ((255, 90, 185), (90, 235, 255), (255, 225, 95), (150, 255, 130), (210, 130, 255))


def stitch_routes(routes, join=0.6, min_len=12):
    """OSM ferry routes come in pieces; join pieces whose ends meet and drop
    stubs too short for a ferry to visibly travel (they'd just blink)."""
    segs = [[tuple(p) for p in r] for r in routes if len(r) > 1]
    close = lambda a, b: math.hypot(a[0] - b[0], a[1] - b[1]) < join
    out = []
    while segs:
        r = segs.pop()
        grown = True
        while grown:
            grown = False
            for i, q in enumerate(segs):
                if close(r[-1], q[0]):
                    r = r + q[1:]
                elif close(r[-1], q[-1]):
                    r = r + q[::-1][1:]
                elif close(r[0], q[-1]):
                    r = q[:-1] + r
                elif close(r[0], q[0]):
                    r = q[::-1][:-1] + r
                else:
                    continue
                segs.pop(i)
                grown = True
                break
        if sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(r, r[1:])) >= min_len:
            out.append([list(p) for p in r])
    out.sort(key=lambda r: -len(r))
    return out


def build_graph(lines):
    nodes, index, adj = [], {}, []
    for pts in lines:
        prev = None
        for q in pts:
            k = (round(q[0], 2), round(q[1], 2))
            i = index.get(k)
            if i is None:
                i = index[k] = len(nodes)
                nodes.append(k)
                adj.append([])
            if prev is not None and prev != i and i not in adj[prev]:
                adj[prev].append(i)
                adj[i].append(prev)
            prev = i
    return nodes, adj


def season_for(lat, lon, when=None, climate=None, depth=None):
    """'spring' / 'summer' / 'autumn' / 'winter' / 'snow' for today at this place.
    Meteorological seasons, flipped south of the equator; warm places stay green.
    'snow' follows the real snow depth (m) when known, else the climate records."""
    import datetime as _dt
    month = m = (when or _dt.date.today()).month
    cold = min(climate["t"]) if climate else None
    if abs(lat) < 31 and (cold is None or cold >= 5) or \
            cold is not None and cold >= (8 if climate.get("dry") == 2 else 15):
        return "summer"         # tropics, subtropics, hot deserts: no real winter
    if lat < 0:
        m = (m + 5) % 12 + 1
    s = {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
         6: "summer", 7: "summer", 8: "summer"}.get(m, "autumn")
    if s == "summer":
        return s
    if depth is not None:
        return "snow" if depth >= SNOW_COVER else s
    if climate:
        return "snow" if climate["t"][month - 1] <= -1 else s
    if s == "winter" and lat > 40.5 and -100 < lon < -30:      # no records: a rough guess
        return "snow"
    return s


SNOW_COVER = 0.02        # meters of snow lying before the ground turns white


def sun_elevation(lat, lon, when=None):
    """Solar elevation in degrees for a place, from the real UTC clock
    (NOAA-style approximation, good to well under a degree)."""
    import datetime as _dt
    t = when or _dt.datetime.now(_dt.timezone.utc)
    n = t.timetuple().tm_yday
    hours = t.hour + t.minute / 60 + t.second / 3600
    g = 2 * math.pi / 365 * (n - 1 + (hours - 12) / 24)
    eqt = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
                    - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    solar_min = hours * 60 + eqt + 4 * lon
    ha = math.radians(solar_min / 4 - 180)
    la = math.radians(lat)
    se = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    return math.degrees(math.asin(max(-1.0, min(1.0, se))))


SKY_KEYS = (   # sun elevation -> multiply tint
    (12, (255, 255, 255)),
    (3, (255, 226, 190)),
    (-1, (236, 168, 140)),
    (-5, (120, 110, 160)),
    (-9, (72, 82, 138)),
)


def sky(elev):
    """(tint color, night 0..1) for a solar elevation."""
    if elev >= SKY_KEYS[0][0]:
        tint = SKY_KEYS[0][1]
    elif elev <= SKY_KEYS[-1][0]:
        tint = SKY_KEYS[-1][1]
    else:
        for (e0, c0), (e1, c1) in zip(SKY_KEYS, SKY_KEYS[1:]):
            if e1 <= elev <= e0:
                f = (e0 - elev) / (e0 - e1)
                tint = tuple(int(a + (b - a) * f) for a, b in zip(c0, c1))
                break
    night = max(0.0, min(1.0, (1 - elev) / 8))     # lights on from ~sunset, full by -7 deg
    return tint, night


WEATHER_URL = ("https://api.open-meteo.com/v1/forecast?latitude={lat:.2f}&longitude={lon:.2f}"
               "&current=weather_code,cloud_cover,snow_depth&timezone=auto")
WEATHER_TTL = 30 * 60


def weather_from_wmo(code, cover):
    """WMO weather code -> (kind, amount).  kind None = clear."""
    table = {3: ("cloudy", 1), 45: ("fog", 1), 48: ("fog", 1),
             51: ("rain", 0.45), 53: ("rain", 0.6), 55: ("rain", 0.8), 56: ("rain", 0.6), 57: ("rain", 0.8),
             61: ("rain", 0.7), 63: ("rain", 1.0), 65: ("rain", 1.5), 66: ("rain", 0.8), 67: ("rain", 1.3),
             71: ("snow", 0.6), 73: ("snow", 1.0), 75: ("snow", 1.5), 77: ("snow", 0.6),
             80: ("rain", 0.8), 81: ("rain", 1.2), 82: ("rain", 1.6), 85: ("snow", 1.0), 86: ("snow", 1.5),
             95: ("storm", 1.5), 96: ("storm", 1.5), 99: ("storm", 1.7)}
    if code in table:
        return table[code]
    return ("cloudy", 1) if (cover or 0) >= 85 else (None, 1)


def fetch_weather(name, lat, lon, timeout=6):
    """Current weather for a city from Open-Meteo (free, no key; only the city's
    coordinates are sent).  Cached for 30 min.  Returns (kind, amount) or raises."""
    import urllib.request
    path = os.path.join(CACHE_DIR, "weather.json")
    try:
        with open(path) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    hit = cache.get(name)
    if hit and "snow" in hit and time.time() - hit["t"] < WEATHER_TTL:
        return tuple(hit["w"])
    req = urllib.request.Request(WEATHER_URL.format(lat=lat, lon=lon),
                                 headers={"User-Agent": "city-scroller-screensaver/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        js = json.load(r)
    cur = js["current"]
    w = weather_from_wmo(cur.get("weather_code"), cur.get("cloud_cover"))
    cache[name] = {"t": time.time(), "w": list(w), "code": cur.get("weather_code"),
                   "utc_off": js.get("utc_offset_seconds"), "snow": cur.get("snow_depth")}
    tmp = f"{path}.{os.getpid()}.{time.monotonic_ns()}.tmp"
    with open(tmp, "w") as f:
        json.dump(cache, f)
    os.replace(tmp, path)
    return w


_no_net_until = 0.0


def snow_depth(name, lat, lon):
    """Snow lying at a city now, in meters: from a weather report up to 12 h old, else
    asked for (briefly).  None when it can't be found out."""
    global _no_net_until
    try:
        with open(os.path.join(CACHE_DIR, "weather.json")) as f:
            hit = json.load(f).get(name, {})
        if "snow" in hit and time.time() - hit["t"] < 12 * 3600:
            return hit["snow"]
    except (OSError, ValueError):
        pass
    if time.monotonic() < _no_net_until:
        return None
    try:
        fetch_weather(name, lat, lon, timeout=3)
        with open(os.path.join(CACHE_DIR, "weather.json")) as f:
            return json.load(f)[name]["snow"]
    except Exception:                      # offline: don't hold up every city change
        _no_net_until = time.monotonic() + 600
        return None


def ground_season(data):
    """The season a city should be drawn in right now."""
    if Saver.season_override is not None:
        return Saver.season_override
    lat, lon, cl = data["lat"], data["lon"], data.get("climate")
    if season_for(lat, lon, climate=cl, depth=0) == "summer":
        return "summer"                    # snow isn't a question here
    return season_for(lat, lon, climate=cl, depth=snow_depth(data["name"], lat, lon))


def city_utc_offset(name, lon):
    """Seconds east of UTC for the city: from the last weather fetch (Open-Meteo
    reports the local offset, DST included), else a guess from the longitude."""
    try:
        with open(os.path.join(CACHE_DIR, "weather.json")) as f:
            off = json.load(f).get(name, {}).get("utc_off")
        if off is not None:
            return off
    except (OSError, ValueError):
        pass
    return round(lon / 15) * 3600


def fireworks_due(lat, lon, utc_off, when=None):
    """True during a fireworks show at this place: New Year's at local midnight
    everywhere, July 4th in the US, Bastille Day in France."""
    import datetime as _dt
    t = (when or _dt.datetime.now(_dt.timezone.utc)) + _dt.timedelta(seconds=utc_off)
    m, d, h, mi = t.month, t.day, t.hour, t.minute
    if (m, d) == (1, 1) and h == 0 and mi < 25:
        return True
    if (m, d) == (12, 31) and h == 23 and mi >= 58:
        return True
    if 24 < lat < 50 and -125 < lon < -66 and (m, d) == (7, 4) and 21 <= h < 23:
        return True
    if 41 < lat < 51.5 and -5 < lon < 9.7 and ((m, d) == (7, 14) and h == 23 or (m, d) == (7, 15) and h == 0 and mi < 30):
        return True
    return False


# cattle: (body, patches, face)
BREEDS = (((236, 234, 228), (38, 36, 38), (38, 36, 38)),         # black and white
          ((236, 234, 228), (38, 36, 38), (236, 234, 228)),
          ((132, 78, 48), (132, 78, 48), (132, 78, 48)),         # brown
          ((146, 70, 44), (146, 70, 44), (238, 232, 222)),       # red with a white face
          ((46, 42, 44), (46, 42, 44), (46, 42, 44)),            # black
          ((190, 138, 88), (226, 206, 178), (206, 160, 112)))    # fawn
ZEBU = (((214, 206, 194), (196, 186, 172), (186, 176, 162)), ((150, 100, 66), (150, 100, 66), (128, 84, 56)))


def herd_sizes(pastures, season):
    """Pastures with a herd, and how many head: not every field is in use, and many
    cattle are indoors while there is snow on the ground."""
    out = []
    biggest = max(pastures, key=len, default=None)        # always in use
    share = (0.35 if season == "snow" else 0.7) if len(pastures) > 2 else 1
    share *= min(1, 800 / (sum(map(len, pastures)) / 9 * share + 1))     # cattle country: spread them out
    for tiles in pastures:
        r = random.Random(len(tiles) * 977 + tiles[0][0] * 131 + tiles[0][1])
        if r.random() > share and tiles is not biggest:
            continue
        size = min(16, max(4, int(len(tiles) / r.uniform(7, 14))))
        out.append((tiles, size))
    return out


class Cow:
    """Grazes, ambles a few steps now and then, lies down at night."""

    def __init__(self, city, tiles, herd, k, rng):
        self.city = city
        self.tiles = set(tiles)
        r = random.Random(f"{city.name}{tiles[0]}{k}")
        h = random.Random(f"{city.name}{tiles[0]}")
        cl = city.data.get("climate")
        kinds = ZEBU if cl and min(cl["t"]) >= 17 else BREEDS
        b = h.randrange(len(kinds))
        if kinds is BREEDS and b < 2:
            b = r.randrange(2)               # black-and-whites: each a bit different
        self.coat = kinds[b]
        self.calf = r.random() < 0.15
        cx, cy = h.choice(tiles)             # the herd keeps loosely together
        for _ in range(30):
            self.gx, self.gy = cx + 0.5 + r.gauss(0, 2.2), cy + 0.5 + r.gauss(0, 2.2)
            if self.inside(self.gx, self.gy):
                break
        else:
            self.gx, self.gy = cx + r.uniform(0.2, 0.8), cy + r.uniform(0.2, 0.8)
        self.flip = r.random() < 0.5
        self.vx = self.vy = 0.0
        self.head_down = r.random() < 0.7
        self.wait = r.uniform(0, 12)
        self.lazy = r.random()

    def inside(self, gx, gy):
        """In the field and clear of the fence."""
        return all((int(gx + dx), int(gy + dy)) in self.tiles for dx in (-0.2, 0.2) for dy in (-0.2, 0.2))

    def update(self, dt, saver):
        if saver.calm:
            return
        self.wait -= dt
        if self.wait <= 0:
            if (self.vx or self.vy) or random.random() < 0.5 or self.lying(saver):
                self.vx = self.vy = 0.0
                self.head_down = random.random() < 0.7
                self.wait = random.uniform(5, 20)
            else:
                a = random.uniform(0, 2 * math.pi)
                self.vx, self.vy = math.cos(a) * 0.045, math.sin(a) * 0.045
                self.head_down = False
                self.flip = self.vx - self.vy < 0
                self.wait = random.uniform(3, 9)
        if self.vx or self.vy:
            nx, ny = self.gx + self.vx * dt, self.gy + self.vy * dt
            if self.inside(nx, ny):
                self.gx, self.gy = nx, ny
            else:
                self.vx = self.vy = 0.0

    def lying(self, saver):
        return self.lazy < (0.8 if getattr(saver, "night", 0) > 0.5 else 0.12)

    def draw(self, view, saver, ix, iy):
        sx, sy = self.city.proj(self.gx, self.gy)
        x, y = int(sx), int(sy)
        if not saver.visible(sx, sy):
            return
        depth = self.city.depth
        if not (0 <= x < depth.shape[0] and 3 <= y < depth.shape[1]) or \
                depth[x, y - 2] > int(self.gx) + int(self.gy) + 1:
            return
        body, patch, face = self.coat
        vx, vy = x - ix, y - iy
        down = self.lying(saver) and not (self.vx or self.vy)
        w = 4 if self.calf else 6
        d = -1 if self.flip else 1           # way it faces
        left = vx - w // 2
        top = vy - (3 if down or self.calf else 4)
        legs = shade(body, 0.55)
        if not down:
            step = int(self.gx * 40 + self.gy * 40) % 2 if (self.vx or self.vy) else 0
            for lx in (left + step, left + w - 1 - step):
                view.fill(legs, (lx, vy - 1, 1, 2))
        h = 2 if self.calf else 3
        view.fill(body, (left, top, w, h))
        view.fill(shade(body, 0.78), (left, top + h - 1, w, 1))
        if patch != body:
            view.fill(patch, (left + 1, top, 2, 2))
            if not self.calf:
                view.fill(patch, (left + 4, top + 1, 1, 1))
        hx = left + w if d > 0 else left - 2
        view.fill(face, (hx, top + (2 if self.head_down and not down else -1), 2, 2))


PEOPLE_CLOTHES = ((200, 60, 50), (50, 80, 160), (230, 230, 226), (40, 40, 44), (220, 180, 60),
                  (70, 130, 80), (150, 90, 150), (110, 110, 118), (230, 120, 60))
PEOPLE_SKIN = ((236, 200, 170), (205, 160, 120), (160, 110, 75), (110, 74, 50), (60, 44, 34))


def tinted(c, tint):
    return tuple(a * b // 255 for a, b in zip(c, tint))


class Fireworks:
    """Shells rise from the city and burst into falling, fading sparks."""

    COLS = ((255, 80, 80), (255, 210, 80), (120, 220, 255), (150, 255, 140), (255, 130, 230),
            (255, 255, 255), (255, 150, 60))

    def __init__(self, saver, rng):
        self.saver, self.rng = saver, rng
        self.shells = []
        self.next = 0.0

    def update(self, dt, now):
        sv, rng = self.saver, self.rng
        if now >= self.next:
            self.next = now + rng.uniform(0.25, 1.4)
            for _ in range(rng.choice((1, 1, 1, 2, 3))):        # sometimes a volley
                x = rng.uniform(0.15, 0.85) * sv.vw
                n = rng.randint(55, 85)
                sp = rng.uniform(90, 140)
                self.shells.append({
                    "t0": now, "x": sv.cam[0] + x,      # over one spot in the city, so places on the map
                    "y0": sv.cam[1] + sv.vh * rng.uniform(0.75, 1.0),
                    "y1": sv.cam[1] + sv.vh * rng.uniform(0.12, 0.4), "rise": rng.uniform(0.9, 1.4),
                    "col": rng.choice(self.COLS), "col2": rng.choice(self.COLS),
                    "parts": [(math.cos(a) * v, math.sin(a) * v) for a, v in
                              ((rng.uniform(0, 2 * math.pi), sp * rng.uniform(0.6, 1.0)) for _ in range(n))],
                    "life": rng.uniform(2.4, 3.2)})
        self.shells = [s for s in self.shells if now - s["t0"] < s["rise"] + s["life"]]

    def draw(self, view, now):
        add = pygame.BLEND_RGB_ADD
        ix, iy = self.saver.ix, self.saver.iy
        for sh in self.shells:
            sh = dict(sh, x=sh["x"] - ix, y0=sh["y0"] - iy, y1=sh["y1"] - iy)
            a = now - sh["t0"]
            if a < sh["rise"]:                                  # the rising shell
                f = a / sh["rise"]
                y = sh["y0"] + (sh["y1"] - sh["y0"]) * (1 - (1 - f) ** 2)
                view.fill((200, 170, 120), (int(sh["x"]), int(y), 1, 2), special_flags=add)
                view.fill((90, 70, 50), (int(sh["x"]), int(y) + 2, 1, 3), special_flags=add)
                continue
            b = a - sh["rise"]
            k = max(0.0, 1 - b / sh["life"]) ** 0.6           # stays bright, fades at the end
            if b < 0.15:                                        # flash
                r = int(4 + b * 60)
                view.fill((110, 100, 80), (int(sh["x"]) - r // 2, int(sh["y1"]) - r // 2, r, r),
                          special_flags=add)
            for i, (vx, vy) in enumerate(sh["parts"]):
                drag = 1 - math.exp(-b * 2.4)                    # sparks slow down, then fall
                px = sh["x"] + vx * drag / 2.4
                py = sh["y1"] + vy * drag / 2.4 + 7 * b * b
                col = sh["col"] if i % 3 else sh["col2"]
                c = tuple(int(v * k) for v in col)
                if k > 0.15 or (i + int(now * 20)) % 3:          # twinkle out
                    sz = 2 if k > 0.45 else 1                      # fresh sparks are fat
                    view.fill(c, (int(px), int(py), sz, sz), special_flags=add)
                    if b < 0.9:                                  # short trail behind each spark
                        for q in (0.025, 0.05):
                            view.fill(tuple(int(v * (0.55 - q * 6)) for v in c),
                                      (int(px - vx * q * (1 - drag)), int(py - vy * q * (1 - drag)), 1, 1),
                                      special_flags=add)


class Visitor:
    """A rare thing in the sky: a hot-air balloon, a blimp, or (at night) a UFO."""

    def __init__(self, saver, rng, kind):
        self.saver, self.rng, self.kind = saver, rng, kind
        vw, vh = saver.vw, saver.vh
        self.done = False
        self.t = 0.0
        self.dir = rng.choice((-1, 1))
        if kind == "balloon":
            self.x = -30 if self.dir > 0 else vw + 30
            self.y = vh * rng.uniform(0.15, 0.55)
            self.speed = rng.uniform(7, 11)
            cols = ((220, 60, 50), (240, 200, 60), (60, 120, 200), (70, 170, 110), (240, 130, 40),
                    (150, 80, 180), (240, 240, 236))
            self.c1, self.c2 = rng.sample(cols, 2)
        elif kind == "blimp":
            self.x = -50 if self.dir > 0 else vw + 50
            self.y = vh * rng.uniform(0.12, 0.45)
            self.speed = rng.uniform(11, 15)
        else:   # ufo: swoop in, hover with a beam, zip away
            self.state = "in"
            self.sx = rng.choice((-30, vw + 30))
            self.sy = vh * rng.uniform(0.05, 0.3)
            self.tx = vw * rng.uniform(0.3, 0.7)
            self.ty = vh * rng.uniform(0.25, 0.45)
            self.x, self.y = self.sx, self.sy
            self.hover = rng.uniform(7, 11)

    def update(self, dt):
        self.t += dt
        vw, vh = self.saver.vw, self.saver.vh
        if self.kind in ("balloon", "blimp"):
            self.x += self.dir * self.speed * dt
            if self.kind == "balloon":
                self.y -= 0.6 * dt                      # slowly gaining height
            if self.x < -80 or self.x > vw + 80:
                self.done = True
            return
        if self.state == "in":
            f = min(1.0, self.t / 2.5)
            e = 1 - (1 - f) ** 3
            self.x = self.sx + (self.tx - self.sx) * e
            self.y = self.sy + (self.ty - self.sy) * e
            if f >= 1:
                self.state, self.t = "hover", 0.0
        elif self.state == "hover":
            self.x = self.tx + math.sin(self.t * 0.9) * 3
            self.y = self.ty + math.sin(self.t * 1.7) * 1.5
            if self.t > self.hover:
                self.state, self.t = "out", 0.0
                self.ox, self.oy = self.x, self.y
                a = self.rng.uniform(-2.6, -0.5)        # off and up, fast
                self.vx, self.vy = math.cos(a) * 700, math.sin(a) * 700
        else:
            self.x = self.ox + self.vx * self.t * self.t * 1.5
            self.y = self.oy + self.vy * self.t * self.t * 1.5
            if not (-60 < self.x < vw + 60 and -60 < self.y < vh + 60):
                self.done = True

    SIZE, AT = (104, 120), (52, 40)      # the picture, and where in it the thing itself is

    def draw(self, screen, scale, now, tint, night, clouds):
        """Straight onto the screen: it crosses the screen, not the map, so on the
        map's pixel grid it would be tugged back and forth as the map scrolls.
        clouds: (sprite, x, y) in view pixels, to pass in front of it."""
        pic = pygame.Surface(self.SIZE, pygame.SRCALPHA)
        self.paint(pic, now, tint, night)
        left, top = self.x - self.AT[0], self.y - self.AT[1]
        if self.kind == "balloon":
            top += math.sin(now * 0.8) * 1.5
        here = pygame.Rect((int(left), int(top)), self.SIZE)
        over = [c for c in clouds if here.colliderect(c[0].get_rect(topleft=(int(c[1]), int(c[2]))))]
        if over:
            shape = pygame.surfarray.array_alpha(pic)
            for spr, cx, cy in over:
                pic.blit(spr, (int(cx - left), int(cy - top)))
            alpha = pygame.surfarray.pixels_alpha(pic)
            alpha[:] = shape
            del alpha
        screen.blit(pygame.transform.scale(pic, (self.SIZE[0] * scale, self.SIZE[1] * scale)),
                    (math.floor(left * scale), math.floor(top * scale)))

    def paint(self, view, now, tint, night):
        x, y = self.AT
        T = lambda c: tinted(c, tint)
        if self.kind == "balloon":
            pygame.draw.ellipse(view, T(self.c1), (x - 10, y - 27, 20, 24))
            pygame.draw.ellipse(view, T(self.c2), (x - 4, y - 27, 8, 24))
            pygame.draw.polygon(view, T(self.c1), [(x - 9, y - 9), (x + 9, y - 9), (x + 3, y), (x - 3, y)])
            pygame.draw.polygon(view, T(self.c2), [(x - 3, y - 9), (x + 3, y - 9), (x + 1, y), (x - 1, y)])
            pygame.draw.arc(view, T(shade(self.c1, 0.7)), (x - 10, y - 27, 20, 24), -0.9, 0.6, 1)
            for dx in (-3, 3):
                pygame.draw.line(view, T((90, 70, 50)), (x + dx, y), (x + dx // 2, y + 4))
            view.fill(T((130, 90, 50)), (x - 3, y + 4, 6, 4))
            view.fill(T((100, 68, 40)), (x - 3, y + 7, 6, 1))
            if (now * 0.7) % 4 < 0.5:                   # burner
                view.fill((255, 170, 60), (x - 1, y + 1, 2, 3))
        elif self.kind == "blimp":
            d = self.dir
            lit = night > 0.3
            # at night it's floodlit from below and its own lights: keep it readable
            tt = tuple(min(255, int(c + (255 - c) * 0.45)) for c in tint) if lit else tint
            body, belly = tinted((196, 198, 204), tt), tinted((150, 152, 160), tt)
            pygame.draw.ellipse(view, belly, (x - 36, y - 8, 72, 21))
            pygame.draw.ellipse(view, body, (x - 36, y - 10, 72, 19))
            pygame.draw.line(view, tinted((232, 234, 238), tt), (x - 22, y - 7), (x + 18, y - 7))
            tail = x - d * 30
            for dy in (-11, 8):
                pygame.draw.polygon(view, tinted((170, 60, 50), tt),
                                    [(tail + d * 4, y), (tail - d * 10, y + dy), (tail - d * 5, y)])
            pygame.draw.polygon(view, tinted((150, 50, 42), tt), [(tail + d * 4, y), (tail - d * 9, y + 1), (tail - d * 4, y - 2)])
            view.fill(tinted((110, 110, 118), tt), (x - 7, y + 9, 14, 4))                 # gondola
            if lit:
                for k in range(5):
                    view.fill((255, 236, 170), (x - 5 + k * 3, y + 10, 1, 1))
            if int(now * 1.2) % 2 == 0:
                view.fill((255, 60, 60), (tail - d * 8, y - 1, 2, 2))
            if lit and int(now * 1.2 + 0.5) % 2 == 0:
                view.fill((255, 255, 230), (x + d * 35, y, 2, 1))
        else:
            if self.state == "hover":                   # tractor beam
                k = min(1.0, self.t / 1.0) * min(1.0, (self.hover - self.t) / 0.8)
                beam = pygame.Surface((40, 70), pygame.SRCALPHA)
                pygame.draw.polygon(beam, (170, 255, 190, int(70 * max(0, k))),
                                    [(16, 0), (24, 0), (36, 69), (4, 69)])
                view.blit(beam, (x - 20, y + 3))
            pygame.draw.ellipse(view, T((120, 124, 132)), (x - 10, y - 2, 20, 6))
            pygame.draw.ellipse(view, T((160, 164, 172)), (x - 10, y - 3, 20, 5))
            pygame.draw.ellipse(view, (150, 230, 220) if night > 0.3 else T((150, 210, 220)), (x - 4, y - 6, 8, 5))
            for i in range(5):
                a = now * 4 + i * 2 * math.pi / 5
                lx, ly = x + math.cos(a) * 8, y + math.sin(a) * 1.5
                if math.sin(a) > -0.3:
                    c = ((255, 80, 80), (255, 230, 80), (80, 255, 120), (80, 180, 255), (255, 120, 255))[i]
                    view.fill(c, (int(lx), int(ly), 1, 1))


SEASON_LIGHT = {   # (daylight multiply, haze added) per season
    "winter": ((226, 232, 248), (16, 17, 22)),
    "snow": ((226, 232, 248), (16, 17, 22)),
    "autumn": ((255, 238, 214), (8, 5, 0)),
    "spring": ((246, 255, 242), (5, 7, 4)),
    "summer": ((255, 253, 246), (0, 0, 0)),
}

_STEAM = None


def steam_sprites():
    """puff[radius 1..5][alpha level 0..5] soft white circles."""
    global _STEAM
    if _STEAM is None:
        _STEAM = {}
        for r in range(1, 6):
            _STEAM[r] = []
            for a in range(6):
                surf = pygame.Surface((2 * r + 1, 2 * r + 1), pygame.SRCALPHA)
                pygame.draw.circle(surf, (246, 248, 252, 70 + a * 30), (r, r), r)
                if r >= 2:   # brighter core
                    pygame.draw.circle(surf, (255, 255, 255, min(255, 90 + a * 32)), (r - 1, r - 1), r // 2)
                _STEAM[r].append(surf)
    return _STEAM


def left_hand_traffic(lat, lon):
    boxes = [(-8.7, 49.8, 1.8, 60.9),      # UK & Ireland
             (128.0, 30.0, 146.0, 46.0),   # Japan
             (113.8, 22.1, 114.5, 22.6),   # Hong Kong
             (112.0, -44.0, 154.0, -10.0), # Australia
             (166.0, -47.5, 179.0, -34.0), # New Zealand
             (68.0, 6.0, 89.0, 35.0)]      # India
    return any(a <= lon <= c and b <= lat <= d for a, b, c, d in boxes)


def bend(p, q, o, r, u):
    """Point and heading on the rounded corner p -> q -> o (q the corner, r how far
    either side it starts), u from 0 (r before q) to 1 (r after)."""
    lp, lo = math.dist(p, q) or 1e-6, math.dist(q, o) or 1e-6
    a = (q[0] + (p[0] - q[0]) / lp * r, q[1] + (p[1] - q[1]) / lp * r)
    c = (q[0] + (o[0] - q[0]) / lo * r, q[1] + (o[1] - q[1]) / lo * r)
    v = 1 - u
    x = v * v * a[0] + 2 * v * u * q[0] + u * u * c[0]
    y = v * v * a[1] + 2 * v * u * q[1] + u * u * c[1]
    tx = 2 * v * (q[0] - a[0]) + 2 * u * (c[0] - q[0])
    ty = 2 * v * (q[1] - a[1]) + 2 * u * (c[1] - q[1])
    tl = math.hypot(tx, ty) or 1e-6
    return x, y, tx / tl, ty / tl


class GraphMover:
    """Follows the real street (or rail) network: node -> node along OSM lines."""

    def __init__(self, city, graph, rng, speed, lane):
        self.city = city
        self.nodes, self.adj = graph
        self.rng = rng
        self.speed = speed
        self.side = -1 if city.left_hand else 1
        self.lane = lane * self.side
        self.v = speed          # speed right now: less when held up behind another
        self.li = 0             # which lane, counted from the curb
        self.stuck = self.ghost = 0.0
        self.lc_wait = 0.0      # no new lane change until this runs out
        starts = [i for i, a in enumerate(self.adj) if a]
        self.a = rng.choice(starts)
        self.b = rng.choice(self.adj[self.a])
        self.t = rng.random() * self.seg_len()
        self.g = self.nodes[self.a]
        self.net_kind = "road" if graph is city.road_graph else "rail"
        self.portals = city.portal_nodes.get(self.net_kind, [])
        self.portal_set = set(self.portals)

    _seg = None
    near = True         # within or close to the view (set while drawing)

    def seg_len(self):
        if self._seg != (self.a, self.b):
            (ax, ay), (bx, by) = self.nodes[self.a], self.nodes[self.b]
            self._seg, self._len = (self.a, self.b), math.hypot(bx - ax, by - ay) or 1e-6
        return self._len

    def rough_pos(self):
        """Screen position give or take a few pixels: cheap, to rule out far-away cars."""
        (ax, ay), (bx, by) = self.nodes[self.a], self.nodes[self.b]
        f = self.t / self.seg_len()
        return self.city.proj(ax + (bx - ax) * f, ay + (by - ay) * f)

    def choose(self, cur, prev):
        opts = self.adj[cur]
        if self.net_kind == "road":
            ban = self.city.no_entry
            opts = [o for o in opts if (cur, o) not in ban]
            if not opts or opts == [prev] and (prev, cur) in ban:
                return None             # the end of a one-way street: off the map, in again elsewhere
        fwd = [o for o in opts if o != prev] or opts
        if len(fwd) > 1 and self.net_kind == "road":
            # straight on is likeliest, and busy roads draw more cars than quiet ones
            # (which also keeps the traffic spread the way place_cars put it)
            (px, py), (cx, cy) = self.nodes[prev], self.nodes[cur]
            hx, hy = cx - px, cy - py
            # the turn just taken, if it was close behind: a second sharp turn the same
            # way straight after makes a U-turn through the junction (on a divided road)
            last = 0
            if self._from and self._from[1] == prev and math.hypot(hx, hy) < 1.5:
                qx, qy = self.nodes[self._from[0]]
                ix, iy = px - qx, py - qy
                cr = (ix * hy - iy * hx) / ((math.hypot(ix, iy) * math.hypot(hx, hy)) or 1)
                last = 1 if cr > 0.75 else -1 if cr < -0.75 else 0
            w = []
            for o in fwd:
                ox, oy = self.nodes[o][0] - cx, self.nodes[o][1] - cy
                n = (math.hypot(hx, hy) * math.hypot(ox, oy)) or 1
                ahead = (hx * ox + hy * oy) / n
                f = 3 if ahead > 0.7 else 1 if ahead > -0.7 else 0.01
                cr = (hx * oy - hy * ox) / n
                if last and cr * last > 0.75:
                    f *= 0.02
                w.append(self.city.traffic.get((cur, o), 0.01) * f)
            return self.rng.choices(fwd, w)[0]
        if len(fwd) > 1 and self.rng.random() < 0.7:
            (px, py), (cx, cy) = self.nodes[prev], self.nodes[cur]
            hx, hy = cx - px, cy - py

            def turn(o):
                ox, oy = self.nodes[o][0] - cx, self.nodes[o][1] - cy
                return -(hx * ox + hy * oy) / ((math.hypot(hx, hy) * math.hypot(ox, oy)) or 1)
            return min(fwd, key=turn)
        return self.rng.choice(fwd)

    _ab, _c, _from = None, None, None
    CORNER = 0.32        # how far before and after a bend the turn starts (tiles)

    def ahead(self):
        """The node after b: chosen in advance, so the turn there can start early."""
        if self._ab != (self.a, self.b):
            self._ab = (self.a, self.b)
            tunnel = self.b in self.portal_set and len(self.portals) > 1
            self._c = None if tunnel else self.choose(self.b, self.a)
        return self._c

    def lane_target(self):
        """Offset of our lane on this piece of road (cars only)."""
        offs = self.city.edge_lanes.get((self.a, self.b))
        if not offs:
            return self.lane
        return offs[min(self.li, len(offs) - 1)] * self.side

    def lane_on(self, edge):
        """The lane of that street nearest where we are now (as we turn into it)."""
        offs = self.city.edge_lanes.get(edge)
        if not offs or len(offs) == 1:
            return 0
        return min(range(len(offs)), key=lambda j: abs(offs[j] * self.side - self.lane))

    def lanes_here(self):
        return len(self.city.edge_lanes.get((self.a, self.b), (0,)))

    def update(self, dt):
        road = self.net_kind == "road"
        edge = (self.a, self.b)
        self.t += dt * (self.v if road else self.speed)
        L = self.seg_len()
        while self.t >= L:
            self.t -= L
            if self.b in self.portal_set and len(self.portals) > 1:
                # into the tunnel... and out of another one
                q = self.city.portal_exit.get((self.net_kind, self.b))
                if q is None:
                    q = self.rng.choice([o for o in self.portals if o != self.b])
                if self.net_kind == "road" and (q, self.adj[q][0]) in self.city.no_entry:
                    # that mouth only leads in: out of the nearest one that leads out
                    ban, nq = self.city.no_entry, self.nodes[q]
                    outs = [o for o in self.portals if o != self.b and (o, self.adj[o][0]) not in ban]
                    if not outs:
                        self.reenter()
                        L = self.seg_len()
                        continue
                    q = min(outs, key=lambda o: math.dist(self.nodes[o], nq))
                self.a, self.b = q, self.adj[q][0]
                self._from = None
                self.t = 0
                self.near = True        # (out of another tunnel mouth: maybe in view)
                if self.net_kind == "road":
                    self.li = min(self.li, self.lanes_here() - 1)
                    self.lane = self.lane_target()
                self.through_tunnel()
            else:
                nxt = self.ahead()
                if nxt is None:
                    self.reenter()
                    L = self.seg_len()
                    continue
                self._from = (self.a, self.b)          # (where we came from, the bend)
                self.a, self.b = self.b, nxt
            L = self.seg_len()
        if road:
            if (self.a, self.b) != edge:
                # into another street: the lane nearest where we already are, so a car
                # carries on in line instead of cutting across to some other lane
                self.li = self.lane_on((self.a, self.b))
            if self.lc_wait > 0:
                self.lc_wait -= dt
            # ease across into the lane, at a pace tied to how fast we're going (a slow
            # car edges over, it doesn't slide sideways): a lane change takes a few car
            # lengths, settling in after a turn is quicker
            tgt = self.lane_target()
            step = (0.3 if self.t > 0.6 else 0.9) * dt * max(self.v, 0.15)
            self.lane += max(-step, min(step, tgt - self.lane))

    def reenter(self):
        """Gone off the map at the end of a one-way street: drive in again at another edge."""
        ins = self.city.entries
        if ins:
            self.a = self.rng.choice(ins)
            self.b = self.adj[self.a][0]
        else:                           # (no way in at the edges: anywhere, the right way round)
            ban = self.city.no_entry
            while True:
                a = self.rng.randrange(len(self.adj))
                ok = [o for o in self.adj[a] if (a, o) not in ban]
                if ok:
                    self.a, self.b = a, self.rng.choice(ok)
                    break
        self.t, self._from, self._ab = 0, None, None
        self.near = True                # (somewhere new: looked at again on the next check)
        if self.net_kind == "road":     # (in its lane from the start, not sliding over)
            offs = self.city.edge_lanes.get((self.a, self.b))
            self.li = self.rng.randrange(len(offs)) if offs else 0
            self.lane = self.lane_target()

    def rounded(self, L):
        """Where we are, with bends taken as curves: (gx, gy, dx, dy) on the center line."""
        (ax, ay), (bx, by) = self.nodes[self.a], self.nodes[self.b]
        f = min(1.0, self.t / L)
        dx, dy = (bx - ax) / L, (by - ay) / L
        gx, gy = ax + (bx - ax) * f, ay + (by - ay) * f
        nodes = self.nodes
        if L - self.t < self.CORNER:                       # coming up to a bend at b
            c = self.ahead()
            if c is not None and c != self.a:
                lc = math.dist(nodes[self.b], nodes[c])
                r = min(self.CORNER, L / 2, lc / 2)
                ex, ey = (nodes[c][0] - bx) / (lc or 1e-6), (nodes[c][1] - by) / (lc or 1e-6)
                if L - self.t < r and dx * ex + dy * ey > -0.95:
                    u = 0.5 - (L - self.t) / (2 * r)
                    return bend(nodes[self.a], nodes[self.b], nodes[c], r, u) + (self.keep(r, dx * ex + dy * ey, u),)
        elif self.t < self.CORNER and self._from and self._from[1] == self.a and \
                self._from[0] != self.b:                   # just round a bend at a
            pv = nodes[self._from[0]]
            lp = math.dist(pv, nodes[self.a])
            r = min(self.CORNER, L / 2, lp / 2)
            ex, ey = (ax - pv[0]) / (lp or 1e-6), (ay - pv[1]) / (lp or 1e-6)
            if self.t < r and dx * ex + dy * ey > -0.95:
                u = 0.5 + self.t / (2 * r)
                return bend(pv, nodes[self.a], nodes[self.b], r, u) + (self.keep(r, dx * ex + dy * ey, u),)
        return gx, gy, dx, dy, 1.0

    def keep(self, r, cos_turn, u):
        """Share of the lane offset to keep on a bend: on one tighter than the offset
        the inside lane would loop back on itself, so close in towards the middle."""
        if not self.lane:
            return 1.0
        h = math.sqrt(max(0.0, (1 - cos_turn) / 2))            # sin of half the turn
        if h < 1e-3:
            return 1.0
        radius = r * (1 - h * h) / h                           # at the middle of the bend
        k = min(1.0, 0.8 * radius / abs(self.lane))
        return 1 - (1 - k) * math.sin(math.pi * u)

    def turn_round(self, L):
        """At a dead end: a little half circle into the other lane, not a flip on the
        spot.  (gx, gy, dx, dy) with the lane already in, or None."""
        lane = self.lane
        if not lane:
            return None
        w = min(math.pi * abs(lane) / 2, L / 2)
        nodes = self.nodes
        if L - self.t < w and self.ahead() == self.a:            # coming up to the end
            q, d = nodes[self.b], ((nodes[self.b][0] - nodes[self.a][0]) / L, (nodes[self.b][1] - nodes[self.a][1]) / L)
            phi = math.pi / 2 * (1 - (L - self.t) / w)
        elif self.t < w and self._from and self._from == (self.b, self.a):      # just turned
            q, d = nodes[self.a], ((nodes[self.a][0] - nodes[self.b][0]) / L, (nodes[self.a][1] - nodes[self.b][1]) / L)
            phi = math.pi / 2 * (1 + self.t / w)
        else:
            return None
        n = (-d[1] * lane, d[0] * lane)                          # to our side of the road
        ex, ey = q[0] - d[0] * w, q[1] - d[1] * w
        a = abs(lane)
        x = ex + n[0] * math.cos(phi) + d[0] * a * math.sin(phi)
        y = ey + n[1] * math.cos(phi) + d[1] * a * math.sin(phi)
        hx = -n[0] * math.sin(phi) + d[0] * a * math.cos(phi)
        hy = -n[1] * math.sin(phi) + d[1] * a * math.cos(phi)
        hl = math.hypot(hx, hy) or 1e-6
        return x, y, hx / hl, hy / hl

    def through_tunnel(self):
        pass

    def pos(self, lane=None):
        (ax, ay), (bx, by) = self.nodes[self.a], self.nodes[self.b]
        L = self.seg_len()
        f = min(1.0, self.t / L)
        lane = self.lane if lane is None else lane
        tr = self.turn_round(L) if lane == self.lane else None
        if tr:
            gx, gy, dx, dy = tr
        else:
            gx, gy, dx, dy, k = self.rounded(L)
            gx, gy = gx - dy * lane * k, gy + dx * lane * k
        self.g = (gx, gy)
        z = 0          # (decks over water are at street level; overpasses add height below)
        # near a tunnel mouth: into the shade of the cutting, then gone before the
        # mouth itself (measured along the way, round a bend too).  Only for those that
        # really go in or come out, not others turning off just before it
        d, ramp = 9.0, self.RAMP
        if self.portal_set:
            ways, k, a, b, nodes = self.city.way_to, self.net_kind, self.a, self.b, self.nodes
            found = []
            if (k, a, b) in ways:                               # on the way in
                rest, m = ways[(k, a, b)]
                found.append((L - self.t + rest, m))
            elif L - self.t < ramp:
                c = self.ahead()
                if (k, b, c) in ways:
                    rest, m = ways[(k, b, c)]
                    found.append((L - self.t + math.dist(nodes[b], nodes[c]) + rest, m))
            if (k, b, a) in ways:                               # on the way out
                rest, m = ways[(k, b, a)]
                found.append((self.t + rest, m))
            elif self._from and self._from[1] == a and (k, a, self._from[0]) in ways:
                rest, m = ways[(k, a, self._from[0])]
                found.append((self.t + math.dist(nodes[a], nodes[self._from[0]]) + rest, m))
            for far, m in found:
                if far < d:
                    d, ramp = far, self.city.cutting.get((k, m), self.RAMP)
        self.shade = 0.0 if d >= ramp else ((ramp - d) / ramp) ** 1.3 * 0.9
        over = self.city.over
        up = over.z((ax, ay), (bx, by), f, self.net_kind == "rail")
        self.up = up
        z += up
        self.hidden = d < self.HIDE * ramp or (self.city.under_cover(gx, gy) if self.net_kind == "rail" else self.city.under_building(gx, gy)) or \
            over.hides(gx, gy, up) or (self.net_kind == "rail" and over.under_flat(gx, gy, (ax, ay), (bx, by)))
        return self.city.proj(gx, gy, z), (dx, dy)

    hidden = False
    up = 0.0         # height of the deck we're on, if raised
    shade = 0.0      # how far into a tunnel cutting's shadow
    RAMP = 1.3       # length of the darkened ramp at each mouth (tiles)
    HIDE = 0.46      # gone this far short of the mouth, as a share of the ramp

    def depth_limit(self):
        x, y = int(self.g[0]), int(self.g[1])
        # on a bridge or raised road the parapet of the next stretch stands just in
        # front: a car would blink out behind each piece of it, so let it show over that
        raised = self.up > 0 or self.city.bridge(int(self.g[0]), int(self.g[1]))
        return x + y + (3 if raised and self.city.open_in_front(x, y) else 1)


GAP = 0.34        # tiles between cars in a queue, front to front
GAP_MIN = 0.18    # closer than this and the one behind drops back


def L_left(car):
    return car.seg_len() - car.t


def keep_distance(cars, dt):
    """Cars in sight slow down behind slower ones in the same lane, or pull out
    into a free lane beside, instead of driving through them."""
    lanes_of = None
    queues = {}
    near = []
    for car in cars:
        if not isinstance(car, GraphMover) or car.net_kind != "road":
            continue
        if not car.near:
            car.v = car.speed
            continue
        if lanes_of is None:
            lanes_of = car.city.edge_lanes
        n = len(lanes_of.get((car.a, car.b), (0,)))
        car._q = (car.a, car.b, min(car.li, n - 1))
        queues.setdefault(car._q, []).append(car)
        near.append(car)
    for q in queues.values():
        q.sort(key=lambda c: c.t)
    for car in near:
        a, b, li = car._q
        q = queues[car._q]
        i = q.index(car)
        lead, gap = None, None
        if i + 1 < len(q):
            lead = q[i + 1]
            gap = lead.t - car.t
        else:
            L = car.seg_len()
            if L - car.t < GAP + 1.0:
                c = car.ahead()
                if c is not None and c != a:
                    q2 = queues.get((b, c, car.lane_on((b, c))))
                    if q2:
                        lead, gap = q2[0], L - car.t + q2[0].t
        want = car.speed
        if gap is not None and gap < GAP + (car.speed - lead.v) / 2.5:
            # held up: a free lane beside, if there is one
            n = len(lanes_of.get((a, b), (0,)))
            if n > 1 and lead.v < car.speed * 0.85 and car.lc_wait <= 0 and car.v > 0.2 and \
                    L_left(car) > 0.8 and abs(car.lane - car.lane_target()) < 0.02:
                for side in (li + 1, li - 1):
                    if 0 <= side < n and not any(abs(o.t - car.t) < GAP * 1.6
                                                 for o in queues.get((a, b, side), ())):
                        car.li = side
                        car.lc_wait = 4.0       # (and then stay put: no weaving back)
                        queues.setdefault((a, b, side), []).append(car)
                        break
            if car.li == li:
                want = max(0.0, min(car.speed, lead.v + 2.5 * (gap - GAP)))
                if gap < GAP_MIN:
                    want = min(want, lead.v * 0.5)
        # (a jam that goes round in a ring would never clear: after a long wait,
        # drive on regardless for a moment)
        if car.ghost > 0:
            car.ghost -= dt
            want = car.speed
        elif want < 0.05:
            car.stuck += dt
            if car.stuck > 8:
                car.stuck, car.ghost = 0.0, 2.0
        else:
            car.stuck = 0.0
        if want < car.v:
            car.v = max(want, car.v - 5.0 * dt)
        else:
            car.v = min(want, car.v + 1.0 * dt)


class GraphTrain(GraphMover):
    CORNER = 0.5

    def __init__(self, city, rng):
        super().__init__(city, city.rail_graph, rng, 1.6, 0)
        self.trail = []
        self.cars = rng.randint(3, 6)
        self.color = rng.choice(((200, 200, 205), (210, 60, 50), (60, 110, 180), (230, 190, 60)))
        self.tram = (self.a, self.b) in city.tram_edges
        if self.tram:                    # short, slower, one color for the whole city
            self.cars, self.speed = 2, 1.1
            self.color = ((196, 52, 46), (52, 104, 176), (226, 178, 52), (56, 132, 92))[
                int(abs(city.data["lat"] * 7 + city.data["lon"] * 3)) % 4]

    def choose(self, cur, prev):
        nxt = super().choose(cur, prev)
        if ((cur, nxt) in self.city.tram_edges) != self.tram:      # keep to our own tracks
            own = [o for o in self.adj[cur] if ((cur, o) in self.city.tram_edges) == self.tram]
            nxt = next((o for o in own if o != prev), prev)
        return nxt

    def through_tunnel(self):
        # carriages still outside follow the old track into the mouth; the break
        # stops one being drawn stretched from one portal to the other
        self.trail.append(None)

    def update(self, dt):
        super().update(dt)
        (sx, sy), _ = self.pos(0)
        last = self.trail[-1] if self.trail else None
        if last is None or math.hypot(sx - last[0], sy - last[1]) >= 1:
            self.trail.append((sx, sy, self.hidden, self.depth_limit()))
            self.trail = self.trail[-(self.cars * 8 + 2):]


class Mover:
    """Something that follows a 4-connected tile network (cars, trains)."""

    def __init__(self, city, net, rng, speed):
        self.city = city
        self.net = net
        self.rng = rng
        self.cur = rng.choice(list(net))
        self.prev = self.cur
        self.nxt = self.pick()
        self.t = rng.random()
        self.speed = speed

    def pick(self):
        x, y = self.cur
        opts = [(x + dx, y + dy) for dx, dy in DIRS if (x + dx, y + dy) in self.net]
        fwd = [o for o in opts if o != self.prev]
        if fwd:
            dx, dy = self.cur[0] - self.prev[0], self.cur[1] - self.prev[1]
            straight = (x + dx, y + dy)
            if straight in fwd and self.rng.random() < 0.75:
                return straight
            return self.rng.choice(fwd)
        return opts[0] if opts else self.cur

    def update(self, dt):
        self.t += dt * self.speed
        while self.t >= 1:
            self.t -= 1
            self.prev, self.cur = self.cur, self.nxt
            self.nxt = self.pick()

    def pos(self, lane=0.18):
        (ax, ay), (bx, by) = self.cur, self.nxt
        gx = ax + (bx - ax) * self.t + 0.5
        gy = ay + (by - ay) * self.t + 0.5
        dx, dy = bx - ax, by - ay
        gx += -dy * lane
        gy += dx * lane
        z = BRIDGE_Z if (self.city.bridge(*self.cur) and self.city.bridge(*self.nxt)) else 0
        return self.city.proj(gx, gy, z), (dx, dy)

    def depth_limit(self):
        return max(self.cur[0] + self.cur[1], self.nxt[0] + self.nxt[1]) + 1


class Train(Mover):
    def __init__(self, city, rng):
        super().__init__(city, city.rails, rng, 1.4)
        self.trail = []
        self.cars = rng.randint(3, 6)
        self.color = rng.choice(((200, 200, 205), (210, 60, 50), (60, 110, 180), (230, 190, 60)))

    def through_tunnel(self):
        self.trail.append(None)

    def update(self, dt):
        super().update(dt)
        (sx, sy), _ = self.pos(0)
        last = self.trail[-1] if self.trail else None
        if last is None or math.hypot(sx - last[0], sy - last[1]) >= 1:
            self.trail.append((sx, sy, False, self.depth_limit()))
            self.trail = self.trail[-(self.cars * 8 + 2):]


# length, beam (tiles; 1 tile = 20 m), hull height px, hull color, deck color
BOAT_SHAPE = {
    "ferry": (2.2, 0.5, 4, (40, 70, 140), (226, 228, 230)),
    "yacht": (1.1, 0.3, 3, (236, 236, 236), (190, 160, 120)),
    "speed": (0.45, 0.16, 2, (236, 236, 236), (210, 60, 50)),
    "tug": (0.8, 0.3, 3, (30, 30, 34), (190, 40, 36)),
    "barge": (3.6, 0.6, 3, (60, 52, 50), (90, 80, 76)),
    "sail": (0.55, 0.18, 2, (236, 236, 236), (180, 150, 110)),
    "gondola": (0.55, 0.08, 1, (24, 24, 28), (60, 40, 40)),
    "tour": (1.0, 0.2, 2, (40, 60, 90), (90, 100, 110)),
}
# lit windows at night: (tiles along the hull, px up)
BOAT_LIGHTS = {"ferry": [(u / 10, 5) for u in range(-7, 7, 2)] + [(-0.2, 9), (0.1, 9)],
               "yacht": ((-0.3, 4), (-0.15, 4), (0.0, 4)), "tug": ((0.0, 5), (0.15, 5)),
               "barge": ((-1.5, 8), (-1.6, 8), (1.7, 3)), "tour": ((-0.35, 3), (-0.15, 3), (0.05, 3), (0.25, 3))}
BOAT_SPEED = {"sail": 0.25, "speed": 0.9, "yacht": 0.4, "barge": 0.18, "tug": 0.35}


BOAT_FACINGS = 16


@functools.lru_cache(maxsize=None)
def boat_sprite(kind, seed, facing, moving):
    """One boat seen from one of 16 directions, drawn from a little 3-D model the first
    time it is needed.  The middle of the hull is at (width / 2, width / 2 + 20)."""
    L, B, hull_h, hull_c, deck_c = BOAT_SHAPE[kind]
    a = facing * 2 * math.pi / BOAT_FACINGS
    ux, uy = math.cos(a), math.sin(a)
    vx, vy = -uy, ux
    size = int(L * 40) + 40
    at = Proj(1)
    zx, zy = at(0, 0, 0)

    def p(gx, gy, z):
        sx, sy = at(gx, gy, z)
        return sx - zx, sy - zy

    tmp = pygame.Surface((size, size + 20), pygame.SRCALPHA)

    def P(u, v, z):
        sx, sy = p(ux * u + vx * v, uy * u + vy * v, z)
        return (sx + size // 2, sy + size // 2 + 20)

    def outline(l, bm, z, bow=0.35):
        return [P(l / 2, 0, z), P(l / 2 - bow * bm * 2, bm / 2, z), P(-l / 2, bm / 2, z),
                P(-l / 2, -bm / 2, z), P(l / 2 - bow * bm * 2, -bm / 2, z)]

    foam = (150, 184, 226, 255)
    if moving:            # wake: two diverging lines from the stern
        for sgn in (-1, 1):
            pygame.draw.line(tmp, foam, P(-L / 2, sgn * B / 2, 0), P(-L / 2 - L * 0.9, sgn * B * 1.6, 0))
        pygame.draw.line(tmp, foam, P(-L / 2, 0, 0), P(-L / 2 - L * 0.5, 0, 0))
    pygame.draw.polygon(tmp, hull_c + (255,), outline(L, B, 0))
    pygame.draw.polygon(tmp, deck_c + (255,), outline(L, B, hull_h))

    def cabin(u0, u1, bm, z0, h, side, top):
        pts0 = [P(u1, bm / 2, z0), P(u0, bm / 2, z0), P(u0, -bm / 2, z0), P(u1, -bm / 2, z0)]
        pts1 = [P(u1, bm / 2, z0 + h), P(u0, bm / 2, z0 + h), P(u0, -bm / 2, z0 + h), P(u1, -bm / 2, z0 + h)]
        for i in range(4):
            pygame.draw.polygon(tmp, side + (255,), [pts0[i], pts0[(i + 1) % 4], pts1[(i + 1) % 4], pts1[i]])
        pygame.draw.polygon(tmp, top + (255,), pts1)

    if kind == "ferry":
        cabin(-L * 0.35, L * 0.3, B * 0.8, hull_h, 3, (210, 214, 220), (236, 238, 240))
        cabin(-L * 0.15, L * 0.15, B * 0.6, hull_h + 3, 2, (60, 80, 120), (220, 224, 230))
    elif kind == "yacht":
        cabin(-L * 0.3, L * 0.15, B * 0.7, hull_h, 2, (60, 70, 90), (246, 246, 246))
        cabin(-L * 0.2, L * 0.02, B * 0.5, hull_h + 2, 2, (60, 70, 90), (246, 246, 246))
    elif kind == "speed":
        cabin(-L * 0.05, L * 0.1, B * 0.8, hull_h, 1, (50, 70, 100), (120, 160, 200))
    elif kind == "tug":
        cabin(-L * 0.1, L * 0.2, B * 0.6, hull_h, 3, (236, 236, 236), (200, 50, 46))
        top = P(-L * 0.2, 0, hull_h + 5)
        pygame.draw.line(tmp, (30, 30, 34, 255), P(-L * 0.2, 0, hull_h), top, 2)
    elif kind == "barge":
        cols = ((200, 60, 50), (40, 110, 170), (230, 170, 40), (60, 140, 80), (150, 150, 156))
        n = 5
        for i in range(n):
            u0 = -L * 0.3 + i * L * 0.7 / n
            c = cols[(i * 3 + seed) % len(cols)]
            cabin(u0, u0 + L * 0.7 / n * 0.9, B * 0.8, hull_h, 3, shade(c, 0.8), c)
        cabin(-L * 0.48, -L * 0.36, B * 0.7, hull_h, 6, (236, 236, 236), (210, 210, 210))
    elif kind == "sail":
        mast = P(L * 0.05, 0, hull_h)
        top = P(L * 0.05, 0, hull_h + 16)
        pygame.draw.line(tmp, (120, 100, 80, 255), mast, top)
        pygame.draw.polygon(tmp, (252, 252, 250, 255), [top, P(-L * 0.4, 0, hull_h + 1), mast])
        pygame.draw.polygon(tmp, (236, 236, 240, 255), [P(L * 0.08, 0, hull_h + 13),
                                                      P(L * 0.45, 0, hull_h + 1), mast])
    elif kind == "gondola":
        pygame.draw.line(tmp, (24, 24, 28, 255), P(L / 2, 0, hull_h), P(L / 2 + 0.03, 0, hull_h + 3))
        g = P(-L * 0.3, 0, hull_h)
        pygame.draw.line(tmp, (240, 240, 240, 255), g, (g[0], g[1] - 3))
        tmp.set_at((int(g[0]), int(g[1] - 4)), (230, 200, 160, 255))
        pygame.draw.line(tmp, (120, 90, 60, 255), (g[0], g[1] - 2), P(-L * 0.5, B, 0))
    elif kind == "tour":
        cabin(-L * 0.4, L * 0.35, B * 0.85, hull_h, 2, (170, 210, 230), (210, 232, 242))
    return tmp


class Facing:
    """A boat's sprite direction: it turns in steps, and only once well past half-way
    to the next one, so a boat steering to and fro doesn't flicker between two."""
    facing = None

    def turn_sprite(self, hx, hy):
        a = math.atan2(hy, hx) * BOAT_FACINGS / (2 * math.pi)
        if self.facing is None or abs((a - self.facing + BOAT_FACINGS / 2) % BOAT_FACINGS - BOAT_FACINGS / 2) > 0.65:
            self.facing = round(a) % BOAT_FACINGS
        a = self.facing * 2 * math.pi / BOAT_FACINGS
        return math.cos(a), math.sin(a)


class Boat(Facing):
    def __init__(self, city, rng, route=None):
        self.city = city
        self.rng = rng
        self.route = route
        if route:
            self.kind = "ferry"
            self.i = 0
            self.t = rng.random()
            self.dirn = 1
            self.speed = 0.6
        else:
            self.kind = rng.choices(list(BOAT_SPEED), weights=(35, 20, 15, 15, 15))[0]
            self.speed = BOAT_SPEED[self.kind] * rng.uniform(0.8, 1.2)
            for _ in range(200):          # find a spot where the whole hull fits
                x, y = rng.choice(city.open_water)
                self.gx, self.gy = x + 0.5, y + 0.5
                self.heading = rng.uniform(0, 2 * math.pi)
                if self.fits(self.gx, self.gy, self.heading):
                    break
            else:
                self.kind = "speed"
        self.others = ()
        self.seed = rng.randrange(97)          # fixed paint/cargo per boat
        self.turn_to, self.wait, self.patience = None, 0.0, 2.0
        if route:
            segs = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(route, route[1:])]
            self.cum = [0.0]
            for L in segs:
                self.cum.append(self.cum[-1] + L)

    def docked(self):
        """A ferry near either end of its route is at the terminal (hidden)."""
        a, b = self.route[self.i], self.route[self.i + 1]
        d = self.cum[self.i] + self.t * math.hypot(b[0] - a[0], b[1] - a[1])
        return min(d, self.cum[-1] - d) < BOAT_SHAPE["ferry"][0] / 2 + 0.4

    def fits(self, gx, gy, heading, margin=0.45):
        """True if the hull (plus a margin) lies entirely over open water."""
        L, B = BOAT_SHAPE[self.kind][:2]
        ux, uy = math.cos(heading), math.sin(heading)
        hl, hb = L / 2 + margin, B / 2 + margin
        n = max(2, int(hl * 4))
        for i in range(-n, n + 1):
            u = hl * i / n
            for v in (-hb, 0, hb):
                if not self.city.is_water(int(gx + ux * u - uy * v), int(gy + uy * u + ux * v)):
                    return False
        return True

    def blocked(self, nx, ny, room=1.0):
        """Another boat is close ahead and we would get closer to it."""
        L = BOAT_SHAPE[self.kind][0]
        for o in self.others:
            if o is self:
                continue
            ox, oy = o.gpos()[:2]
            r = ((L + BOAT_SHAPE[o.kind][0]) * 0.55 + 0.3) * room
            d_new = (nx - ox) ** 2 + (ny - oy) ** 2
            if d_new < r * r and d_new < (self.gx - ox) ** 2 + (self.gy - oy) ** 2:
                return True
        return False

    def update(self, dt):
        if self.route:
            r = self.route
            while True:
                a, b = r[self.i], r[self.i + 1]
                L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1e-6
                self.t += dt * self.speed / L * self.dirn
                dt = 0
                if 0 <= self.t <= 1:
                    break
                if self.t > 1:
                    if self.i + 2 < len(r):
                        self.i += 1
                        self.t -= 1
                    else:
                        self.t, self.dirn = 1, -1
                        break
                else:
                    if self.i > 0:
                        self.i -= 1
                        self.t += 1
                    else:
                        self.t, self.dirn = 0, 1
                        break
        else:
            self.steer(dt)

    def course(self, look):
        """A new heading with open water for a while ahead: the smallest turn that will do."""
        sign = self.rng.choice((-1, 1))
        for d in (0.35, 0.7, 1.05, 1.4, 1.8, 2.2, 2.6, 3.0):
            for sd in (sign, -sign):
                h = self.heading + sd * d * self.rng.uniform(0.9, 1.1)
                if self.fits(self.gx, self.gy, h) and \
                        self.fits(self.gx + math.cos(h) * look, self.gy + math.sin(h) * look, h):
                    return h
        for _ in range(16):                          # boxed in: anything that fits here
            h = self.heading + self.rng.uniform(0.8, 5.5)
            if self.fits(self.gx, self.gy, h):
                return h
        return None

    def steer(self, dt):
        """Free boats: look ahead, turn in good time, and keep way on while turning
        (a turning circle to suit the boat); stop and turn on the spot only when boxed in."""
        L = BOAT_SHAPE[self.kind][0]
        look = L * 0.6 + 0.9
        rate = min(1.0, max(0.25, self.speed / (L * 0.8 + 0.3)))      # rad/s
        if self.turn_to is not None:
            d = (self.turn_to - self.heading + math.pi) % (2 * math.pi) - math.pi
            step = rate * dt
            h = self.turn_to if abs(d) <= step else self.heading + math.copysign(step, d)
            self.stuck = getattr(self, "stuck", 0.0)
            # swing only where the hull stays off the shore (closer to it once it has had to wait)
            if self.fits(self.gx, self.gy, h, margin=0.3 if self.stuck < 0.5 else 0.05):
                self.heading = h
                if h == self.turn_to:
                    self.turn_to, self.stuck = None, 0.0
            else:
                self.stuck += dt
                if self.stuck > 1.5:                 # no room to swing that way: another course
                    self.turn_to, self.stuck = self.course(look), 0.0
            v = self.speed * dt * (0.7 if self.turn_to is not None else 1.0)
            nx, ny = self.gx + math.cos(self.heading) * v, self.gy + math.sin(self.heading) * v
            if self.fits(nx, ny, self.heading) and not self.blocked(nx, ny, 0.85):    # (edging round)
                self.gx, self.gy = nx, ny
            return
        nx = self.gx + math.cos(self.heading) * self.speed * dt
        ny = self.gy + math.sin(self.heading) * self.speed * dt
        ahead_clear = self.fits(nx, ny, self.heading)
        if ahead_clear and not self.blocked(nx, ny):
            self.gx, self.gy = nx, ny
            self.wait = 0
            far = self.fits(self.gx + math.cos(self.heading) * look, self.gy + math.sin(self.heading) * look,
                            self.heading)
            if not far:                               # shore ahead: start the turn now
                self.turn_to = self.course(look)
            elif self.rng.random() < dt * 0.04:       # now and then, a gentle change of course
                h = self.heading + self.rng.choice((-1, 1)) * self.rng.uniform(0.2, 0.6)
                if self.fits(self.gx + math.cos(h) * look * 1.5, self.gy + math.sin(h) * look * 1.5, h):
                    self.turn_to = h
            return
        if ahead_clear:                              # another boat in the way: a moment, then round it
            self.wait += dt
            if self.wait < 0.6:
                return
        self.wait = 0
        self.turn_to = self.course(look)

    def gpos(self):
        if self.route:
            rt, i = self.route, self.i
            a, b = rt[i], rt[i + 1]
            L = math.dist(a, b) or 1e-6
            d = self.t * L
            for k, near, u0 in ((i + 1, L - d, 0), (i, d, 1)):         # a bend at either end?
                if 0 < k < len(rt) - 1:
                    p, q, o = rt[k - 1], rt[k], rt[k + 1]
                    rr = min(0.9, math.dist(p, q) / 2, math.dist(q, o) / 2)
                    if near < rr:
                        x, y, hx, hy = bend(p, q, o, rr, 0.5 - near / (2 * rr) if u0 == 0 else 0.5 + near / (2 * rr))
                        return x, y, hx * self.dirn, hy * self.dirn
            return a[0] + (b[0] - a[0]) * self.t, a[1] + (b[1] - a[1]) * self.t, \
                (b[0] - a[0]) * self.dirn, (b[1] - a[1]) * self.dirn
        return self.gx, self.gy, math.cos(self.heading), math.sin(self.heading)


class CanalBoat(Facing, Mover):
    def __init__(self, city, rng):
        super().__init__(city, city.water_set, rng, rng.uniform(0.25, 0.4))
        self.cur = rng.choice(city.canal_water)
        self.prev = self.cur
        self.nxt = self.pick()
        self.kind = "gondola" if "venice" in city.name.lower() else "tour"
        self.route = None

    def gpos(self):
        """Through the middle of each square, around the bends in a curve (half a
        square behind the square-by-square route)."""
        p, q, o = self.prev, self.cur, self.nxt
        a = ((p[0] + q[0]) / 2 + 0.5, (p[1] + q[1]) / 2 + 0.5)
        c = ((q[0] + o[0]) / 2 + 0.5, (q[1] + o[1]) / 2 + 0.5)
        m = (q[0] + 0.5, q[1] + 0.5)
        u = self.t
        v = 1 - u
        x = v * v * a[0] + 2 * v * u * m[0] + u * u * c[0]
        y = v * v * a[1] + 2 * v * u * m[1] + u * u * c[1]
        dx = 2 * v * (m[0] - a[0]) + 2 * u * (c[0] - m[0])
        dy = 2 * v * (m[1] - a[1]) + 2 * u * (c[1] - m[1])
        if abs(dx) + abs(dy) < 1e-6:                    # turning back at a dead end
            dx, dy = o[0] - q[0], o[1] - q[1]
        side = 0.18
        L = math.hypot(dx, dy) or 1
        return (x - dy / L * side, y + dx / L * side, dx, dy)


def make_cloud(rng):
    """A lumpy pixel-art cumulus (solid, flat underside) plus its ground shadow."""
    w = rng.randint(80, 150)
    h = int(w * 0.5)
    pad = 10
    surf = pygame.Surface((w + 2 * pad, h + 2 * pad), pygame.SRCALPHA)
    base = pad + int(h * 0.85)
    puffs = []
    for i in range(rng.randint(6, 9)):
        cx = pad + w * (0.12 + 0.76 * i / 8) + rng.uniform(-4, 4)
        mid = 1 - abs(cx - pad - w / 2) / (w / 2)       # taller in the middle
        r = w * (0.08 + 0.12 * mid) * rng.uniform(0.85, 1.15)
        puffs.append((cx, base - r * 0.6 - mid * h * 0.25, r))
    body, under, hi = (246, 247, 250, 245), (212, 220, 234, 245), (255, 255, 255, 250)
    for cx, cy, r in puffs:
        pygame.draw.circle(surf, body, (int(cx), int(cy)), int(r))
    # rounded base (an ellipse cut flat at the bottom) instead of a box, so the
    # ends taper into the puffs rather than sticking out as a block
    pygame.draw.ellipse(surf, body, (pad + int(w * 0.08), base - int(h * 0.42), int(w * 0.84), int(h * 0.62)))
    for cx, cy, r in puffs:      # small highlight on each puff, upper-left
        pygame.draw.circle(surf, hi, (int(cx - r * 0.35), int(cy - r * 0.4)), max(1, int(r * 0.35)))
    surf.fill((0, 0, 0, 0), (0, base, surf.get_width(), surf.get_height()))
    for x in range(surf.get_width()):   # shaded underside band
        for y in range(base - 4, base):
            if surf.get_at((x, y)).a:
                surf.set_at((x, y), under)
    mask = pygame.mask.from_surface(surf)
    shadow = mask.to_surface(setcolor=(16, 24, 48, 50), unsetcolor=(0, 0, 0, 0))
    return surf, shadow


class Cloud:
    def __init__(self, rng, W, H, anywhere=True):
        self.sprite, self.shadow = make_cloud(rng)
        self.W, self.H = W, H
        self.rng = rng
        self.x = rng.uniform(-200, W) if anywhere else -self.sprite.get_width() - 160
        self.y = rng.uniform(0, H - 200)
        self.vx = rng.uniform(4, 8)
        self.vy = self.vx * 0.12

    def update(self, dt):
        self.x += self.vx * dt
        self.y += self.vy * dt
        if self.x > self.W + 200 or self.y > self.H:
            self.x = -self.sprite.get_width() - 160
            self.y = self.rng.uniform(-100, self.H - 300)


BIRD_FRAMES = (    # wings up, level, down (relative pixels; body at 0,0)
    ((0, 0), (-1, -1), (-2, -2), (1, -1), (2, -2)),
    ((0, 0), (-1, 0), (-2, 0), (1, 0), (2, 0)),
    ((0, 0), (-1, 0), (-2, 1), (1, 0), (2, 1)),
    ((0, 0), (-1, 0), (-2, 0), (1, 0), (2, 0)),
)


class Flock:
    """A small V (or loose group) of birds crossing the view, high above the city."""

    def __init__(self, saver, rng):
        self.saver, self.rng = saver, rng
        self.wait = rng.uniform(0, 12)
        self.birds = []

    def spawn(self):
        sv, rng = self.saver, self.rng
        cx, cy = sv.cam[0] + sv.vw / 2, sv.cam[1] + sv.vh / 2
        city = sv.city
        poleward = 1 if city.data["lat"] >= 0 else -1      # +1: north is the pole
        migrate = {"spring": poleward, "autumn": -poleward}.get(city.season)
        vee = migrate is not None and rng.random() < 0.7
        if vee:
            # migrating V: north in spring, south in autumn (flipped south of the
            # equator), give or take a little.  Map north (-y) is up-right on screen.
            gdx, gdy = rng.uniform(-0.35, 0.35), -migrate
            ux, uy = (gdx - gdy) * 2, (gdx + gdy)          # grid -> screen (32x16 tiles)
            L = math.hypot(ux, uy)
            self.ux, self.uy = ux / L, uy / L
        else:
            a = rng.uniform(0, 2 * math.pi)
            self.ux, self.uy = math.cos(a), math.sin(a)
        reach = math.hypot(sv.vw, sv.vh) / 2 + 40
        side = rng.uniform(-0.35, 0.35) * reach
        self.x = cx - self.ux * reach - self.uy * side
        self.y = cy - self.uy * reach + self.ux * side
        self.left = reach * 2 + 80
        self.speed = rng.uniform(22, 36)
        gull = sv.city.open_water and rng.random() < 0.6
        self.color = (238, 238, 234) if gull else (44, 44, 50)
        n = rng.randint(5, 13) if vee else rng.randint(2, 6)
        if vee:
            gull = False         # gulls don't fly in V's
            self.color = (44, 44, 50)
        self.birds = []
        for i in range(n):
            if vee:
                k, side_ = (i + 1) // 2, (1 if i % 2 else -1)
                bx, by = -k * 5, side_ * k * 4         # along / across the heading
            else:
                bx, by = rng.uniform(-14, 6), rng.uniform(-10, 10)
            self.birds.append((bx, by, rng.uniform(0, 4), rng.uniform(6, 9)))

    def update(self, dt):
        if not self.birds:
            self.wait -= dt
            if self.wait <= 0:
                self.spawn()
            return
        d = self.speed * dt
        self.x += self.ux * d
        self.y += self.uy * d
        self.left -= d
        if self.left <= 0:
            self.birds = []
            self.wait = self.rng.uniform(6, 30)

    def draw(self, view, now, tint):
        if not self.birds:
            return
        sv = self.saver
        col = tuple(c * t // 255 for c, t in zip(self.color, tint))
        W, H = view.get_size()
        for bx, by, ph, rate in self.birds:
            wob = math.sin(now * 1.3 + ph) * 1.2
            x = self.x + self.ux * bx - self.uy * (by + wob) - sv.ix
            y = self.y + self.uy * bx + self.ux * (by + wob) - sv.iy
            frame = BIRD_FRAMES[int(now * rate + ph) % 4]
            for dx, dy in frame:
                px, py = int(x) + dx, int(y) + dy
                if 0 <= px < W and 0 <= py < H:
                    view.set_at((px, py), col)


class Plane:
    """An airliner high over the city at night: only its lights are easy to see."""

    def __init__(self, saver, rng):
        a = rng.uniform(0, 2 * math.pi)
        self.ux, self.uy = math.cos(a), math.sin(a) * 0.6
        L = math.hypot(self.ux, self.uy)
        self.ux, self.uy = self.ux / L, self.uy / L
        reach = math.hypot(saver.vw, saver.vh) / 2 + 30
        side = rng.uniform(-0.3, 0.3) * saver.vh
        self.x = saver.cam[0] + saver.vw / 2 - self.ux * reach - self.uy * side
        self.y = saver.cam[1] + saver.vh / 2 - self.uy * reach + self.ux * side
        self.left = 2 * reach

    def update(self, dt):
        d = 46 * dt
        self.x, self.y, self.left = self.x + self.ux * d, self.y + self.uy * d, self.left - d

    def draw(self, view, now, ix, iy):
        x, y, ux, uy = self.x - ix, self.y - iy, self.ux, self.uy

        def at(along, across):
            return (int(x + ux * along - uy * across), int(y + uy * along + ux * across))

        body = (52, 58, 84)
        pygame.draw.line(view, body, at(7, 0), at(-7, 0), 2)
        for s in (-1, 1):
            pygame.draw.line(view, body, at(1, 0), at(-3, 8 * s), 2)
            pygame.draw.line(view, body, at(-6, 0), at(-8, 3 * s))
        for k in (4, 2, 0, -2, -4):
            view.fill((214, 190, 130), (*at(k, 0), 1, 1))           # cabin windows
        view.fill((255, 50, 40), (*at(-3, -8), 2, 2))               # port red, starboard green
        view.fill((60, 255, 110), (*at(-3, 8), 2, 2))
        view.fill((255, 250, 226), (*at(8, 0), 2, 1))
        if now % 1.3 < 0.09 or 0.2 < now % 1.3 < 0.29:              # strobe
            for s in (-8, 8):
                q = at(-4, s)
                view.fill((255, 255, 255), (q[0] - 1, q[1], 4, 1))
                view.fill((255, 255, 255), (q[0], q[1] - 1, 1, 3))


def soft_spot(r, col, steps=4):
    """A flattened pool of light in a few even bands, to add to the picture."""
    spr = pygame.Surface((2 * r + 1, r + 1))
    for k in range(steps):
        f = 1 - k / steps
        pygame.draw.ellipse(spr, shade(col, (k + 1) / steps),
                            (r - int(r * f), (r - int(r * f)) // 2, 2 * int(r * f) + 1, int(r * f) + 1))
    return spr


@functools.lru_cache(maxsize=None)
def beam_tables():
    """The light thrown on the road ahead of a car, for 48 directions on screen:
    (pixel offsets from the car [48, n, 2], colors [48, n, 3]), padded with black."""
    import numpy as np
    R, dirs = 17, []
    for k in range(48):
        a = k * 2 * math.pi / 48
        dx, dy = math.cos(a), math.sin(a)
        px = []
        for x in range(-R, R + 1):
            for y in range(-R, R + 1):
                along = x * dx + y * dy
                across = abs(-x * dy + y * dx)
                if 2 <= along <= 15 and across <= 0.6 + along * 0.2:
                    f = (0.9, 0.62, 0.4, 0.2)[min(3, int((along - 2) / 3.4))]
                    px.append((x, y, int(62 * f), int(57 * f), int(42 * f)))
        dirs.append(px)
    most = max(map(len, dirs))
    t = np.array([px + [(0, 0, 0, 0, 0)] * (most - len(px)) for px in dirs], dtype=np.int32)
    return t[:, :, :2], t[:, :, 2:]


# ------------------------------------------------------------- the saver ---
def draw_panel(screen, font, lines, scale):
    pad = 6 * scale
    surfs = [font.render(t, False, (0, 0, 0)) for t in lines]
    surfs = [pygame.transform.scale(t, (t.get_width() * scale, t.get_height() * scale)) for t in surfs]
    w = max(t.get_width() for t in surfs) + pad * 2
    h = sum(t.get_height() for t in surfs) + pad * 2
    sw, sh = screen.get_size()
    x, y = 16 * scale, sh - h - 16 * scale
    b = scale
    pygame.draw.rect(screen, (192, 192, 192), (x, y, w, h))
    pygame.draw.rect(screen, (255, 255, 255), (x, y, w, b))
    pygame.draw.rect(screen, (255, 255, 255), (x, y, b, h))
    pygame.draw.rect(screen, (0, 0, 0), (x, y + h - b, w, b))
    pygame.draw.rect(screen, (0, 0, 0), (x + w - b, y, b, h))
    pygame.draw.rect(screen, (128, 128, 128), (x + b, y + h - 2 * b, w - 2 * b, b))
    pygame.draw.rect(screen, (128, 128, 128), (x + w - 2 * b, y + b, b, h - 2 * b))
    cy = y + pad
    for i, t in enumerate(surfs):
        if i > 0:
            t.set_alpha(170)
        screen.blit(t, (x + pad, cy))
        cy += t.get_height()


class Saver:
    sun_override = None     # degrees; set by --sun= for testing
    season_override = None  # set by --season= for testing
    hour_override = None    # set by --hour= for testing (parked cars, beaches)
    weather_override = None  # set by --weather=rain|snow|clear for testing
    visitor_override = None  # set by --visitor=balloon|blimp|ufo|fireworks for testing
    # settings.json "calm": true, or --calm.  Just the city, slowly: no people, birds, sky
    # visitors, planes, sirens or fireflies; nothing flashes or flickers; half the traffic,
    # few boats, softer rain and neon
    calm = False
    VISIT_GAP = (6 * 60, 14 * 60)   # seconds between sky visitors

    def __init__(self, screen, scale, city_secs, speed, remember=False):
        self.screen = screen
        self.remember = remember     # note which cities have been shown, for the next start
        self.scale = scale
        self.city_secs = city_secs
        self.speed = speed * 0.6 if self.calm else speed
        self.paths = sorted(glob.glob(os.path.join(DATA_DIR, "*.json")))
        if not self.paths:
            raise SystemExit("No cities found. Run fetch_cities.py first.")
        self.path = self.upcoming = None
        self.font = pygame.font.Font(None, 16)
        self.rng = random.Random()
        sw, sh = screen.get_size()
        self.vw = math.ceil(sw / scale)
        self.vh = math.ceil(sh / scale)
        self.buf = pygame.Surface(((self.vw + 1) * scale, (self.vh + 1) * scale))
        self.next_city()

    def load(self, path):
        self.city = City(path)
        c, rng = self.city, self.rng
        rn, ra = c.road_graph
        if any(ra):
            self.cars = c.place_cars(rng)
        elif c.roads:
            self.cars = [Mover(c, c.roads, rng, rng.uniform(0.8, 1.6)) for _ in range(min(500, len(c.roads) // 4))]
        else:
            self.cars = []
        if self.calm:
            self.cars = self.cars[::2]
        for car in self.cars:
            car.color = rng.choice(CAR_COLORS)
        tn, ta = c.rail_graph
        if any(ta):
            self.trains = [GraphTrain(c, rng) for _ in range(min(6, max(1, len(tn) // 60)))]
        elif c.rails:
            self.trains = [Train(c, rng) for _ in range(min(6, len(c.rails) // 40))]
        else:
            self.trains = []
        self.boats = [Boat(c, rng, r) for r in c.ferries if len(r) > 1][:5]
        if c.open_water:
            self.boats += [Boat(c, rng) for _ in range(min(12, max(2, len(c.open_water) // 300)))]
        if len(c.canal_water) > 30:
            self.boats += [CanalBoat(c, rng) for _ in range(min(10, len(c.canal_water) // 70))]
        if self.calm:
            self.boats = self.boats[::3]
        W, H = c.surface.get_size()
        self.clouds = [Cloud(rng, W, H) for _ in range(16)]
        self.flocks = [] if self.calm else [Flock(self, rng) for _ in range(3)]
        self.people_setup()
        self.night_setup()
        elev = self.sun_override if self.sun_override is not None else sun_elevation(c.data["lat"], c.data["lon"])
        if elev < 4:
            _ = self.city.lights      # build the night layer now, not as a hitch on the first dark frame
        c.park_cars()
        c.set_beach(None if self.weather_override else recent_weather(c.name))
        self.cows = [Cow(c, tiles, i, k, rng) for i, (tiles, size) in enumerate(herd_sizes(c.herds, c.season))
                     for k in range(size)]
        self.weather, self.wx_amount = None, 1
        self.drops = []
        self.next_flash = 0
        if self.weather_override:
            w = None if self.weather_override == "clear" else self.weather_override
            self.set_weather((w, 1.0))
        else:
            # real weather in the background; random weather if offline / it fails
            import threading
            self._wx = None
            city = c
            upcoming = self.upcoming

            def job():
                try:
                    res = fetch_weather(city.name, city.data["lat"], city.data["lon"])
                except Exception as e:          # offline, timeout, bad reply...
                    print(f"weather fetch failed ({e}); using random weather", file=sys.stderr, flush=True)
                    res = self.pick_weather(random.Random())
                if self.city is city:
                    self._wx = res
                try:
                    self.prepare(upcoming)
                except Exception as e:
                    print(f"preparing the next city failed ({e})", file=sys.stderr, flush=True)
            threading.Thread(target=job, daemon=True).start()
        free = [b for b in self.boats if isinstance(b, Boat)]
        for b in free:
            b.others = free
        self.started = time.monotonic()
        self.sky_t = -1e9
        self.tint = None
        self.haze = (0, 0, 0)
        self.cam = self.rand_point()
        self.target = self.rand_point(far_from=self.cam)
        release_memory()

    SEEN_FILE = os.path.join(CACHE_DIR, "shown.json")
    # the little window in the settings dialog goes through the cities on its own, so
    # that it neither repeats the same few nor uses up turns of the real thing
    PREVIEW_SEEN_FILE = os.path.join(CACHE_DIR, "shown-preview.json")

    def seen(self):
        """When each city was last shown: {file name: time}."""
        try:
            with open(self.SEEN_FILE) as f:
                return dict(json.load(f))
        except (OSError, ValueError, TypeError):
            return {}

    def mark_seen(self):
        self.marked = True
        if not self.remember or not self.path:
            return
        seen = self.seen()
        seen[os.path.basename(self.path)] = time.time()
        tmp = f"{self.SEEN_FILE}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(seen, f)
            os.replace(tmp, self.SEEN_FILE)
        except OSError:
            pass

    def pick_city(self, *but):
        """A city not shown yet, else one of the few not shown for longest.  (The saver
        is often on for a minute or two: a fresh shuffle each time would keep missing some.)"""
        seen = self.seen()
        pool = [p for p in self.paths if p not in but] or self.paths
        new = [p for p in pool if os.path.basename(p) not in seen]
        pool.sort(key=lambda p: seen.get(os.path.basename(p), 0))
        return self.rng.choice(new or pool[:5])

    def next_city(self):
        if self.path:
            self.mark_seen()
        self.path = self.upcoming or self.pick_city()
        self.upcoming = self.pick_city(self.path)        # always know what comes after
        self.marked = False
        self.load(self.path)

    def prepare(self, path):
        """(background) Look up the next city's snow, and if it needs a new picture
        (first visit, snow came or went), have another process draw it meanwhile."""
        if not path:
            return
        with open(path) as f:
            data = json.load(f)
        try:
            fetch_weather(data["name"], data["lat"], data["lon"])    # known when the city comes up
        except Exception:
            pass                             # offline: do without
        season = ground_season(data)
        base = os.path.splitext(os.path.basename(path))[0]
        cache = os.path.join(CACHE_DIR, f"{base}-v{RENDER_VERSION}-{season}.png")
        if os.path.exists(cache) and os.path.getmtime(cache) >= os.path.getmtime(path):
            return
        import subprocess
        env = {k: v for k, v in os.environ.items() if k not in ("XSCREENSAVER_WINDOW", "SDL_WINDOWID")}
        subprocess.run(["nice", "-n", "10", sys.executable, os.path.abspath(__file__), "--render", path],
                       env=dict(env, SDL_VIDEODRIVER="dummy"), stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=300)

    def on_map(self, pt):
        """True if the whole view at camera position pt shows map (the map is a
        diamond; the corners of its bounding image are empty)."""
        proj = self.city.proj
        (ox, oy), (ax, ay), (bx, by) = proj(0, 0), proj(1, 0), proj(0, 1)
        a, b, c, d = ax - ox, bx - ox, ay - oy, by - oy
        det = a * d - b * c
        n = self.city.n
        for vx, vy in ((pt[0], pt[1]), (pt[0] + self.vw, pt[1]),
                       (pt[0], pt[1] + self.vh), (pt[0] + self.vw, pt[1] + self.vh)):
            u, v = vx - ox, vy - oy
            gx, gy = (d * u - b * v) / det, (-c * u + a * v) / det
            if not (0.5 <= gx <= n - 0.5 and 0.5 <= gy <= n - 0.5):
                return False
        return True

    def rand_point(self, far_from=None):
        n = self.city.n
        best = None
        for _ in range(60):
            gx = self.rng.uniform(n * 0.22, n * 0.78)
            gy = self.rng.uniform(n * 0.22, n * 0.78)
            sx, sy = self.city.proj(gx, gy)
            pt = self.clamp((sx - self.vw / 2, sy - self.vh / 2 - 30))
            if not self.on_map(pt):
                continue
            if far_from is None:
                return pt
            dist = math.hypot(pt[0] - far_from[0], pt[1] - far_from[1])
            if best is None or abs(dist - 700) < abs(best[0] - 700):
                best = (dist, pt)
        if best is None:                     # (tiny window or map): the center always fits
            sx, sy = self.city.proj(n / 2, n / 2)
            return self.clamp((sx - self.vw / 2, sy - self.vh / 2))
        return best[1]

    def clamp(self, pt):
        W, H = self.city.surface.get_size()
        return (max(0, min(W - self.vw - 2, pt[0])), max(0, min(H - self.vh - 2, pt[1])))

    def update(self, dt):
        dx = self.target[0] - self.cam[0]
        dy = self.target[1] - self.cam[1]
        d = math.hypot(dx, dy)
        step = self.speed * dt
        if d <= step:
            self.cam = self.target
            self.target = self.rand_point(far_from=self.cam)
        else:
            self.cam = (self.cam[0] + dx / d * step, self.cam[1] + dy / d * step)
        if getattr(self, "_wx", None) is not None:
            self.set_weather(self._wx)
            self._wx = None
        self.tick = k = (getattr(self, "tick", 0) + 1) % 10
        keep_distance(self.cars, dt)
        for i, car in enumerate(self.cars):      # cars out of sight move in fewer, bigger steps
            if getattr(car, "near", True):
                car.update(dt)
            elif i % 10 == k:
                car.update(dt * 10)
        for m in self.trains + self.boats + self.clouds + self.flocks:
            m.update(dt)
        self.update_sky_show(dt)
        self.update_people(dt)
        self.update_night(dt)
        for cow in self.cows:
            cow.update(dt, self)

    def night_setup(self):
        """Fireflies, and the timers for planes, flashing blue lights and windows."""
        c, rng = self.city, self.rng
        self.plane, self.next_plane = None, rng.uniform(8, 40)
        self.siren, self.next_siren = None, rng.uniform(10, 40)
        self.windows_off = []
        self.fireflies = []                  # (sx, sy, phase, depth limit): warm-weather nights
        month_warm = c.season == "summer" or (c.season == "spring" and self.warm_now())
        if month_warm and not self.calm:
            for y in range(c.n):
                for x in range(c.n):
                    t = c.tiles[y][x]
                    if t in (PARK, FOREST, GRASS, FARM) and \
                            (x // 5 * 7 + y // 5 * 11) % 4 == 0 and rng.random() < 0.3:     # in patches
                        sx, sy = c.proj(x + rng.random(), y + rng.random())
                        self.fireflies.append((sx, sy - rng.uniform(1, 5), rng.random() * 50, x + y + 1))

    def draw_fireflies(self, s, cx, cy):
        """One screen pixel each, whatever the pixel size, with a faint glow at the
        brightest; none under a cloud."""
        scr = self.screen
        W, H = scr.get_size()
        clouds = [(cl.x, cl.y, cl.x + cl.lit.get_width(), cl.y + cl.lit.get_height()) for cl in self.clouds]
        for x, y, k in self.ff_pts:
            if any(x0 <= x < x1 and y0 <= y < y1 for x0, y0, x1, y1 in clouds):
                continue
            px, py = int((x - cx) * s), int((y - cy) * s)
            if not (1 <= px < W - 1 and 1 <= py < H - 1):
                continue
            if k > 0.6 and s > 1:
                g = int(60 * (k - 0.6) / 0.4)
                for ox, oy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    r0, g0, b0 = scr.get_at((px + ox, py + oy))[:3]
                    scr.set_at((px + ox, py + oy), (min(255, r0 + g), min(255, g0 + g + g // 4), b0))
            r0, g0, b0 = scr.get_at((px, py))[:3]
            c = mix((70, 90, 40), (226, 255, 120), k)
            scr.set_at((px, py), (max(r0, c[0]), max(g0, c[1]), max(b0, c[2])))

    def warm_now(self):
        import datetime as _dt
        cl = self.city.data.get("climate")
        return bool(cl) and cl["t"][_dt.date.today().month - 1] >= 18

    def update_night(self, dt):
        if self.calm or getattr(self, "night", 0) < 0.4:
            return
        rng, c = self.rng, self.city
        # people switch lights off and on again
        lit = c.windows_lit
        if lit and rng.random() < dt * 2.5:
            surf = c.lights
            if len(self.windows_off) > 60 or (self.windows_off and rng.random() < 0.45):
                (x, y), col = self.windows_off.pop(rng.randrange(len(self.windows_off)))
                surf.fill(col, (x, y, 1, 2))
            else:
                for _ in range(60):
                    x, y = lit[rng.randrange(len(lit))]
                    if self.visible(x, y, 0):
                        col = surf.get_at((x, y))[:3]
                        if max(col) > 150:
                            self.windows_off.append(((x, y), col))
                            surf.fill((0, 0, 0), (x, y, 1, 2))
                        break
        if self.plane:
            self.plane.update(dt)
            if self.plane.left <= 0:
                self.plane, self.next_plane = None, rng.uniform(35, 100)
        elif self.weather in (None, "cloudy"):
            self.next_plane -= dt
            if self.next_plane <= 0:
                self.plane = Plane(self, rng)
        # now and then an ambulance or police car hurries through
        if self.siren:
            car = self.siren[0]
            self.siren[1] -= dt
            if self.siren[1] <= 0 or not car.near:
                car.speed /= 1.7
                car.color = self.siren[2]
                self.siren, self.next_siren = None, rng.uniform(45, 110)
        else:
            self.next_siren -= dt
            if self.next_siren <= 0:
                near = [car for car in self.cars if isinstance(car, GraphMover) and car.near and
                        self.visible(*car.rough_pos(), -20)]
                if len(near) < 12:                        # (too quiet a place)
                    self.next_siren = 20
                else:
                    def in_view(car):
                        (sx, sy), _ = car.pos()
                        return not car.hidden and c.depth[int(sx), int(sy)] <= car.depth_limit()
                    car = rng.choice([car for car in near if in_view(car)] or near)
                    self.siren = [car, 45.0, car.color]
                    car.speed *= 1.7
                    car.color = (244, 246, 250)

    def shine_beams(self, view, beams, ix, iy):
        """Add the light of all headlights at once, pixel by pixel: only what each
        beam lights up, and only where nothing nearer is in the way."""
        if not beams:
            return
        import numpy as np
        depth = self.city.depth
        at, light = beam_tables()
        x, y, lim, k = np.array(beams, dtype=np.int32).T
        px, py, col = x[:, None] + at[k, :, 0], y[:, None] + at[k, :, 1], light[k]
        vw, vh = view.get_size()
        ok = (px >= ix) & (py >= iy) & (px < min(ix + vw, depth.shape[0])) & (py < min(iy + vh, depth.shape[1]))
        px, py, col, lim = px[ok], py[ok], col[ok], np.broadcast_to(lim[:, None], ok.shape)[ok]
        ok = depth[px, py] <= lim
        # (beams overlap: add them up before touching the picture)
        spot, where = np.unique((px[ok] - ix) * vh + py[ok] - iy, return_inverse=True)
        col = col[ok]
        total = np.stack([np.bincount(where, col[:, c], len(spot)) for c in range(3)], 1).astype(np.int32)
        pic = pygame.surfarray.pixels3d(view)
        vx, vy = spot // vh, spot % vh
        pic[vx, vy] = np.minimum(255, pic[vx, vy] + total)

    def draw_night(self, view, now, ix, iy, lamps):
        """The lights that move or change, on top of the still ones."""
        c = self.city
        depth = c.depth
        W_, H_ = depth.shape
        add = pygame.BLEND_RGB_ADD

        def clear(x, y, lim):
            x, y = int(x), int(y)
            return 0 <= x < W_ and 0 <= y < H_ and depth[x, y] <= lim

        def shed(spr, x0, y0, lim):
            """Add a patch of light, less whatever part is behind something nearer."""
            w, h = spr.get_size()
            if x0 < 0 or y0 < 0 or x0 + w > W_ or y0 + h > H_:
                return
            hid = depth[x0:x0 + w, y0:y0 + h] > lim
            if hid.any():
                spr = spr.copy()
                px = pygame.surfarray.pixels3d(spr)
                px[hid] = 0
                del px
            view.blit(spr, (x0 - ix, y0 - iy), special_flags=add)

        head, tail = (196, 188, 150), (176, 30, 26)
        beams, dots = [], []
        for sx, sy, dx, dy, lim, car in lamps:
            a = math.atan2((dx + dy) / 2, dx - dy)
            was = getattr(car, "beam", None)
            if was is not None and now - was[1] < 0.5:      # swing round bends, don't jump
                turn = (a - was[0] + math.pi) % (2 * math.pi) - math.pi
                most = 5 * max(0.0, now - was[1])
                a = was[0] + max(-most, min(most, turn))
            car.beam = (a, now)
            beams.append((int(sx), int(sy), lim, int(round(a / (2 * math.pi) * 48)) % 48))
            ox, oy = round(math.cos(a) * 2.4), round(math.sin(a) * 2.4)
            dots.append((sx + ox, sy + oy, head, lim))
            dots.append((sx - ox, sy - oy, tail, lim))
        self.shine_beams(view, beams, ix, iy)
        for dot in dots:
            self.put(view, *dot)
        if self.siren and self.siren[0].near and not self.siren[0].hidden:
            car = self.siren[0]
            (sx, sy), _ = car.pos()
            f = now * 2.6 % 1.0
            if f % 0.25 < 0.15:                            # two flashes a side
                col = (40, 90, 255) if f < 0.5 else (255, 40, 50)
                spots = self.__dict__.setdefault("_spots", {})
                if col not in spots:
                    spots[col] = soft_spot(20, shade(col, 0.5))
                lim = car.depth_limit()
                shed(spots[col], int(sx) - 20, int(sy) - 10, lim)
                for k in (-1, 0):
                    self.put(view, int(sx) + k, int(sy) - 3, mix(col, (255, 255, 255), 0.4), lim)
        # red lights on tall things: added on as light, so at dawn and dusk they fade
        # out against the lit roofs instead of showing as dark specks
        k = max(0.0, min(1.0, (self.night_level - 0.3) / 0.45))
        vw_, vh_ = view.get_size()
        for sx, sy, ph in c.beacons if k > 0.05 else ():
            if (self.calm or (now * 0.55 + ph) % 1.0 < 0.5) and self.visible(sx, sy, 2):
                x, y = sx - ix, sy - iy
                for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
                    if 0 <= x + dx < vw_ and 0 <= y + dy < vh_:
                        r, g, b = view.get_at((x + dx, y + dy))[:3]
                        want = (255, 84, 70) if dx == dy == 0 else \
                            (min(255, r + 110), int(g * 0.45), int(b * 0.45))    # redden, never darken
                        view.set_at((x + dx, y + dy), mix((r, g, b), want, k))
        for x, y in c.tvs:                                 # somebody's watching television
            if self.visible(x, y, 0):
                f = 0.62 if self.calm else 0.62 + 0.38 * math.sin(int(now * 5 + x) * 12.9898 + y)
                view.fill((int(80 * f), int(140 * f), int(235 * f)), (x - ix, y - iy, 1, 2))
        for sx, sy in c.life.get("lighthouses", ()):
            if self.visible(sx, sy, 170):
                a = now * 0.7
                x, y = sx - ix, sy - iy
                beam = pygame.Surface((320, 160))
                for w, k in ((0.10, 22), (0.05, 30)):
                    pygame.draw.polygon(beam, (k, k, int(k * 0.8)), [(160, 80)] + [
                        (160 + 155 * math.cos(a + q), 80 + 77 * math.sin(a + q)) for q in (-w, w)])
                view.blit(beam, (x - 160, y - 80), special_flags=add)
                view.fill((255, 246, 200), (x - 2, y - 1, 4, 2))
        self.ff_pts = []
        if self.weather in (None, "cloudy"):
            for sx, sy, ph, lim in self.fireflies:
                if not self.visible(sx, sy, 0):
                    continue
                blink = math.sin(now * 1.1 + ph * 7)
                if blink < 0.1:
                    continue
                x = sx + 4 * math.sin(now * 0.23 + ph) + 1.5 * math.sin(now * 0.7 + ph * 3)
                y = sy + 2.5 * math.sin(now * 0.31 + ph * 2)
                if clear(x, y, lim):
                    # (drawn later, on the screen itself: a firefly is far smaller than one
                    # map pixel, which is over half a meter across)
                    self.ff_pts.append((x, y, (blink - 0.1) / 0.9))

    def update_sky_show(self, dt):
        now = time.monotonic()
        if not hasattr(self, "visitor"):
            self.visitor = None
            self.fw = Fireworks(self, random.Random())
            self.fw_on, self.fw_check = False, -1e9
            self.next_visit = now + random.uniform(*self.VISIT_GAP)
            ov = self.visitor_override
            if ov in ("balloon", "blimp", "ufo"):
                self.visitor = Visitor(self, random.Random(), ov)
                if ov == "ufo":                      # skip the swoop in snapshots
                    self.visitor.state, self.visitor.t = "hover", 2.0
                    self.visitor.x, self.visitor.y = self.visitor.tx, self.visitor.ty
                else:
                    self.visitor.x = self.vw * 0.5
        if now - self.fw_check > 20:
            self.fw_check = now
            d = self.city.data
            self.fw_on = self.visitor_override == "fireworks" or fireworks_due(
                d["lat"], d["lon"], city_utc_offset(self.city.name, d["lon"]))
        night = getattr(self, "night", 0)
        if self.fw_on and night > 0.3 and self.weather in (None, "cloudy"):
            self.fw.update(dt, now)
        elif self.fw.shells:
            self.fw.update(0, now - 1e6)              # clear once the show ends
        v = self.visitor
        if v:
            v.update(dt)
            if v.done:
                self.visitor = None
                self.next_visit = now + random.uniform(*self.VISIT_GAP)
        elif now > self.next_visit:
            self.next_visit = now + random.uniform(*self.VISIT_GAP)
            if self.weather in (None, "cloudy") and not self.calm:
                rng = random.Random()
                if night > 0.5:
                    kind = "ufo" if rng.random() < 0.5 else "blimp"
                elif getattr(self, "sun_up", True):
                    kind = "balloon" if rng.random() < 0.55 else "blimp"
                else:
                    kind = None
                if kind:
                    self.visitor = Visitor(self, rng, kind)

    def pick_weather(self, rng):
        """Random fallback: usually clear; now and then rain, or snowfall in cold winters."""
        if rng.random() > 0.3:
            return (None, 1)
        season = self.city.season
        if season == "snow":
            return ("snow", 1.0) if rng.random() < 0.85 else ("rain", 1.0)
        if season == "winter" and abs(self.city.data["lat"]) > 38 and rng.random() < 0.2:
            return ("snow", 1.0)
        return ("rain", 1.0)

    def set_weather(self, w):
        kind, amount = w
        if self.calm:                        # no lightning, and half the rain or snow
            kind, amount = "rain" if kind == "storm" else kind, amount * 0.5
        self.weather, self.wx_amount = kind, amount
        self.city.set_beach(kind)
        rng = self.rng
        n = {"rain": 150, "storm": 230, "snow": 360}.get(kind, 0)
        n = int(n * amount)
        # precipitation particles in view space: (x, y phase, speed factor)
        self.drops = [(rng.uniform(-60, self.vw + 20), rng.uniform(0, 1), rng.uniform(0.75, 1.25))
                      for _ in range(n)]
        self.sky_t = -1e9        # re-evaluate the light now
        self.tint = None

    def rain_layers(self):
        """Two tileable textures of faint, thin streaks (near and far)."""
        key = (self.weather, self.wx_amount, self.night > 0.5)
        if getattr(self, "_rain_key", None) == key:
            return self._rain
        rng = random.Random(7)
        T = 512
        amt = self.wx_amount * (1.4 if self.weather == "storm" else 1.0)
        dim = 0.6 if self.night > 0.5 else 1.0
        layers = []
        for count, length, lvl in ((int(260 * amt), (14, 24), 34), (int(420 * amt), (8, 14), 20)):
            t = pygame.Surface((T, T))
            t.fill((0, 0, 0))
            for _ in range(count):
                x, y = rng.uniform(0, T), rng.uniform(0, T)
                L = rng.uniform(*length)
                c = int(lvl * dim * rng.uniform(0.7, 1.2))
                col = (c, c + 3, c + 8)
                for ox in (-T, 0):          # copies so streaks wrap across tile edges
                    for oy in (-T, 0):
                        pygame.draw.line(t, col, (x + ox, y + oy), (x + ox + L * 0.22, y + oy + L))
            layers.append(t)
        self._rain_key, self._rain = key, layers
        return layers

    def draw_rain(self, screen, now):
        W, H = screen.get_size()
        T = 512
        for t, speed in zip(self.rain_layers(), (1100, 700)):
            off = now * speed
            oy = int(off) % T
            ox = int(off * 0.22) % T
            for y in range(oy - T, H, T):
                for x in range(ox - T, W, T):
                    screen.blit(t, (x, y), special_flags=pygame.BLEND_RGB_ADD)

    def draw_weather(self, view, now):
        vw, vh = view.get_size()
        night = self.night
        if self.weather == "fog":
            k = int(70 * (1 - 0.6 * night))
            view.blit(self.solid((vw, vh), (205, 205, 205), 2), (0, 0), special_flags=pygame.BLEND_RGB_MULT)
            view.blit(self.solid((vw, vh), (k, k, k + 4), 3), (0, 0), special_flags=pygame.BLEND_RGB_ADD)
            return
        if self.weather == "storm" and now > self.next_flash:   # lightning
            if now < self.next_flash + 0.12 or self.next_flash + 0.22 < now < self.next_flash + 0.3:
                view.blit(self.solid((vw, vh), (90, 90, 104), 3), (0, 0), special_flags=pygame.BLEND_RGB_ADD)
            elif now > self.next_flash + 0.3:
                self.next_flash = now + self.rng.uniform(6, 20)
        if self.weather in ("rain", "storm"):
            pass        # rain is drawn at full resolution after upscaling (draw_rain)
        else:
            bright = (226, 232, 244) if night > 0.5 else (250, 252, 255)
            dim = (170, 180, 200) if night > 0.5 else (196, 202, 214)
            span = vh + 20
            for x0, ph, k in self.drops:
                y = (ph * span + now * 26 * k) % span - 10
                x = x0 + math.sin(now * 0.9 * k + ph * 20) * 6 + y * 0.12
                if k > 1.17:         # a few nearer flakes: bigger, brighter, with a soft gray edge
                    view.fill(dim, (int(x) - 1, int(y), 4, 2))
                    view.fill(dim, (int(x), int(y) - 1, 2, 4))
                    view.fill(bright, (int(x), int(y), 2, 2))
                else:
                    view.set_at((int(x), int(y)), dim)

    def solid(self, size, col, slot=0):
        """Cached solid-color surface (for fast multiply/add blits)."""
        key = (size, col)
        cache = self.__dict__.setdefault("_solids", {})
        c = cache.get(slot)
        if c is None or c[0] != key:
            surf = pygame.Surface(size)
            surf.fill(col)
            cache[slot] = c = (key, surf)
        return c[1]

    def draw_buoys(self, view, now, ix, iy):
        c = self.city
        p = c.proj
        wm, depth = c.watermask, c.depth
        W_, H_ = wm.shape
        night = getattr(self, "night", 0)
        if c.season in ("winter", "snow"):
            show = ("red", "green")          # swimming lines come out for the season
        else:
            show = ("red", "green", "swim")
        for i, (gx, gy, kind) in enumerate(c.buoys):
            if kind not in show:
                continue
            sx, sy = p(gx, gy, WATER_Z)
            if not (ix - 4 <= sx < ix + self.vw + 4 and iy - 8 <= sy < iy + self.vh + 4):
                continue
            x, y = int(sx), int(sy)
            if not (0 <= x < W_ and 0 <= y < H_) or not wm[x, y] or depth[x, y] > int(gx) + int(gy) + 1:
                continue
            bob = int(round(math.sin(now * 1.8 + i * 1.3) * 0.6))
            vx, vy = x - ix, y - iy + bob
            if kind == "swim":
                view.fill((240, 170, 40), (vx, vy - 1, 2, 2))
            else:
                col = (210, 50, 44) if kind == "red" else (40, 150, 70)
                view.fill(col, (vx, vy - 3, 2, 3))
                view.fill(shade(col, 0.6), (vx, vy - 1, 2, 1))
                view.fill((60, 60, 64), (vx, vy - 5, 1, 2))
                if night > 0.3 and (now + i * 0.7) % 4 < 0.4:      # flashing light
                    view.fill((255, 120, 110) if kind == "red" else (130, 255, 150), (vx - 1, vy - 6, 3, 2))
            view.fill((30, 70, 140), (vx - 1, vy + 1, 4, 1))          # a little wake ring

    # ------------------------------------------------------------- people
    WALKABLE = None

    def people_setup(self):
        """Candidate spots for pedestrians (plazas, pedestrian streets, parks, dry
        sand) and swimmers (just off beaches), with their screen positions."""
        import numpy as np
        c = self.city
        n = c.n
        walk = []
        for y in range(n):
            for x in range(n):
                t = c.tiles[y][x]
                if t in (PLAZA, PARK) or t == BEACH and (x, y) in c.busy_sand:
                    walk.append((x, y, t))
        self.walk_tiles = walk
        self.walk_set = {(x, y) for x, y, _ in walk}
        pts = [c.proj(x + 0.5, y + 0.5) for x, y, _ in walk]
        self.walk_sx = np.array([q[0] for q in pts] or [0], dtype=np.float32)
        self.walk_sy = np.array([q[1] for q in pts] or [0], dtype=np.float32)
        self.people = []
        self.swimmers = []

    def people_target(self):
        """How many walkers to keep on screen: sparse, fewer at night, in bad
        weather and in winter."""
        if self.calm:
            return 0
        k = 1.0
        night = getattr(self, "night", 0)
        k *= 1 - 0.8 * night
        if self.weather in ("rain", "storm", "snow"):
            k *= 0.25
        elif self.weather == "fog":
            k *= 0.6
        if self.city.season in ("winter", "snow"):
            k *= 0.6
        return k

    def update_people(self, dt):
        if not hasattr(self, "walk_tiles"):
            return
        import numpy as np
        rng = random.Random()
        c = self.city
        ix, iy = self.cam
        # tiles on screen
        on = ((self.walk_sx > ix - 30) & (self.walk_sx < ix + self.vw + 30) &
              (self.walk_sy > iy - 30) & (self.walk_sy < iy + self.vh + 30)).nonzero()[0]
        k = self.people_target()
        want = int(min(40, len(on) / 7) * k) if len(self.walk_tiles) else 0
        alive = []
        for pp in self.people:
            sx, sy = c.proj(pp[0], pp[1])
            if ix - 60 < sx < ix + self.vw + 60 and iy - 60 < sy < iy + self.vh + 60:
                alive.append(pp)
        self.people = alive
        while len(self.people) < want and len(on):
            x, y, t = self.walk_tiles[int(on[rng.randrange(len(on))])]
            if t == BEACH and (c.season in ("winter", "snow") or getattr(self, "night", 0) > 0.3):
                continue_ok = False
            else:
                continue_ok = True
            if not continue_ok:
                if rng.random() < 0.9:
                    break
                continue
            a = rng.uniform(0, 2 * math.pi)
            self.people.append([x + rng.random(), y + rng.random(), math.cos(a), math.sin(a),
                                rng.uniform(0.05, 0.09), rng.choice(PEOPLE_CLOTHES), rng.choice(PEOPLE_SKIN),
                                rng.uniform(0, 10)])
        if len(self.people) > want + 3:
            self.people = self.people[:want]
        for pp in self.people:
            pp[7] -= dt
            if pp[7] <= 0:                         # now and then, a new direction (or a pause)
                a = rng.uniform(0, 2 * math.pi)
                spd = 0 if rng.random() < 0.2 else rng.uniform(0.05, 0.09)
                pp[2], pp[3], pp[4], pp[7] = math.cos(a), math.sin(a), spd, rng.uniform(3, 12)
            nx, ny = pp[0] + pp[2] * pp[4] * dt, pp[1] + pp[3] * pp[4] * dt
            if (int(nx), int(ny)) in self.walk_set:
                pp[0], pp[1] = nx, ny
            else:
                pp[2], pp[3] = -pp[2], -pp[3]
        # swimmers: summer days off beaches, a handful
        sun = getattr(self, "sun_up", True) and getattr(self, "night", 0) < 0.2
        swim_ok = (not self.calm and c.season == "summer" and sun and self.weather is None and len(c.surf))
        if not swim_ok:
            self.swimmers = []
        else:
            sx_, sy_ = c.surf_sx, c.surf_sy
            ons = ((sx_ > ix) & (sx_ < ix + self.vw) & (sy_ > iy) & (sy_ < iy + self.vh) & c.bathing).nonzero()[0]
            target = int(min(14, len(ons) // 8) * min(1, c.beach_crowd(None) * 1.5) + 0.5)
            self.swimmers = [sw for sw in self.swimmers if sw[3] in set(ons.tolist())]
            while len(self.swimmers) < target:
                i = int(ons[rng.randrange(len(ons))])
                gx, gy, nx, ny = c.surf[i]
                d = rng.uniform(0.3, 1.4)
                self.swimmers.append([gx + nx * d + rng.uniform(-0.3, 0.3), gy + ny * d + rng.uniform(-0.3, 0.3),
                                      rng.choice(PEOPLE_SKIN), i, rng.uniform(0, 6)])

    def draw_fountains(self, view, now, ix, iy):
        """Jets of water: drops thrown up and out, a function of time only."""
        now %= 3600
        for n, (sx, sy, top) in enumerate(self.city.fountains):
            if not self.visible(sx, sy, 16):
                continue
            x, y = sx - ix, sy - iy
            h = top * (0.85 + 0.15 * math.sin(now * 1.3 + n))        # the jet breathes a little
            ring = (now * 1.1 + n * 0.37) % 1.0                      # ripple in the basin
            r = 1 + int(ring * 3)
            for dx in (-r, r):
                view.fill((150, 212, 238), (x + dx, y, 1, 1))
            view.fill((206, 232, 248), (x, int(y - h * 0.75), 1, int(h * 0.75)))
            for k in range(10):
                ph = (now * 0.9 + k * 0.1 + n * 0.13) % 1.0          # 0 leaves the nozzle, 1 lands
                side = ((k * 7 + n) % 5 - 2) * top * 0.22
                px, py = x + side * ph, y - 4 * h * ph * (1 - ph)
                view.fill((246, 251, 255) if k % 2 else (190, 226, 246), (int(px), int(py), 1, 1))

    def draw_people(self, view, now, ix, iy):
        if not getattr(self, "people", None) and not getattr(self, "swimmers", None):
            return
        c = self.city
        p = c.proj
        depth = c.depth
        W_, H_ = depth.shape
        for gx, gy, dx, dy, spd, cloth, skin, _ in self.people:
            sx, sy = p(gx, gy)
            x, y = int(sx), int(sy)
            if not (0 <= x < W_ and 2 <= y < H_) or depth[x, y - 2] > int(gx) + int(gy) + 1:
                continue
            step = int(now * 4 + gx * 7) % 2 if spd else 0      # a little gait
            vx, vy = x - ix, y - iy
            view.fill(shade(cloth, 0.7), (vx + step - 1 + 1, vy, 1, 1))    # legs
            view.fill(cloth, (vx, vy - 2, 1, 2))                          # body
            view.fill(skin, (vx, vy - 3, 1, 1))                           # head
        wm = c.watermask
        for gx, gy, skin, _, ph in self.swimmers:
            sx, sy = p(gx, gy, WATER_Z)
            x, y = int(sx), int(sy + math.sin(now * 2 + ph) * 0.5)
            if not (0 <= x < W_ and 0 <= y < H_) or not wm[x, y] or depth[x, y] > int(gx) + int(gy) + 1:
                continue
            view.fill(skin, (x - ix, y - iy, 1, 1))
            if (now * 1.5 + ph) % 3 < 0.4:                                # a splash
                view.fill((220, 236, 248), (x - ix + 1, y - iy, 1, 1))

    def draw_surf(self, view, now, ix, iy):
        """Waves rolling in to the beach and foam at the waterline.  Each shore
        point carries a few crests moving in along its normal; neighboring
        points share the phase, so the crests read as long lines."""
        c = self.city
        sx, sy = c.surf_sx, c.surf_sy
        on = ((sx > ix - 40) & (sx < ix + self.vw + 40) &
              (sy > iy - 40) & (sy < iy + self.vh + 40)).nonzero()[0]
        if not len(on):
            return
        p = c.proj
        wm, depth = c.watermask, c.depth
        W_, H_ = wm.shape
        white = (236, 244, 248)
        foam_k = 0.55 + 0.25 * math.sin(now * 1.1)
        for i in on:
            gx, gy, nx, ny = c.surf[i]
            tx, ty = -ny * 0.19, nx * 0.19          # half a crest segment, along the shore
            lim = int(gx) + int(gy) + 1
            off = 0.06 * math.sin(gx * 0.21 + gy * 0.13)    # slow along the shore: long crests
            crests = []
            for k in range(3):
                f = (now * 0.09 + k / 3 + off) % 1.0
                if f < 0.15:
                    continue
                a = ((f - 0.15) / 0.85) ** 1.4
                crests.append(((1 - f) * 2.4, a * 0.85))
            crests.append((0.06, foam_k))         # the wash at the waterline
            for d, a in crests:
                qx, qy = gx + nx * d, gy + ny * d
                ax, ay = p(qx - tx, qy - ty, WATER_Z)
                bx, by = p(qx + tx, qy + ty, WATER_Z)
                mx, my = int((ax + bx) / 2), int((ay + by) / 2)
                if not (0 <= mx < W_ and 0 <= my < H_) or not wm[mx, my] or depth[mx, my] > lim:
                    continue
                pygame.draw.line(view, mix(WATER_C, white, a),
                                 (int(ax) - ix, int(ay) - iy), (int(bx) - ix, int(by) - iy))

    def put_water(self, view, wx, wy, col, limit):
        """A water glint: only where the map actually shows water (not on a
        street ribbon or bridge deck that overlaps a water tile)."""
        wm = self.city.watermask
        if 0 <= wx < wm.shape[0] and 0 <= wy < wm.shape[1] and wm[wx, wy]:
            self.put(view, wx, wy, col, limit)

    def put(self, view, wx, wy, col, limit):
        """Plot one world pixel unless a nearer building covers it."""
        depth = self.city.depth
        if 0 <= wx < depth.shape[0] and 0 <= wy < depth.shape[1] and depth[wx, wy] > limit:
            return
        vx, vy = wx - self.ix, wy - self.iy
        if 0 <= vx < view.get_width() and 0 <= vy < view.get_height():
            view.set_at((vx, vy), col)

    def draw_boat(self, view, b, gx, gy, hx, hy, lim):
        """Blit a boat's sprite, less what is behind nearer buildings and bridge decks."""
        b.turn_sprite(hx, hy)
        tmp = boat_sprite(b.kind, b.seed % 5 if b.kind == "barge" else 0, b.facing, b.speed > 0.2)
        cx, cy = self.city.proj(gx, gy, WATER_Z)
        w, h = tmp.get_size()
        ox, oy = int(cx) - w // 2, int(cy) - w // 2 - 20
        depth = self.city.depth
        x0, y0 = max(0, ox), max(0, oy)
        x1, y1 = min(depth.shape[0], ox + w), min(depth.shape[1], oy + h)
        if x1 > x0 and y1 > y0:
            region = depth[x0:x1, y0:y1] > lim
            if region.any():
                tmp = tmp.copy()
                alpha = pygame.surfarray.pixels_alpha(tmp)
                alpha[x0 - ox:x1 - ox, y0 - oy:y1 - oy][region] = 0
                del alpha
        at = view.blit(tmp, (ox - self.ix, oy - self.iy))
        if at.w and at.h:
            self.hulls.append((b, at))
            shown = pygame.surfarray.array_alpha(tmp.subsurface(at.move(self.ix - ox, self.iy - oy))) > 0
            self.afloat[at.x:at.right, at.y:at.bottom][shown] = len(self.hulls)

    def unlit_hulls(self, view):
        """The boats as they are now, to put back once the still lights are on: those
        include reflections in the water, which a boat floats on top of."""
        wm = self.city.watermask
        kept = []
        for _, at in self.hulls:
            x, y = at.x + self.ix, at.y + self.iy
            sel = self.afloat[at.x:at.right, at.y:at.bottom] > 0
            sel = sel & wm[x:x + at.w, y:y + at.h]
            if sel.any():
                kept.append((at, sel, pygame.surfarray.array3d(view.subsurface(at))[sel]))
        return kept

    def visible(self, sx, sy, m=8):
        return self.ix - m < sx < self.ix + self.vw + m and self.iy - m < sy < self.iy + self.vh + m

    def draw(self, now):
        import numpy as np
        s = self.scale
        cx, cy = self.cam
        ix, iy = int(cx), int(cy)
        self.ix, self.iy = ix, iy
        fx, fy = cx - ix, cy - iy
        W, H = self.city.surface.get_size()
        rect = pygame.Rect(ix, iy, min(self.vw + 1, W - ix), min(self.vh + 1, H - iy))
        view = self.city.surface.subsurface(rect).copy()
        p = self.city.proj

        # water sparkle
        t = now * 0.8
        c = self.city
        wsx, wsy = c.water_sx, c.water_sy
        on = ((wsx > ix - 20) & (wsx < ix + self.vw + 20) &
              (wsy > iy - 20) & (wsy < iy + self.vh + 20)).nonzero()[0]
        water = c.water
        for i in on:
            x, y = water[i]
            if self.calm and (x + y) % 2:
                continue
            sx, sy = float(wsx[i]), float(wsy[i])
            ph = math.sin(t + (x * 12.9898 + y * 78.233)) * 0.5 + 0.5
            lim = x + y + 1
            if ph > 0.82:
                ox = int(((x * 7 + y * 13) % 9) - 4)
                wy = int(sy) - 1 + (x % 3) - 1
                for k in range(3):
                    self.put_water(view, int(sx) + ox + k, wy, (200, 226, 255), lim)
            elif ph < 0.12:
                ox = int(((x * 5 + y * 3) % 7) - 3)
                for k in range(4):
                    self.put_water(view, int(sx) + ox + k, int(sy) + 1, (24, 64, 128), lim)

        if len(c.surf):
            self.draw_surf(view, now, ix, iy)
        self.draw_buoys(view, now, ix, iy)
        for cow in self.cows:
            cow.draw(view, self, ix, iy)
        self.draw_fountains(view, now, ix, iy)
        self.draw_people(view, now, ix, iy)

        # boats, far ones first; afloat notes which boat each pixel shows, for the lights later
        self.afloat = np.zeros(view.get_size(), dtype=np.uint16)
        self.hulls = []
        for b in sorted(self.boats, key=lambda b: sum(b.gpos()[:2])):
            gx, gy, hx, hy = b.gpos()
            if b.route:
                if b.docked():
                    continue          # at the terminal
            elif not self.city.is_water(int(gx), int(gy)):
                continue
            sx, sy = p(gx, gy, WATER_Z)
            if not self.visible(sx, sy):
                continue
            lim = int(gx) + int(gy)     # strictly behind: bridges in this tile hide the boat
            self.draw_boat(view, b, gx, gy, hx, hy, lim)

        # trains
        carriages = []
        for tr in self.trains:
            trail = tr.trail
            for k in range(tr.cars):
                i = len(trail) - 1 - k * 8
                if i < 1:
                    break
                seg = trail[max(0, i - 6):i + 1]
                if any(q is None or q[2] for q in seg):      # in a tunnel (or across the jump)
                    continue
                (ax, ay), (bx, by) = trail[i][:2], trail[max(0, i - 6)][:2]
                if not self.visible(ax, ay, 20):
                    continue
                for j in range(7):
                    qx = int(ax + (bx - ax) * j / 6)
                    qy = int(ay + (by - ay) * j / 6)
                    col = shade(tr.color, 0.8) if k == 0 and j < 2 else tr.color
                    lim = trail[max(0, i - j)][3]       # where this bit is, not the engine
                    self.put(view, qx, qy - 2, col, lim)
                    self.put(view, qx, qy - 1, col, lim)
                    if j % 2:
                        carriages.append((qx, qy - 1, lim))
                    self.put(view, qx, qy, (50, 50, 56), lim)

        # cars
        lamps = []
        # which cars are in or near the view: worked out a few times a second (with
        # room for what moves in the meantime), not for every car every frame
        recheck = now - getattr(self, "_near_t", -1e9) > 0.2
        if recheck:
            self._near_t = now
        for c in self.cars:
            if isinstance(c, GraphMover):
                if recheck:
                    c.near = self.visible(*c.rough_pos(), 70)
                if not c.near:
                    continue
            (sx, sy), (dx, dy) = c.pos()
            if getattr(c, "hidden", False) or not self.visible(sx, sy, 4):
                continue
            lim = c.depth_limit()
            # whole pixels along the line of travel: sideways and up-down steps
            # together, and the lights always in the same place on the car
            ux, uy = dx - dy, (dx + dy) / 2
            if abs(ux) > abs(uy):
                x = round(sx)
                sx, sy = x, round(sy + (x - sx) * uy / ux)
            else:
                y = round(sy)
                sx, sy = round(sx + (y - sy) * ux / uy), y
            lamps.append((sx, sy, dx, dy, lim, c))
            sdx, sdy = dx - dy, (dx + dy) / 2
            w = 3 if abs(sdx) > abs(sdy) * 1.2 else 2
            bx, by = int(sx) - 1, int(sy) - 1
            k = getattr(c, "shade", 0)
            body = mix(c.color, (16, 16, 20), k) if k else c.color
            for py in range(3):
                col = body if py < 2 else (30, 30, 30)
                for px in range(w):
                    self.put(view, bx + px, by + py, col, lim)

        # steam from roof vents and chimneys (stateless: puffs are a function of time):
        # all of them in winter; the rest of the year only real smokestacks, and fainter
        cold = self.city.season in ("winter", "snow")
        if self.city.vents:
            puffs = steam_sprites()
            vw, vh = view.get_size()
            for sx, sy, ph, mapped in self.city.vents:
                if not (cold or mapped):
                    continue
                vx, vy = sx - ix, sy - iy
                if not (-30 <= vx < vw + 10 and -10 <= vy < vh + 40):
                    continue
                for k in range(4):
                    age = (now * 0.28 + ph + k / 4) % 1.0
                    r = 1 + int(age * 4.9)
                    a = int((1 - age) * 5.99)
                    if not cold:                    # thin haze: quickly gone in warm air
                        if age > 0.6:
                            continue
                        a = max(0, a - 4)
                    spr = puffs[r][a]
                    view.blit(spr, (int(vx + age * 9 - r), int(vy - age * 16 - r)))

        # time of day at this city (re-evaluated every 20 s)
        if now - self.sky_t > 20:
            self.sky_t = now
            elev = self.sun_override if self.sun_override is not None else \
                sun_elevation(self.city.data["lat"], self.city.data["lon"])
            tint, self.night = sky(elev)
            self.sun_up = elev > 0
            # seasonal light: pale, cool, hazy winter days; golden autumn; fresh spring
            mult, haze = SEASON_LIGHT.get(self.city.season, ((255, 255, 255), (0, 0, 0)))
            tint = tuple(a * b // 255 for a, b in zip(tint, mult))
            if self.weather:       # overcast: flatter, grayer light
                tint = tuple(a * b // 255 for a, b in zip(tint, (196, 202, 214)))
            day = 1 - self.night
            self.haze = tuple(int(h * day) for h in haze)
            if tint != getattr(self, "tint", None):
                self.tint = tint
                ct = tuple(min(255, int(c * 1.15) + 12) for c in tint)   # clouds catch a bit more light
                if self.weather:
                    ct = tuple(int(c * 0.78) for c in ct)                # rain clouds: darker gray
                for cl in self.clouds:
                    cl.lit = cl.sprite.copy()
                    if tint != (255, 255, 255):
                        cl.lit.fill(ct, special_flags=pygame.BLEND_RGB_MULT)
        tint, night = self.tint, self.night

        if self.sun_up and not self.weather:
            for cl in self.clouds:
                view.blit(cl.shadow, (int(cl.x + 70 - ix), int(cl.y + 150 - iy)))

        # (blitting a solid surface is ~150x faster than Surface.fill with a blend flag)
        if tint != (255, 255, 255):
            view.blit(self.solid(view.get_size(), tint), (0, 0), special_flags=pygame.BLEND_RGB_MULT)
        if any(self.haze):
            view.blit(self.solid(view.get_size(), self.haze, 1), (0, 0), special_flags=pygame.BLEND_RGB_ADD)
        if night > 0.02:
            vr = pygame.Rect(ix, iy, view.get_width(), view.get_height()).clip(
                pygame.Rect((0, 0), self.city.surface.get_size()))
            glow = self.city.lights.subsurface(vr)
            if night < 0.98:
                k = int(255 * night)
                glow = glow.copy()
                glow.blit(self.solid(glow.get_size(), (k, k, k)), (0, 0), special_flags=pygame.BLEND_RGB_MULT)
            kept = self.unlit_hulls(view)
            view.blit(glow, (0, 0), special_flags=pygame.BLEND_RGB_ADD)
            for at, sel, was in kept:
                px = pygame.surfarray.pixels3d(view.subsurface(at))
                px[sel] = was
                del px
        if night > 0.3:
            self.night_level = night
            self.draw_night(view, now, ix, iy, lamps)
            head = (255, 250, 214)
            for x, y, lim in carriages:     # lit train windows
                self.put(view, x, y, (255, 222, 140), lim)
            for tr in self.trains:          # train headlight
                seg = tr.trail[-3:]
                if len(tr.trail) > 3 and not any(q is None or q[2] for q in seg):
                    (ax, ay), (bx, by) = tr.trail[-1][:2], tr.trail[-3][:2]
                    ux, uy = ax - bx, ay - by
                    l = math.hypot(ux, uy) or 1
                    self.put(view, int(ax + ux / l * 2), int(ay + uy / l * 2) - 1, head, tr.trail[-1][3])
            vw, vh = view.get_size()
            for n, (b, _) in enumerate(self.hulls, 1):      # mast / cabin light
                gx, gy, hx, hy = b.gpos()
                sx, sy = p(gx, gy, WATER_Z)
                lim = int(gx) + int(gy)

                def boat_at(x, y):
                    x, y = x - ix, y - iy
                    return int(self.afloat[x, y]) if 0 <= x < vw and 0 <= y < vh else 0

                if boat_at(int(sx), int(sy) - 3) in (0, n):
                    self.put(view, int(sx), int(sy) - 3, (255, 236, 170), lim)
                hx, hy = b.turn_sprite(hx, hy)
                for u, z in BOAT_LIGHTS.get(b.kind, ()):        # cabin windows, and their shimmer below
                    qx, qy = (int(v) for v in p(gx + hx * u, gy + hy * u, WATER_Z))
                    if boat_at(qx, qy - z + 2) in (0, n):
                        self.put(view, qx, qy - z + 2, (255, 220, 136), lim)
                    k0 = 5
                    while k0 < 14 and boat_at(qx, qy + k0) == n:    # from its own waterline down
                        k0 += 1
                    for k in range(0, 7, 2):
                        x = qx + int(math.sin(now * 2.2 + k + 5 + qx * 0.7) * 1.4)
                        if not boat_at(x, qy + k0 + k):
                            self.put_water(view, x, qy + k0 + k, shade((190, 156, 92), 1.1 - (k + 5) / 14), lim)

        if self.sun_up and self.weather in (None, "cloudy"):   # birds fly by day, under the clouds
            for fl in self.flocks:
                fl.draw(view, now, tint)
        if self.plane and night > 0.4:
            self.plane.draw(view, now, ix, iy)
        if getattr(self, "fw", None) and self.fw.shells:
            self.fw.draw(view, now)
        for cl in self.clouds:      # clouds last: above the lights, pre-tinted
            view.blit(cl.lit, (int(cl.x - ix), int(cl.y - iy)))
        if self.weather and self.weather != "cloudy":
            self.draw_weather(view, now)

        pygame.transform.scale(view, (view.get_width() * s, view.get_height() * s),
                               self.buf.subsurface((0, 0, view.get_width() * s, view.get_height() * s)))
        self.screen.blit(self.buf, (-int(fx * s), -int(fy * s)))
        if getattr(self, "ff_pts", None):
            self.draw_fireflies(s, cx, cy)
        if getattr(self, "visitor", None):
            self.visitor.draw(self.screen, s, now, tint, night, [(cl.lit, cl.x - cx, cl.y - cy) for cl in self.clouds])
        if self.weather in ("rain", "storm"):
            self.draw_rain(self.screen, now)

        lat, lon = self.city.data["lat"], self.city.data["lon"]
        draw_panel(self.screen, self.font,
                   [self.city.name,
                    f"{abs(lat):.3f} {'N' if lat >= 0 else 'S'}, {abs(lon):.3f} {'E' if lon >= 0 else 'W'}"
                    "   -   map data (c) OpenStreetMap contributors"],
                   max(1, s))

        el = now - self.started
        if el > 8 and not self.marked:       # long enough to count as shown
            self.mark_seen()
        fade = 0
        if el < 1.5:
            fade = 1 - el / 1.5
        elif el > self.city_secs - 1.5:
            fade = min(1, (el - (self.city_secs - 1.5)) / 1.5)
        if fade > 0:
            veil = pygame.Surface(self.screen.get_size())
            veil.set_alpha(int(255 * fade))
            self.screen.blit(veil, (0, 0))
        if el > self.city_secs:
            self.next_city()


def main():
    args = sys.argv[1:]
    settings = load_settings()
    Saver.calm = "--calm" in args or settings.get("calm") is True
    if "--prerender" in args:
        pygame.init()
        pygame.display.set_mode((1, 1), pygame.HIDDEN)
        for path in sorted(glob.glob(os.path.join(DATA_DIR, "*.json"))):
            t0 = time.time()
            City(path)
            print(f"rendered {os.path.basename(path)} in {time.time() - t0:.1f}s", flush=True)
        return
    if "--render" in args:                   # one city (used in the background)
        pygame.init()
        pygame.display.set_mode((1, 1), pygame.HIDDEN)
        City(args[args.index("--render") + 1])
        return
    for a in args:
        if a.startswith("--sun="):
            Saver.sun_override = float(a[6:])
        if a.startswith("--season="):
            Saver.season_override = a[9:]
        if a.startswith("--hour="):
            Saver.hour_override = float(a[7:])
        if a.startswith("--weather="):
            Saver.weather_override = a[10:]
        if a.startswith("--visitor="):
            Saver.visitor_override = a[10:]
    if "--snapshot" in args:
        i = args.index("--snapshot")
        out = args[i + 1]
        which = args[i + 2] if len(args) > i + 2 and not args[i + 2].startswith("--") else None
        pygame.init()
        screen = pygame.display.set_mode((1920, 1080), pygame.HIDDEN)
        sv = Saver(screen, 2, 1e9, 14)
        if which:
            key = which.lower().replace(" ", "_")
            match = [p for p in sv.paths if key in os.path.basename(p).lower()]
            if not match:
                sys.exit(f"no city matching {which!r}")
            sv.load(match[0])
        for a in args:
            if a.startswith("--at="):
                gx, gy = (float(v) for v in a[5:].split(","))
                sx, sy = sv.city.proj(gx, gy)
                sv.cam = sv.clamp((sx - sv.vw / 2, sy - sv.vh / 2))
        for _ in range(60):
            sv.update(0.05)
        sv.started = time.monotonic() - 5
        sv.draw(time.monotonic())
        pygame.image.save(screen, out)
        if "--full" in args:
            pygame.image.save(sv.city.surface, out.replace(".png", "-full.png"))
        return

    scale = settings.get("scale", 2)                 # pixel size: 1 fine .. 4 chunky
    if not isinstance(scale, int) or isinstance(scale, bool) or not 1 <= scale <= 4:
        print(f"settings.json: scale {scale!r} ignored (use 1 to 4)", file=sys.stderr)
        scale = 2
    for a in args:
        if a.startswith("--scale="):
            scale = int(a.split("=")[1])
    pygame.init()
    pygame.mouse.set_visible(False)
    if os.environ.get("SDL_WINDOWID"):
        screen = pygame.display.set_mode((0, 0))
    elif "--fullscreen" in args:
        screen = pygame.display.set_mode((0, 0), pygame.FULLSCREEN)
    else:
        pygame.mouse.set_visible(True)
        screen = pygame.display.set_mode((1280, 720))
        pygame.display.set_caption("City Scroller")
    if screen.get_height() < 600:            # small preview window in the settings dialog
        scale = 1
        Saver.SEEN_FILE = Saver.PREVIEW_SEEN_FILE
    print(f"window {screen.get_width()}x{screen.get_height()}, scale {scale}, calm {Saver.calm}",
          file=sys.stderr)
    saver = Saver(screen, scale, city_secs=120, speed=12, remember=True)
    clock = pygame.time.Clock()
    last = time.monotonic()
    fps, fps_t = 30, -1e9
    while True:
        if last - fps_t > 30:        # re-check the power source now and then
            fps, fps_t = (20 if on_battery() else 30), last
        for ev in pygame.event.get():
            if ev.type == pygame.QUIT or (ev.type == pygame.KEYDOWN and ev.key in (pygame.K_ESCAPE, pygame.K_q)):
                return
            if ev.type == pygame.KEYDOWN and ev.key in (pygame.K_n, pygame.K_SPACE):
                saver.next_city()
        now = time.monotonic()
        dt = min(0.1, now - last)
        last = now
        saver.update(dt)
        saver.draw(now)
        pygame.display.flip()
        clock.tick(fps)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        traceback.print_exc(file=_logf)
        raise
