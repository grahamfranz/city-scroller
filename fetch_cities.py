#!/usr/bin/env python3
"""Fetch OpenStreetMap data for real cities and bake it into isometric tile grids.

Each city becomes a JSON file in ~/.local/share/city-scroller/cities/ holding a
GRID x GRID tile map plus buildings, point objects and ferry routes.

Usage:
    fetch_cities.py                 # fetch every city in cities.txt that isn't cached yet
    fetch_cities.py --force         # refetch everything
    fetch_cities.py --rebake        # re-bake from cached raw OSM data (no network)
    fetch_cities.py --add-rail-tunnels   # add railway tunnels to older raw caches
    fetch_cities.py --add-climate   # add climate records to cities fetched by older versions
    fetch_cities.py --add-places    # add town / village centers to cities fetched by older versions
    fetch_cities.py --check         # show per-city sanity metrics (bakes warn on big swings)
    fetch_cities.py "Name" lat lon  # fetch a single extra city
"""
import base64
import json
import math
import os
import random
import re
import sys
import time
import urllib.parse
import urllib.request

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.expanduser("~/.local/share/city-scroller/cities")
PRIVATE_LIST = os.path.expanduser("~/.config/city-scroller/cities.txt")
RAW_DIR = os.path.expanduser("~/.cache/city-scroller/osm")
OVERPASS = "https://overpass-api.de/api/interpreter"
UA = "city-scroller-screensaver/1.0"
FORMAT = 2

GRID = 128          # tiles per side
TILE_M = 20.0       # meters per tile
SS = 4              # supersampling for rasterising areas

# Tile codes (shared with the renderer)
(GRASS, WATER, PARK, FOREST, ROAD, _UNUSED, RAIL, RES, COM, IND, CIVIC,
 LU_RES, LU_COM, LU_IND, BEACH, PLAZA, PARKING, PITCH, POOL, PIER, CEMETERY,
 CONSTRUCTION, FARM) = range(23)

# kinds of field (aux of a FARM tile = kind * 256 + parcel number)
ROWS, RICE, ORCHARD, VINES, CROP_UNKNOWN, PASTURE = range(6)
# kind of FOREST tile (aux): as mapped, or 0 when the map doesn't say
WOOD_CONIFER, WOOD_LEAFY, WOOD_MIXED, WOOD_MARSH, WOOD_SWAMP = range(1, 6)

# aux values
SPORT = {"soccer": 1, "american_football": 1, "rugby_union": 1, "rugby_league": 1,
         "australian_football": 1, "cricket": 1, "field_hockey": 1,
         "tennis": 2, "basketball": 3, "baseball": 4, "softball": 4,
         "athletics": 5, "running": 5, "multi": 3, "volleyball": 3}
BRIDGE_FLAG = 4

RES_TAGS = {"house", "residential", "apartments", "detached", "semidetached_house",
            "terrace", "bungalow", "dormitory", "cabin", "farm"}
COM_TAGS = {"commercial", "retail", "office", "hotel", "supermarket", "kiosk", "mall"}
BUSY_SHOPS = {"supermarket", "wholesale", "mall", "department_store", "doityourself", "general", "hardware"}
IND_TAGS = {"industrial", "warehouse", "factory", "manufacture", "hangar", "storage_tank",
            "service", "garage", "garages", "transportation", "parking"}
CIVIC_TAGS = {"church", "cathedral", "chapel", "school", "university", "hospital", "public",
              "civic", "government", "train_station", "stadium", "museum", "college",
              "mosque", "temple", "synagogue", "fire_station", "library", "basilica",
              "shrine", "townhall", "courthouse", "grandstand"}

PED_CARVE = 0.8     # pedestrian alleys open a building tile only if it's less covered than this
ROAD_CLASS = {"motorway": 3, "trunk": 3, "motorway_link": 2, "trunk_link": 2,
              "primary": 2, "secondary": 2, "tertiary": 2, "primary_link": 2,
              "secondary_link": 2, "tertiary_link": 1, "residential": 1,
              "unclassified": 1, "living_street": 1}

NAMED_COLORS = {
    "white": (236, 234, 226), "black": (52, 52, 56), "grey": (150, 150, 150),
    "gray": (150, 150, 150), "lightgrey": (196, 196, 192), "lightgray": (196, 196, 192),
    "darkgrey": (96, 96, 100), "darkgray": (96, 96, 100), "silver": (190, 192, 196),
    "red": (170, 64, 52), "darkred": (120, 44, 40), "brown": (130, 86, 60),
    "maroon": (110, 50, 44), "beige": (220, 204, 168), "tan": (206, 180, 140),
    "cream": (238, 228, 196), "yellow": (226, 200, 90), "orange": (214, 130, 60),
    "pink": (220, 160, 160), "green": (90, 140, 90), "darkgreen": (52, 96, 60),
    "lightgreen": (150, 196, 140), "blue": (80, 110, 170), "lightblue": (150, 180, 214),
    "darkblue": (50, 64, 110), "navy": (50, 60, 100), "teal": (70, 130, 130),
    "sandstone": (214, 190, 140), "brick": (166, 84, 60), "copper": (100, 160, 140),
    "gold": (214, 180, 80), "ivory": (240, 236, 220), "khaki": (196, 186, 130),
    "olive": (128, 128, 70), "purple": (120, 80, 130), "terracotta": (190, 100, 70),
}


def parse_color(v):
    if not v:
        return None
    v = v.strip().lower().split(";")[0].replace(" ", "").replace("_", "").replace("-", "")
    m = re.fullmatch(r"#?([0-9a-f]{6})", v)
    if m:
        h = m.group(1)
        return [int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)]
    m = re.fullmatch(r"#?([0-9a-f]{3})", v)
    if m:
        return [int(c * 2, 16) for c in m.group(1)]
    c = NAMED_COLORS.get(v) or EXTRA_COLORS.get(v)
    if not c:
        for pre, k in (("light", 0.35), ("dark", -0.35)):
            base = v[len(pre):] if v.startswith(pre) else None
            base = base and (NAMED_COLORS.get(base) or EXTRA_COLORS.get(base))
            if base:
                t = 255 if k > 0 else 0
                c = tuple(int(x + (t - x) * abs(k)) for x in base)
                break
    return list(c) if c else None


EXTRA_COLORS = {   # CSS names and spellings seen in OSM that NAMED_COLORS lacks
    "peru": (205, 133, 63), "wheat": (245, 222, 179), "firebrick": (178, 34, 34),
    "darkkhaki": (189, 183, 107), "khaki": (240, 230, 140), "mediumaquamarine": (102, 205, 170),
    "aquamarine": (127, 255, 212), "lightyellow": (255, 255, 224), "lightskyblue": (135, 206, 250),
    "skyblue": (135, 206, 235), "salmon": (250, 128, 114), "sienna": (160, 82, 45),
    "chocolate": (210, 105, 30), "sandybrown": (244, 164, 96), "burlywood": (222, 184, 135),
    "rosybrown": (188, 143, 143), "indianred": (205, 92, 92), "terracotta": (204, 78, 52),
    "brick": (156, 74, 54), "brickred": (156, 74, 54), "yellowbrown": (174, 134, 60),
    "ivory": (255, 255, 240), "linen": (250, 240, 230), "slategray": (112, 128, 144),
    "slategrey": (112, 128, 144), "steelblue": (70, 130, 180), "teal": (0, 128, 128),
    "olive": (128, 128, 0), "navy": (0, 0, 128), "maroon": (128, 0, 0), "gold": (255, 215, 0),
    "copper": (184, 115, 51), "sand": (194, 178, 128), "zwart": (0, 0, 0), "wit": (255, 255, 255),
    "rood": (200, 40, 40), "grijs": (128, 128, 128), "bruin": (130, 80, 40),
}


def parse_num(v):
    if not v:
        return None
    m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", v)
    if not m:
        return None
    x = float(m.group(1))
    if "ft" in v or "'" in v:
        x *= 0.3048
    return x


# ---------------------------------------------------------------- download ---
PLACE_KINDS = "city|town|village|hamlet|suburb|quarter|neighbourhood"
# how far a settlement reaches from its center point (meters) when the map gives no population
PLACE_REACH = {"city": 2000, "town": 900, "suburb": 600, "quarter": 400, "neighbourhood": 300,
               "village": 300, "hamlet": 120}


def places_bbox(s, w, n, e, pad_m=3000):
    """The map's box widened a few km: a town centered just outside still reaches in."""
    dlat = pad_m / 111320.0
    dlon = pad_m / (111320.0 * math.cos(math.radians((s + n) / 2)))
    return f"{s - dlat},{w - dlon},{n + dlat},{e + dlon}"


def overpass_query(lat, lon, half_m):
    dlat = half_m / 111320.0
    dlon = half_m / (111320.0 * math.cos(math.radians(lat)))
    s, w, n, e = lat - dlat, lon - dlon, lat + dlat, lon + dlon
    bbox = f"{s},{w},{n},{e}"
    wide = places_bbox(s, w, n, e)
    q = f"""
[out:json][timeout:180][maxsize:536870912];
(
  way["building"]({bbox});
  relation["building"]({bbox});
  way["building:part"]({bbox});
  way["highway"]({bbox});
  way["railway"~"^(rail|light_rail|subway|tram|narrow_gauge)$"]({bbox});
  way["natural"~"^(water|wood|beach|sand|scrub|grassland|heath|wetland|tree_row|coastline)$"]({bbox});
  relation["natural"~"^(water|wood|beach)$"]({bbox});
  way["waterway"~"^(river|riverbank|canal|dock)$"]({bbox});
  way["landuse"]({bbox});
  relation["landuse"]({bbox});
  way["leisure"~"^(park|garden|pitch|golf_course|playground|nature_reserve|stadium|swimming_pool|track|marina)$"]({bbox});
  relation["leisure"~"^(park|garden|golf_course|nature_reserve|stadium)$"]({bbox});
  way["amenity"~"^(parking|grave_yard|fountain)$"]({bbox});
  relation["amenity"="parking"]({bbox});
  way["place"~"^(island|square)$"]({bbox});
  relation["place"="island"]({bbox});
  way["area:highway"]({bbox});
  way["man_made"~"^(pier|breakwater|groyne|tower|lighthouse|crane|chimney|water_tower|mast)$"]({bbox});
  node["man_made"~"^(tower|lighthouse|crane|chimney|water_tower|mast)$"]({bbox});
  node["natural"="tree"]({bbox});
  node["amenity"="fountain"]({bbox});
  way["route"="ferry"]({bbox});
  node["place"~"^({PLACE_KINDS})$"]({wide});
);
out geom qt;
"""
    body = urllib.parse.urlencode({"data": q}).encode()
    req = urllib.request.Request(OVERPASS, data=body, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=240) as r:
        return json.load(r), (s, w, n, e)


def assemble(segments):
    """Join multipolygon member ways into closed rings by matching endpoints."""
    key = lambda p: (round(p["lat"], 7), round(p["lon"], 7))
    segs = [list(s) for s in segments if len(s) > 1]
    rings = []
    while segs:
        ring = segs.pop()
        changed = True
        while key(ring[0]) != key(ring[-1]) and changed:
            changed = False
            for i, sgm in enumerate(segs):
                if key(sgm[0]) == key(ring[-1]):
                    ring += sgm[1:]
                elif key(sgm[-1]) == key(ring[-1]):
                    ring += sgm[::-1][1:]
                elif key(sgm[-1]) == key(ring[0]):
                    ring = sgm[:-1] + ring
                elif key(sgm[0]) == key(ring[0]):
                    ring = sgm[::-1][:-1] + ring
                else:
                    continue
                segs.pop(i)
                changed = True
                break
        rings.append(ring)
    return rings


def coast_water_mask(coast, size):
    """Split the map along coastline ways into regions, then let each region vote
    water/land from sample points on either side of the lines (OSM convention:
    land on the left, water on the right). Robust to small gaps in the lines."""
    lines = Image.new("I", (size, size), 0)
    ld = ImageDraw.Draw(lines)
    for pts in coast:
        ld.line(pts, fill=-1, width=2)
    arr = np.array(lines)
    label = 0
    while True:
        free = np.argwhere(arr == 0)
        if len(free) == 0 or label > 500:
            break
        y, x = free[0]
        label += 1
        ImageDraw.floodfill(lines, (int(x), int(y)), label)
        arr = np.array(lines)
    votes = {}
    for pts in coast:
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            dx, dy = x1 - x0, y1 - y0
            L = math.hypot(dx, dy)
            if L == 0:
                continue
            nx, ny = -dy / L, dx / L      # right-hand side in y-down coords = water
            for t in np.linspace(0.1, 0.9, max(1, int(L / 6))):
                px, py = x0 + dx * t, y0 + dy * t
                for sgn in (1, -1):
                    qx, qy = int(px + sgn * nx * 4), int(py + sgn * ny * 4)
                    if 0 <= qx < size and 0 <= qy < size and arr[qy, qx] > 0:
                        v = votes.setdefault(int(arr[qy, qx]), [0, 0])
                        v[0 if sgn == 1 else 1] += 1
    if not votes:
        return None
    water_labels = [k for k, (w, l) in votes.items() if w > l]
    water = np.isin(arr, water_labels)
    line_px = arr < 0
    if line_px.any():
        nb = np.zeros_like(arr, dtype=np.int32)
        for sy in (-2, 0, 2):
            for sx in (-2, 0, 2):
                nb += np.roll(np.roll(water, sy, 0), sx, 1)
        water = np.where(line_px, nb >= 5, water)
    return water


def moor_platforms(grid, aux, wet_hr, path_lines):
    """Pontoons and landing stages whose gangway is too thin for the tile grid would
    float about on their own: give each a gangway to what is nearest (a path line on a
    bridge), and leave out any with nothing near enough to be moored to."""
    linked = set()                       # tiles a mapped gangway or footbridge touches
    for kind, pts in path_lines:
        if kind & 4:
            linked.update(line_tiles(pts))
    seen, loose = set(), []
    for y0, x0 in zip(*np.nonzero(grid == PIER)):
        if (x0, y0) in seen:
            continue
        body, stack, fast = [], [(int(x0), int(y0))], False
        seen.add((x0, y0))
        while stack:
            x, y = stack.pop()
            body.append((x, y))
            for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if not (0 <= q[0] < GRID and 0 <= q[1] < GRID):
                    fast = True          # goes on off the map
                elif grid[q[1], q[0]] == PIER:
                    if q not in seen:
                        seen.add(q)
                        stack.append(q)
                elif grid[q[1], q[0]] != WATER:
                    fast = True
        if not fast and not linked & set(body):
            loose.append(body)
    todo = {q for body in loose for q in body}
    while loose:
        best = None
        for body in loose:               # the one nearest to land, or to a pier that is moored
            for x, y in body:
                for ty in range(max(0, y - 4), min(GRID, y + 5)):
                    for tx in range(max(0, x - 4), min(GRID, x + 5)):
                        if grid[ty, tx] == WATER or (tx, ty) in todo:
                            continue
                        d = math.hypot(tx - x, ty - y)
                        if d <= 4 and (best is None or d < best[0]):
                            best = (d, body, (x, y), (tx, ty))
        if best is None:
            break
        d, body, (x, y), (tx, ty) = best
        loose.remove(body)
        todo -= set(body)
        if d < 1.5:                      # corner to corner: one more bit of deck
            grid[y, tx], aux[y, tx] = PIER, 0
        else:
            path_lines.append([4, [[x + 0.5, y + 0.5], [tx + 0.5, ty + 0.5]]])
    for x, y in todo:
        grid[y, x], aux[y, x] = WATER, 0
        wet_hr[y * SS:(y + 1) * SS, x * SS:(x + 1) * SS] = True


def line_tiles(pts):
    """4-connected list of tiles a polyline (in tile coords) passes through."""
    out = []
    seen = set()

    def add(t):
        if t not in seen and 0 <= t[0] < GRID and 0 <= t[1] < GRID:
            seen.add(t)
            out.append(t)

    prev = None
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        L = math.hypot(x1 - x0, y1 - y0)
        n = max(1, int(L / 0.2))
        for i in range(n + 1):
            t = i / n
            fx, fy = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
            cur = (int(math.floor(fx)), int(math.floor(fy)))
            if prev is None:
                add(cur)
            elif cur != prev:
                if cur[0] != prev[0] and cur[1] != prev[1]:
                    # diagonal step: add the corner tile nearer the line
                    a = (cur[0], prev[1])
                    b = (prev[0], cur[1])

                    def dist(tile):
                        cx, cy = tile[0] + 0.5, tile[1] + 0.5
                        return abs((x1 - x0) * (y0 - cy) - (x0 - cx) * (y1 - y0)) / (L or 1)
                    add(a if dist(a) <= dist(b) else b)
                add(cur)
            prev = cur
    return out


def poly_area(rings):
    a = 0.0
    for r in rings:
        for (x0, y0), (x1, y1) in zip(r, r[1:]):
            a += x0 * y1 - x1 * y0
    return abs(a) / 2


# ------------------------------------------------------------------- bake ---
def fetch_climate(lat, lon):
    """Monthly mean temperature (C) and rainfall (mm) over five years from Open-Meteo's
    archive.  Only coordinates rounded to ~10 km are sent.  None if unavailable."""
    y = time.gmtime().tm_year - 1
    url = ("https://archive-api.open-meteo.com/v1/archive?latitude=%.1f&longitude=%.1f"
           "&start_date=%d-01-01&end_date=%d-12-31&daily=temperature_2m_mean,precipitation_sum&timezone=UTC"
           % (lat, lon, y - 4, y))
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                day = json.load(r)["daily"]
            break
        except Exception as ex:
            print(f"    climate: error ({ex})", flush=True)
            time.sleep(10 * (attempt + 1))
    else:
        return None
    t, p = [[] for _ in range(12)], [0.0] * 12
    for d_, a, b in zip(day["time"], day["temperature_2m_mean"], day["precipitation_sum"]):
        m = int(d_[5:7]) - 1
        if a is not None:
            t[m].append(a)
        p[m] += b or 0
    if not all(t):
        return None
    return {"t": [round(sum(v) / len(v), 1) for v in t], "p": [round(v / 5) for v in p]}


def dryness(climate, lat):
    """0 = green, 1 = semi-arid (parched grass), 2 = desert: Koppen's B-climate rule
    (desert from 60% of the limit rather than half: gridded rainfall runs a bit wet)."""
    if not climate:
        return 0
    t, p = climate["t"], climate["p"]
    total = sum(p) or 1
    warm = sum(p[m] for m in ((3, 4, 5, 6, 7, 8) if lat >= 0 else (9, 10, 11, 0, 1, 2))) / total
    limit = 20 * sum(t) / 12 + (280 if warm >= 0.7 else 140 if warm >= 0.3 else 0)
    return 2 if total < limit * 0.6 else 1 if total < limit else 0


def rice_country(climate, lat, lon):
    """Wet, warm monsoon Asia: unlabelled farmland is most likely paddy."""
    return bool(climate) and 68 < lon < 146 and -11 < lat < 41 and \
        sum(climate["p"]) >= 900 and max(climate["t"]) >= 22


def field_rect(outline, fill=0.8):
    """Where a sports ground's markings go, as [cx, cy, length, width, angle] in
    tiles: its outline's smallest surrounding rectangle when the outline is near
    enough a rectangle, otherwise the biggest straight rectangle that fits inside
    it (a pitch marked out in an odd-shaped yard).  None for scraps."""
    pts = sorted(set(outline))
    if len(pts) < 3:
        return None

    def half(seq):
        h = []
        for p in seq:
            while len(h) >= 2 and (h[-1][0] - h[-2][0]) * (p[1] - h[-2][1]) - \
                    (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0]) <= 0:
                h.pop()
            h.append(p)
        return h[:-1]
    hull = half(pts) + half(pts[::-1])
    if len(hull) < 3:
        return None
    own = abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(outline, outline[1:]))) / 2
    tries = []
    for i in range(len(hull)):
        (x0, y0), (x1, y1) = hull[i], hull[(i + 1) % len(hull)]
        a = math.atan2(y1 - y0, x1 - x0)
        c, s = math.cos(a), math.sin(a)
        us = [x * c + y * s for x, y in hull]
        vs = [-x * s + y * c for x, y in hull]
        tries.append(((max(us) - min(us)) * (max(vs) - min(vs)), a, min(us), max(us), min(vs), max(vs)))
    area, a, u0, u1, v0, v1 = min(tries)
    if area <= 0:
        return None
    if own < fill * area:
        if fill < 0.8:            # ball fields keep their fan's rectangle or nothing
            return None
        best = None
        seen = set()
        for _area, a, u0, u1, v0, v1 in sorted(tries)[:8]:
            if round(a % (math.pi / 2), 2) in seen:
                continue
            seen.add(round(a % (math.pi / 2), 2))
            r = inside_rect(outline, a, u0, u1, v0, v1)
            if r and (best is None or r[0] > best[0]):
                best = (r[0], a) + r[1:]
        if not best or best[0] < 0.45 * own:   # a triangle's best is half
            return None
        _ar, a, u0, u1, v0, v1 = best
    L, W = u1 - u0, v1 - v0
    if min(L, W) < 0.25:
        return None
    cu, cv = (u0 + u1) / 2, (v0 + v1) / 2
    c, s = math.cos(a), math.sin(a)
    cx, cy = cu * c - cv * s, cu * s + cv * c
    if L < W:
        L, W, a = W, L, a + math.pi / 2
    a = (a + math.pi / 2) % math.pi - math.pi / 2
    return [round(float(v), k) for v, k in ((cx, 3), (cy, 3), (L, 3), (W, 3), (a, 4))]


def inside_rect(outline, a, u0, u1, v0, v1, step=0.08):
    """The biggest rectangle, turned to angle a, inside an outline: (area, u0, u1, v0, v1)."""
    c, s = math.cos(a), math.sin(a)
    ring = [(x * c + y * s, -x * s + y * c) for x, y in outline]
    nu, nv = max(1, int((u1 - u0) / step)), max(1, int((v1 - v0) / step))
    us = u0 + (np.arange(nu) + 0.5) * (u1 - u0) / nu
    vs = v0 + (np.arange(nv) + 0.5) * (v1 - v0) / nv
    U, V = np.meshgrid(us, vs)
    inside = np.zeros(U.shape, bool)
    for (ax, ay), (bx, by) in zip(ring, ring[1:]):
        if ay == by:
            continue
        cross = ((ay > V) != (by > V)) & (U < ax + (V - ay) * (bx - ax) / (by - ay))
        inside ^= cross
    du, dv = (u1 - u0) / nu, (v1 - v0) / nv
    heights = np.zeros(nu, int)
    best = None
    for row in range(nv):
        heights = np.where(inside[row], heights + 1, 0)
        stack = []
        for col in range(nu + 1):
            hgt = heights[col] if col < nu else 0
            start = col
            while stack and stack[-1][1] >= hgt:
                start, sh = stack.pop()
                ar = sh * (col - start)
                if best is None or ar > best[0]:
                    best = (ar, start, col, row - sh + 1, row + 1)
            stack.append((start, hgt))
    if not best or best[0] == 0:
        return None
    ar, c0, c1, r0, r1 = best
    return (ar * du * dv, u0 + c0 * du, u0 + c1 * du, v0 + r0 * dv, v0 + r1 * dv)


def home_plate(rect, outline):
    """Which corner of a ball field's rectangle home plate is at (0-3, or -1): the
    outfield's curve leaves the corner across from it empty."""
    cx, cy, L, W, a = rect
    c, s = math.cos(a), math.sin(a)
    gaps = []
    for su, sv in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        px = cx + su * L / 2 * c - sv * W / 2 * s
        py = cy + su * L / 2 * s + sv * W / 2 * c
        best = 1e9
        for (x0, y0), (x1, y1) in zip(outline, outline[1:]):
            dx, dy = x1 - x0, y1 - y0
            k = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / (dx * dx + dy * dy or 1)))
            best = min(best, math.hypot(px - x0 - k * dx, py - y0 - k * dy))
        gaps.append(best)
    far = max(range(4), key=gaps.__getitem__)
    rest = sorted(gaps)[:3]
    if gaps[far] < 0.2 * W or rest[-1] > 0.5 * gaps[far]:
        return -1
    return (far + 2) % 4


def bake(osm, bbox, lat, climate=None):
    s, w, n, e = bbox
    size = GRID * SS

    def proj(pt):
        return ((pt["lon"] - w) / (e - w) * size, (n - pt["lat"]) / (n - s) * size)

    def tproj(pt):
        x, y = proj(pt)
        return (x / SS, y / SS)

    px_per_m = SS / TILE_M
    cls = Image.new("L", (size, size), GRASS)
    d = ImageDraw.Draw(cls)
    aux_img = Image.new("L", (size, size), 0)

    ways = []      # (tags, rings, holes, raw_geometry_lists)
    coast = []
    nodes = []
    for el in osm.get("elements", []):
        tags = el.get("tags", {})
        if el["type"] == "node":
            nodes.append((tags, el))
        elif el["type"] == "way" and "geometry" in el:
            pts = [proj(p) for p in el["geometry"]]
            if tags.get("natural") == "coastline":
                coast.append(pts)
                continue
            ways.append((tags, [pts], [], [el["geometry"]]))
        elif el["type"] == "relation":
            outer = [m["geometry"] for m in el.get("members", [])
                     if m.get("role") in ("outer", "") and m.get("type") == "way" and "geometry" in m]
            inner = [m["geometry"] for m in el.get("members", [])
                     if m.get("role") == "inner" and m.get("type") == "way" and "geometry" in m]
            if outer:
                orings = assemble(outer)
                rings = [[proj(p) for p in r] for r in orings]
                holes = [[proj(p) for p in r] for r in assemble(inner)]
                ways.append((tags, rings, holes, orings))

    def closed(pts):
        return len(pts) > 2 and abs(pts[0][0] - pts[-1][0]) < 1e-6 and abs(pts[0][1] - pts[-1][1]) < 1e-6

    def fill(rings, val, holes=(), aux=0):
        mask = Image.new("1", (size, size), 0)
        md = ImageDraw.Draw(mask)
        for r in rings:
            if len(r) > 2:
                md.polygon(r, fill=1)
        for r in holes:
            if len(r) > 2:
                md.polygon(r, fill=0)
        cls.paste(val, mask=mask)
        aux_img.paste(aux, mask=mask)

    if coast:
        water = coast_water_mask(coast, size)
        if water is not None:
            cls = Image.fromarray(np.where(water, WATER, GRASS).astype(np.uint8))
            d = ImageDraw.Draw(cls)

    def area_class(tags):
        lu = tags.get("landuse")
        nat = tags.get("natural")
        lei = tags.get("leisure")
        am = tags.get("amenity")
        if tags.get("place") == "island":
            return 0, GRASS, 0
        if tags.get("man_made") == "bridge" or tags.get("bridge") not in (None, "no"):
            return None           # a bridge's outline: the water (or street) goes on underneath
        if lei == "swimming_pool" and tags.get("indoor") != "yes" and tags.get("location") != "roof":
            return 6, POOL, 0
        if nat == "water" or lu in ("reservoir", "basin") or tags.get("waterway") in ("riverbank", "dock"):
            return 5, WATER, 0
        if am == "fountain":
            return 6, POOL, 0
        if tags.get("man_made") in ("pier", "breakwater", "groyne"):
            return 6, PIER, 0
        if am == "parking" and tags.get("parking", "surface") == "surface":
            return 3, PARKING, 0
        if lei == "pitch":
            return 4, PITCH, SPORT.get(tags.get("sport", "").split(";")[0], 1)
        if lei == "track":
            return 3, PITCH, 5
        if lu == "cemetery" or am == "grave_yard":
            return 2, CEMETERY, 0
        if nat in ("beach", "sand"):
            # aux 1 = nobody sunbathes here: dunes, golf bunkers, stony or closed beaches
            quiet = nat == "sand" or tags.get("access") in ("no", "private") or \
                tags.get("surface") in ("gravel", "stone", "stones", "pebbles", "pebblestone", "shingle",
                                        "rock", "rocks", "cobblestone", "sett", "mud")
            return 3, BEACH, int(quiet)
        if nat == "wetland":
            # open wet ground with reeds, or wooded swamp
            return 2, FOREST, WOOD_SWAMP if tags.get("wetland") in ("swamp", "mangrove") else WOOD_MARSH
        if nat in ("wood", "scrub", "heath") or lu == "forest":
            return 2, FOREST, wood_kind(tags)
        if lu in ("meadow", "animal_keeping") or lu == "farmland" and \
                (tags.get("farmland") == "pasture" or tags.get("animal")):
            return 2, FARM, PASTURE          # (back to plain grass below if it isn't farm country)
        if lei in ("park", "garden", "golf_course", "playground", "nature_reserve", "stadium") or \
                lu in ("grass", "recreation_ground", "village_green", "allotments") or \
                nat == "grassland":
            return 2, PARK, 0
        if lu in ("farmland", "orchard", "vineyard", "paddy"):
            crop = tags.get("crop", "")
            return 1, FARM, (RICE if lu == "paddy" or "rice" in crop else
                             VINES if lu == "vineyard" or "grape" in crop else
                             ORCHARD if lu == "orchard" else 0 if crop else CROP_UNKNOWN)
        if lu == "residential":
            return 1, LU_RES, 0
        if lu in ("commercial", "retail"):
            return 1, LU_COM, 0
        if lu == "construction":
            return 1, CONSTRUCTION, 0
        if lu in ("industrial", "railway", "port", "brownfield", "landfill", "quarry"):
            return 1, LU_IND, 0
        if tags.get("area:highway") or tags.get("place") == "square" or \
                (tags.get("highway") == "pedestrian" and tags.get("area") == "yes"):
            return 4, PLAZA, 0
        return None

    areas = []
    for tags, rings, holes, _g in ways:
        if "building" in tags or "building:part" in tags:
            continue
        if tags.get("place") == "island" or (rings and (len(rings) > 1 or holes or closed(rings[0]))):
            ac = area_class(tags)
            if ac:
                areas.append((ac[0], ac[1], rings, holes, ac[2]))
    for _, val, rings, holes, aux in sorted(areas, key=lambda a: a[0]):
        fill(rings, val, holes, aux)

    # sports grounds: each one's real rectangle, so the markings can follow it
    fields = []
    for tags, rings, holes, _g in ways:
        lei = tags.get("leisure")
        if lei not in ("pitch", "track") or "building" in tags or len(rings) != 1 or not closed(rings[0]):
            continue
        kind = tags.get("sport", "").split(";")[0]
        sport = 5 if lei == "track" else 6 if kind == "equestrian" else \
            SPORT.get(kind, 1 if kind in ("", "multi;soccer") else 0)
        outline = [(x / SS, y / SS) for x, y in rings[0]]
        r = field_rect(outline, 0.6 if sport == 4 else 0.8)
        if r and 0 <= r[0] < GRID and 0 <= r[1] < GRID:
            fields.append(r + [sport, home_plate(r, outline) if sport == 4 else -1])

    for tags, rings, _h, _g in ways:
        ww = tags.get("waterway")
        if ww in ("river", "canal") and not closed(rings[0]):
            width = (30 if ww == "river" else 12) * px_per_m
            for r in rings:
                d.line(r, fill=WATER, width=max(2, int(width)))
        if tags.get("man_made") in ("pier", "breakwater", "groyne") and not closed(rings[0]):
            for r in rings:
                d.line(r, fill=PIER, width=max(2, int(6 * px_per_m)))
        if tags.get("highway") == "pedestrian" and tags.get("area") != "yes":
            for r in rings:
                d.line(r, fill=PLAZA, width=3)

    # ---------------------------------------------------------- buildings
    buildings = [None]   # index 0 = no building
    bld = Image.new("L", (size, size), 0)
    db = ImageDraw.Draw(bld)
    bid = Image.new("I", (size, size), 0)
    dbi = ImageDraw.Draw(bid)
    bld_code = {"r": 1, "c": 2, "i": 3, "v": 4, "u": 5}

    def levels(tags):
        h = parse_num(tags.get("height"))
        if h:
            return h / 3.2
        lv = parse_num(tags.get("building:levels"))
        if lv:
            return lv + (0.5 if tags.get("roof:shape") not in (None, "flat") else 0)
        b = tags.get("building")
        if b in ("house", "detached", "bungalow", "garage", "garages", "shed", "hut", "semidetached_house"):
            return 1.6
        return 0  # unknown; renderer picks something from zone

    def kind_of(tags):
        b = tags.get("building") or tags.get("building:part")
        rel = tags.get("religion")
        pow_ = tags.get("amenity") == "place_of_worship"
        if b in ("church", "cathedral", "chapel", "basilica") or (pow_ and rel == "christian"):
            return "church"
        if b == "mosque" or (pow_ and rel == "muslim"):
            return "mosque"
        if b in ("temple", "shrine", "synagogue") or pow_:
            return "temple"
        if b in ("stadium", "grandstand") or tags.get("leisure") == "stadium":
            return "stadium"
        if b == "hospital" or tags.get("amenity") == "hospital":
            return "hospital"
        if b == "train_station" or tags.get("railway") == "station":
            return "station"
        if b in ("greenhouse", "glasshouse"):
            return "greenhouse"
        if b == "parking" or tags.get("amenity") == "parking":
            return "garage"
        return None

    retail_land = [[(min(p[0] for p in r), min(p[1] for p in r), max(p[0] for p in r), max(p[1] for p in r)), r]
                   for t, rings, _h, _g in ways if t.get("landuse") == "retail" for r in rings if len(r) > 2]

    def on_retail_land(rings):
        pts = [p for r in rings for p in r]
        if not pts:
            return False
        x, y = sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        for (x0, y0, x1, y1), r in retail_land:
            if x0 <= x <= x1 and y0 <= y <= y1:
                inside = False
                for (ax, ay), (bx, by) in zip(r, r[1:] + r[:1]):
                    if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                        inside = not inside
                if inside:
                    return True
        return False

    def shop_of(tags, rings):
        """How many customers a building draws for its size: 2 groceries, warehouse clubs,
        malls and the like, 1 other shops, 0 not a shop."""
        b, shop = tags.get("building"), tags.get("shop")
        if shop in BUSY_SHOPS or b in ("supermarket", "mall"):
            return 2
        if shop not in (None, "no", "vacant") or b == "retail":
            return 1
        return int(b in ("yes", "commercial") and not tags.get("amenity") and not tags.get("office")
                   and not tags.get("tourism") and on_retail_land(rings))

    def add_building(tags, rings, holes, is_part):
        b = tags.get("building")
        z = None
        if not is_part:
            if not b or tags.get("location") == "underground" or b in ("roof", "no"):
                return
            if b in RES_TAGS:
                z = "r"
            elif b in COM_TAGS:
                z = "c"
            elif b in IND_TAGS:
                z = "i"
            elif b in CIVIC_TAGS or tags.get("amenity") in CIVIC_TAGS or \
                    tags.get("amenity") == "place_of_worship":
                z = "v"
            else:
                z = "u"
        elif tags.get("building:part") in ("roof", "no"):
            return
        rec = {
            "lv": round(levels(tags), 1),
            "kind": kind_of(tags),
            "wall": parse_color(tags.get("building:colour") or tags.get("colour")),
            "roof": parse_color(tags.get("roof:colour")),
            "shape": tags.get("roof:shape"),
            "part": is_part,
        }
        shop = 0 if is_part else shop_of(tags, rings)
        if shop:
            rec["shop"] = shop
        buildings.append(rec)
        idx = len(buildings) - 1
        if holes:       # courtyards and light wells stay open
            mask = Image.new("1", (size, size), 0)
            dm = ImageDraw.Draw(mask)
            for r in rings:
                if len(r) > 2:
                    dm.polygon(r, fill=1)
            for r in holes:
                if len(r) > 2:
                    dm.polygon(r, fill=0)
            if z:
                bld.paste(bld_code[z], mask=mask)
            bid.paste(idx, mask=mask)
            return
        for r in rings:
            if len(r) > 2:
                if z:
                    db.polygon(r, fill=bld_code[z])
                dbi.polygon(r, fill=idx)

    outlines = [(t, r, h) for t, r, h, _g in ways if t.get("building") and "building:part" not in t]
    parts = [(t, r, h) for t, r, h, _g in ways if "building:part" in t]
    # Monuments that aren't buildings to go into -- obelisks, columns, statues -- are drawn
    # as such; a round building under one big dome, mapped in many parts, as one rotunda
    def middle(rings):
        xs, ys = [q[0] for q in rings[0]], [q[1] for q in rings[0]]
        return (min(xs) + max(xs)) / 2 / SS, (min(ys) + max(ys)) / 2 / SS

    def within(q, rings):
        x, y, odd = q[0] * SS, q[1] * SS, False
        for r in rings:
            for (ax, ay), (bx, by) in zip(r, r[1:] + r[:1]):
                if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                    odd = not odd
        return odd
    monuments, gone, rotundas = [], [], []
    for tags, rings, holes in outlines + parts:
        if not rings or len(rings[0]) < 4:
            continue
        m2 = poly_area(rings) / px_per_m ** 2
        side, h = math.sqrt(m2), parse_num(tags.get("height")) or 0
        if tags.get("man_made") == "obelisk":
            what, h = "obelisk", h or 15
        elif tags.get("historic") not in ("monument", "memorial") or kind_of(tags) or \
                tags.get("tower:type") == "bell_tower":
            continue
        elif side <= 20 and h >= 3 * side:
            what = "column"
        elif m2 <= 80 and h <= 15:
            what, h = "statue", h or 6
        else:
            continue
        gone.append(rings)
        monuments.append([what, *(round(v, 2) for v in middle(rings)), h, round(side, 1)])
    for tags, rings, holes in outlines:
        m2 = poly_area(rings) / px_per_m ** 2
        if not 300 < m2 < 6000 or len(rings) != 1:
            continue
        r = rings[0]
        around = sum(math.dist(a, b) for a, b in zip(r, r[1:] + r[:1])) / px_per_m
        if 4 * math.pi * m2 / around ** 2 < 0.7:
            continue
        c = middle(rings)
        domes = [(t, pr) for t, pr, _h in parts
                 if t.get("roof:shape") == "dome" and pr and within(middle(pr), rings)]
        if any(t.get("building:material") == "glass" for t, _pr in domes):
            continue                                         # a glass bubble, not a hall
        for t, pr, _h in parts:
            share = poly_area(pr) / px_per_m ** 2 / m2
            h = parse_num(t.get("height")) or 0
            if t.get("roof:shape") == "dome" and 0.25 <= share <= 0.8 and 0 < h < 70 and pr and \
                    math.dist(middle(pr), c) * 20 < 0.25 * math.sqrt(m2):
                rotundas.append((rings, [*(round(v, 2) for v in middle(pr)),
                                         round(math.sqrt(m2 / math.pi) / 20, 2), round(math.sqrt(share), 2), h]))
                break
    round_of = {id(r): rec for r, rec in rotundas}
    skip = gone + [r for r, _ in rotundas]
    outlines = [o for o in outlines if not any(o[1] is g for g in gone)]
    parts = [o for o in parts if o[1] and o[1][0] and not any(o[1] is g or within(middle(o[1]), g) for g in skip)]
    # big first so small buildings (and parts) inside larger ones stay visible
    for tags, rings, holes in sorted(outlines, key=lambda a: -poly_area(a[1])):
        add_building(tags, rings, holes, False)
        if id(rings) in round_of:
            buildings[-1].update(rotunda=round_of[id(rings)], lv=round(round_of[id(rings)][4] / 3.2, 1))
    for tags, rings, holes in sorted(parts, key=lambda a: -poly_area(a[1])):
        add_building(tags, rings, holes, True)

    # ---------------------------------------------------------- downsample
    def blocks(img):
        a = np.array(img).reshape(GRID, SS, GRID, SS)
        return a.transpose(0, 2, 1, 3).reshape(GRID, GRID, SS * SS)

    # fine water outline (5 m): the renderer draws shorelines along it
    wet_hr = np.array(cls) == WATER
    cls_b = blocks(cls)
    aux_b = blocks(aux_img)
    bld_b = blocks(bld)
    bid_b = blocks(bid)

    grid = np.zeros((GRID, GRID), np.uint8)
    aux = np.zeros((GRID, GRID), np.uint16)
    bids = np.zeros((GRID, GRID), np.int32)
    cover = np.zeros((GRID, GRID), np.float32)     # building share of each tile
    for y in range(GRID):
        for x in range(GRID):
            c = np.bincount(cls_b[y, x], minlength=32)
            base = int(c.argmax())
            if c[WATER] >= 8:
                base = WATER
            t = base
            if base in (PITCH, FARM, BEACH):
                aux[y, x] = np.bincount(aux_b[y, x]).argmax()
            elif base == FOREST:            # (the kind of wood, among the wood here only)
                sub = aux_b[y, x][cls_b[y, x] == FOREST]
                aux[y, x] = np.bincount(sub).argmax() if sub.size else 0
            bc = np.bincount(bld_b[y, x], minlength=6)
            cover[y, x] = bc[1:].sum() / (SS * SS)
            ids = bid_b[y, x][bid_b[y, x] > 0]
            if bc[1:].sum() >= 6 and base not in (WATER, POOL) and len(ids):
                z = int(bc[1:].argmax()) + 1
                if z == 5:   # untyped building: take zoning from landuse
                    z = {LU_RES: 1, LU_COM: 2, LU_IND: 3}.get(base, 0)
                    if z == 0:
                        z = 1 if bc[1:].sum() < 10 else 2
                t = {1: RES, 2: COM, 3: IND, 4: CIVIC}[z]
                vals, counts = np.unique(ids, return_counts=True)
                bids[y, x] = vals[counts.argmax()]
            grid[y, x] = t

    # ---------------------------------------------------------- roads & rail
    road_tiles = {}
    road_lines = []
    road_meta = []      # per road line: [oneway 0/1, lanes 0 = unknown]
    rail_lines = []
    RAILS = ("rail", "light_rail", "subway", "tram", "narrow_gauge")

    def road_class(tags):
        hw = tags.get("highway")
        if tags.get("area") == "yes":
            return None
        if hw in ROAD_CLASS:
            return ROAD_CLASS[hw]
        if hw == "service" and tags.get("service") == "alley":
            return 1          # narrow city alleys (Tokyo is full of them)
        return None

    def underground(tags):
        return tags.get("tunnel") in ("yes", "building_passage") or tags.get("layer", "0").startswith("-")

    def rail_under(tags):
        """Really underground.  Tracks merely covered by a road, deck or station
        (covered=yes, no negative layer) are ordinary tracks with things on top."""
        return tags.get("tunnel") == "yes" and not rail_covered(tags)

    def rail_covered(tags):
        return tags.get("covered") == "yes" and not tags.get("layer", "0").startswith("-")

    def bridge_layer(tags):
        """0 = on the ground, 1+ = on a bridge (OSM layer, at least 1)."""
        if tags.get("bridge") in (None, "no"):
            return 0
        try:
            return max(1, int(float(tags.get("layer", "1"))))
        except ValueError:
            return 1
    rail_tram = []                       # parallel to rail_lines: 1 for trams and light rail
    road_layer, rail_layer = [], []      # parallel to road_lines / rail_lines

    # where do visible lines end?  at a tunnel (draw a portal), or nowhere (rail: buffer stop)
    pkey = lambda p: (round(p["lat"], 7), round(p["lon"], 7))
    vis_cnt = {"road": {}, "rail": {}}
    tun_pts = {"road": set(), "rail": set()}
    for tags, rings, _h, geoms in ways:
        if road_class(tags):
            k, under = "road", underground(tags)
        elif tags.get("railway") in RAILS and "highway" not in tags:
            k, under = "rail", rail_under(tags)
        else:
            continue
        for g in geoms:
            for p in g:
                if under:
                    tun_pts[k].add(pkey(p))
                else:
                    vis_cnt[k][pkey(p)] = vis_cnt[k].get(pkey(p), 0) + 1
    # a street that dips under a bridge or through a building for a few meters is no
    # tunnel: keep it an ordinary street (cars are hidden while they're underneath)
    ground = []
    for tags, rings, _h, geoms in ways:
        if road_class(tags):
            low = not underground(tags)
        else:
            low = tags.get("railway") in RAILS and "highway" not in tags and not rail_under(tags)
        if low and not bridge_layer(tags):
            ground += [(tproj(a), tproj(b)) for g in geoms for a, b in zip(g, g[1:])]

    def crosses_ground(pts):
        side = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        for a, b in zip(pts, pts[1:]):
            for c, d in ground:
                if max(c[0], d[0]) < min(a[0], b[0]) or min(c[0], d[0]) > max(a[0], b[0]) or \
                        max(c[1], d[1]) < min(a[1], b[1]) or min(c[1], d[1]) > max(a[1], b[1]):
                    continue
                if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
                    return True
        return False
    underpass = set()
    for i, (tags, rings, _h, geoms) in enumerate(ways):
        if not road_class(tags) or not underground(tags) or len(geoms) != 1 or len(geoms[0]) < 2:
            continue
        g = geoms[0]
        pts = [tproj(p) for p in g]
        if sum(math.dist(a, b) for a, b in zip(pts, pts[1:])) < 1.6 and \
                all(vis_cnt["road"].get(pkey(e)) for e in (g[0], g[-1])) and not crosses_ground(pts):
            underpass.add(i)
    for i in underpass:
        for p in ways[i][3][0]:
            vis_cnt["road"][pkey(p)] = vis_cnt["road"].get(pkey(p), 0) + 1
    portals, buffers = [], []

    def line_ends(k, g, rc):
        if len(g) < 2:
            return
        for end, nb in ((g[0], g[1]), (g[-1], g[-2])):
            if vis_cnt[k].get(pkey(end), 0) != 1:
                continue            # joins another visible line
            (ex, ey), (bx, by) = tproj(end), tproj(nb)
            if not (0.5 < ex < GRID - 0.5 and 0.5 < ey < GRID - 0.5):
                continue            # runs off the map
            L = math.hypot(ex - bx, ey - by) or 1
            rec = [round(ex, 2), round(ey, 2), round((ex - bx) / L, 3), round((ey - by) / L, 3)]
            if pkey(end) in tun_pts[k]:
                portals.append(rec + [k, rc])
            elif k == "rail":
                buffers.append(rec)

    covered = set()        # tiles where something stands over the tracks (or a lane)
    for wi, (tags, rings, _h, geoms) in enumerate(ways):
        hw = tags.get("highway")
        rc = road_class(tags)
        if not rc or underground(tags) and wi not in underpass:
            continue
        cov = tags.get("covered") == "yes" or wi in underpass     # a lane under a building: keep the building
        for g in geoms:
            line_ends("road", g, rc)
        br = tags.get("bridge") not in (None, "no")
        oneway = int(tags.get("oneway") in ("yes", "1", "true", "-1") or
                     tags.get("junction") in ("roundabout", "circular") or
                     (hw in ("motorway", "motorway_link") and tags.get("oneway") != "no"))
        try:
            lanes = max(0, min(8, int(float(tags.get("lanes", "0").split(";")[0]))))
        except ValueError:
            lanes = 0
        for g in geoms:
            pts = [tproj(p) for p in g]
            if tags.get("oneway") == "-1":
                pts = pts[::-1]                 # one-way against the way it was drawn
            if len(pts) > 1:
                road_lines.append([rc, [[round(a, 2), round(b, 2)] for a, b in pts]])
                road_meta.append([oneway, lanes])
                road_layer.append(bridge_layer(tags))
            for t in line_tiles(pts):
                if cov and bids[int(t[1]), int(t[0])]:
                    covered.add((int(t[0]), int(t[1])))
                    continue
                old = road_tiles.get(t, (0, False))
                road_tiles[t] = (max(old[0], rc), old[1] or br)
    for (x, y), (rc, br) in road_tiles.items():
        base = grid[y, x]
        bridge = br and base in (WATER, POOL, PIER)   # only real bridges over water are raised
        bridge = bridge or base == PIER        # a road out along a pier or ferry slip: a deck on piles
        if base in (WATER, POOL) and not bridge:
            continue      # quay street skimming the water: keep the water tile
        grid[y, x] = ROAD
        aux[y, x] = rc | (BRIDGE_FLAG if bridge else 0)
        bids[y, x] = 0
    for tags, rings, _h, geoms in ways:
        if tags.get("railway") not in RAILS or "highway" in tags or rail_under(tags):
            continue
        cov = rail_covered(tags)
        br = tags.get("bridge") not in (None, "no")
        for g in geoms:
            line_ends("rail", g, 0)
            pts = [tproj(p) for p in g]
            if len(pts) > 1:
                rail_lines.append([[round(a, 2), round(b, 2)] for a, b in pts])
                rail_layer.append(bridge_layer(tags))
                rail_tram.append(int(tags.get("railway") in ("tram", "light_rail")))
            for (x, y) in line_tiles(pts):
                if cov and (grid[y, x] == ROAD or bids[y, x]):
                    covered.add((int(x), int(y)))
                    continue      # keep the road / station above the tracks
                if grid[y, x] == ROAD:
                    continue      # railroad crossing: keep the road
                base = grid[y, x]
                if base in (WATER, POOL) and not br:
                    continue
                grid[y, x] = RAIL
                over_water = base in (WATER, POOL, PIER) or (base == RAIL and aux[y, x] & BRIDGE_FLAG)
                aux[y, x] = BRIDGE_FLAG if (br and over_water) else 0     # (the next track keeps it)
                bids[y, x] = 0

    # tunnel mouths clear of what crosses above them, and level with their neighbors:
    # shorten the way in, back along its line (never past a junction)
    half = {1: 0.24, 2: 0.32, 3: 0.44}
    vis_xy = {}
    for k in vis_cnt:
        for (la, lo), c in vis_cnt[k].items():
            q = tproj({"lat": la, "lon": lo})
            vis_xy[(k, round(q[0], 2), round(q[1], 2))] = c
    ends = {}
    for k, ls in (("road", [pts for _rc, pts in road_lines]), ("rail", rail_lines)):
        for pts in ls:
            for at in (0, -1):
                ends[(k, *pts[at])] = (pts, at)

    def shorten(rec, by):
        """Take up to `by` tiles off the line into mouth rec; the length taken."""
        hit = ends.get((rec[4], rec[0], rec[1]))
        if not hit:
            return 0.0
        pts, at = hit
        line = pts if at == -1 else pts[::-1]
        room = 0.0                              # as far back as the last junction, less a bit
        for a, b in zip(line[-2::-1], line[:0:-1]):
            room += math.dist(a, b)
            if vis_xy.get((rec[4], *a), 0) > 1:
                break
        by = left = min(by, room - 0.6)
        if by < 0.05:
            return 0.0
        while math.dist(line[-1], line[-2]) <= left and len(line) > 2:
            left -= math.dist(line[-1], line[-2])
            line = line[:-1]
        a, b = line[-2], line[-1]
        L = math.dist(a, b) or 1e-6
        f = max(0.0, 1 - left / L)
        end = [round(a[0] + (b[0] - a[0]) * f, 2), round(a[1] + (b[1] - a[1]) * f, 2)]
        if end == a:
            return 0.0
        line = line[:-1] + [end]
        pts[:] = line if at == -1 else line[::-1]
        ends[(rec[4], *end)] = (pts, at)
        L = math.dist(a, end)
        rec[:4] = [end[0], end[1], round((end[0] - a[0]) / L, 3), round((end[1] - a[1]) / L, 3)]
        return by
    over = [(a, b, half[rc]) for rc, pts in road_lines for a, b in zip(pts, pts[1:])] + \
           [(a, b, 0.2) for pts in rail_lines for a, b in zip(pts, pts[1:])]

    def seg_gap(q, a, b):
        vx, vy = b[0] - a[0], b[1] - a[1]
        t = ((q[0] - a[0]) * vx + (q[1] - a[1]) * vy) / (vx * vx + vy * vy or 1e-9)
        t = min(1.0, max(0.0, t))
        return math.hypot(q[0] - a[0] - t * vx, q[1] - a[1] - t * vy)

    def blocked(rec):
        q, own = rec[:2], ends.get((rec[4], rec[0], rec[1]))
        own = {tuple(v) for v in own[0]} if own else set()
        for a, b, w in over:
            if abs(a[0] - q[0]) > 6 and abs(b[0] - q[0]) > 6 or tuple(a) in own or tuple(b) in own:
                continue
            L = math.dist(a, b)
            if L > 1e-6 and abs((b[0] - a[0]) * rec[2] + (b[1] - a[1]) * rec[3]) / L < 0.93 and \
                    seg_gap(q, a, b) < w + 0.12:
                return True
        return False
    for rec in portals:
        if rec[4] != "road":
            continue
        cut = 0.0
        while cut < 1.8 and blocked(rec):
            if not shorten(rec, 0.2):
                break
            cut += 0.2
    for _ in range(3):
        for r in portals:
            for o in portals:
                if o is r or r[4] != o[4] or r[2] * o[2] + r[3] * o[3] < 0.9:
                    continue
                along = (r[0] - o[0]) * o[2] + (r[1] - o[1]) * o[3]
                across = abs(-(r[0] - o[0]) * o[3] + (r[1] - o[1]) * o[2])
                both = half[r[5]] + half[o[5]] if r[4] == "road" else 0.4
                if 0.1 < along < 3 and across < both + 0.3:
                    shorten(r, along)            # r reaches further in than its neighbor

    # the lesser ways, drawn but never driven: [kind, points], kind 0 footpath or
    # steps, 1 farm or forest track, 2 service lane (+4: on a bridge)
    path_lines = []
    for tags, rings, _h, geoms in ways:
        hw = tags.get("highway")
        if hw not in ("footway", "path", "steps", "cycleway", "bridleway", "track", "service") or \
                tags.get("area") == "yes" or tags.get("indoor") == "yes" or underground(tags) or \
                tags.get("covered") == "yes" or tags.get("footway") in ("sidewalk", "crossing") or \
                tags.get("cycleway") in ("lane", "crossing") or \
                tags.get("service") in ("alley", "parking_aisle", "drive-through"):
            continue
        kind = 1 if hw == "track" else 2 if hw == "service" else 0
        if tags.get("bridge") not in (None, "no"):
            kind += 4
        for g in geoms:
            pts = [tproj(p) for p in g]
            if len(pts) > 1:
                path_lines.append([kind, [[round(a, 2), round(b, 2)] for a, b in pts]])

    # pedestrian streets: carve a paved walkway through (like roads, but no cars),
    # so streets visibly continue into pedestrian zones
    for tags, rings, _h, geoms in ways:
        if tags.get("highway") != "pedestrian" or tags.get("area") == "yes" or underground(tags):
            continue
        for g in geoms:
            for (x, y) in line_tiles([tproj(p) for p in g]):
                if grid[y, x] in (ROAD, RAIL, WATER, POOL, PIER):
                    continue
                if bids[y, x] and cover[y, x] >= PED_CARVE:
                    continue      # mostly building: the alley is too narrow to show at 20 m
                grid[y, x] = PLAZA
                aux[y, x] = 0
                bids[y, x] = 0

    add_missing_homes(ways, grid, bids, cover, buildings, line_tiles, tproj)
    settlements = []
    for tags, el in nodes:
        kind = tags.get("place")
        if kind in PLACE_REACH:
            gx, gy = tproj(el)
            pop = parse_num(tags.get("population"))
            reach = PLACE_REACH[kind]
            if pop and kind in ("city", "town", "village", "hamlet"):
                reach = max(reach * 0.5, min(4000, 5.6 * math.sqrt(pop)))   # ~100 m2 of town a head
            settlements.append((gx, gy, reach / TILE_M, kind, tags.get("name", "")))
    add_settlements(settlements, grid, aux, bids, cover, buildings)

    moor_platforms(grid, aux, wet_hr, path_lines)

    # ---------------------------------------------------------- objects
    objects = []
    # big stretches of land the map says nothing about: fields where there is
    # mapped farmland about, otherwise rough meadow with clumps of trees
    dry = dryness(climate, lat)
    guess = RICE if rice_country(climate, lat, (w + e) / 2) else ROWS
    rural = dry < 2 and any(tags.get("landuse") in ("farmland", "farmyard") for tags, _r, _h, _g in ways)
    # meadows are grazed where there are farms about (or the map says so) and they
    # are big enough; a meadow in a city park is just grass
    grazed = rural or any(tags.get("meadow") == "pasture" or tags.get("farmland") == "pasture"
                          for tags, _r, _h, _g in ways)
    meadow = {(int(x), int(y)) for y, x in np.argwhere((grid == FARM) & (aux == PASTURE))}
    while meadow:
        body, stack = [], [meadow.pop()]
        while stack:
            x, y = stack.pop()
            body.append((x, y))
            for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if q in meadow:
                    meadow.remove(q)
                    stack.append(q)
        if not grazed or len(body) < 20:
            for x, y in body:
                grid[y, x], aux[y, x] = PARK, 0
    blank = grid == GRASS
    core = blank.copy()
    for ay, ax in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        core &= np.roll(blank, (ay, ax), (0, 1))
    todo = {(int(x), int(y)) for y, x in np.argwhere(core)}
    wild = random.Random(len(ways))
    while todo:
        body, stack = [], [todo.pop()]
        while stack:
            x, y = stack.pop()
            body.append((x, y))
            for q in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                if q in todo:
                    todo.remove(q)
                    stack.append(q)
        if len(body) < 80:
            continue
        for x, y in sorted(body):
            if rural:
                grid[y, x] = FARM
                aux[y, x] = CROP_UNKNOWN
            elif not dry and wild.random() < 0.03:
                for _ in range(wild.randint(2, 6)):
                    gx, gy = x + wild.gauss(0.5, 0.7), y + wild.gauss(0.5, 0.7)
                    if 0 <= gx < GRID and 0 <= gy < GRID and grid[int(gy), int(gx)] == GRASS:
                        objects.append(["tree", round(gx, 2), round(gy, 2), 0])
    # fields are split into parcels (aux = parcel number), some with a line of trees between
    def parcel(x, y):
        row = y // 13
        return 1 + ((x + row * 7) // 17 * 31 + row * 57) % 250
    for y in range(GRID):
        for x in range(GRID):
            if grid[y, x] != FARM:
                continue
            a = parcel(x, y)
            kind = int(aux[y, x]) if aux[y, x] <= PASTURE else 0
            if kind == CROP_UNKNOWN:         # unlabelled: some parcels are grazed, more where it's dry
                graze = 0 if guess == RICE or dry == 2 else 0.45 if dry else 0.3
                kind = PASTURE if random.Random(a * 31 + len(ways)).random() < graze else guess
            aux[y, x] = kind * 256 + a
            if kind == ORCHARD:
                for k in (0.25, 0.75):
                    objects.append(["tree", round(x + k, 2), y + 0.5, 0])
            for qx, qy in ((x + 1, y), (x, y + 1)):
                if qx < GRID and qy < GRID and grid[qy, qx] == FARM and parcel(qx, qy) != a \
                        and kind in (ROWS, PASTURE) and not dry and (a + parcel(qx, qy)) % 2 == 0:
                    for k in (0.2, 0.7):
                        if wild.random() < 0.7:
                            gx, gy = (qx, y + k) if qx > x else (x + k, qy)
                            objects.append(["tree", round(gx - 0.05, 2), round(gy - 0.05, 2), 0])
    defaults = {"mast": 40, "lighthouse": 20, "crane": 45, "chimney": 50, "water_tower": 25}

    def inside(gx, gy):
        return 0 <= gx < GRID and 0 <= gy < GRID

    objects += [m for m in monuments if inside(m[1], m[2])]
    for tags, el in nodes:
        gx, gy = tproj(el)
        if not inside(gx, gy):
            continue
        mm = tags.get("man_made")
        h = parse_num(tags.get("height"))
        if tags.get("natural") == "tree":
            objects.append(["tree", round(gx, 2), round(gy, 2), 0])
        elif tags.get("amenity") == "fountain":
            objects.append(["fountain", round(gx, 2), round(gy, 2), 0])
        elif mm in ("tower", "mast"):
            if tags.get("tower:type") in (None, "communication", "observation", "radio", "television"):
                objects.append(["mast", round(gx, 2), round(gy, 2), h or defaults["mast"]])
        elif mm in defaults:
            objects.append([mm, round(gx, 2), round(gy, 2), h or defaults[mm]])
    for tags, rings, _h, geoms in ways:
        if tags.get("amenity") == "fountain" and rings:      # mapped by outline: jet in the middle
            pts = [tproj(p) for p in geoms[0]]
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            gx, gy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
            if inside(gx, gy) and grid[int(gy), int(gx)] not in (RES, COM, IND, CIVIC) and \
                    not any(o[0] == "fountain" and math.hypot(o[1] - gx, o[2] - gy) < 0.7 for o in objects):
                pool = grid[int(gy), int(gx)] == POOL
                across = max(1, round(math.hypot(max(xs) - min(xs), max(ys) - min(ys)))) if pool else 0
                objects.append(["fountain", round(gx, 2), round(gy, 2), across])
        mm = tags.get("man_made")
        if any(rings is g for g in gone):
            continue                                         # (already there as a monument)
        if mm in defaults or mm == "tower":
            if mm == "tower" and tags.get("tower:type") not in (None, "communication", "observation",
                                                                 "radio", "television"):
                continue
            pts = [tproj(p) for p in geoms[0]]
            gx = sum(p[0] for p in pts) / len(pts)
            gy = sum(p[1] for p in pts) / len(pts)
            if inside(gx, gy):
                kind = "mast" if mm == "tower" else mm
                objects.append([kind, round(gx, 2), round(gy, 2),
                                parse_num(tags.get("height")) or defaults[kind]])
        if tags.get("natural") == "tree_row":
            for g in geoms:
                pts = [tproj(p) for p in g]
                for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                    L = math.hypot(x1 - x0, y1 - y0)
                    for i in range(int(L / 0.45) + 1):
                        t = i * 0.45 / (L or 1)
                        gx, gy = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
                        if inside(gx, gy):
                            objects.append(["tree", round(gx, 2), round(gy, 2), 0])
    # a fountain mapped at the curb can fall inside the drawn street: out onto the
    # sidewalk beside it, or gone if there is no room there
    road_w = {1: 0.24, 2: 0.32, 3: 0.44}
    by_tile = {}
    for rc, pts in road_lines:
        for a, b in zip(pts, pts[1:]):
            for tx in range(int(min(a[0], b[0])) - 1, int(max(a[0], b[0])) + 2):
                for ty in range(int(min(a[1], b[1])) - 1, int(max(a[1], b[1])) + 2):
                    by_tile.setdefault((tx, ty), []).append((a, b, road_w[rc]))

    def nearest_road(gx, gy):
        best = None
        for a, b, w in by_tile.get((int(gx), int(gy)), ()):
            vx, vy = b[0] - a[0], b[1] - a[1]
            L2 = vx * vx + vy * vy or 1e-9
            t = max(0.0, min(1.0, ((gx - a[0]) * vx + (gy - a[1]) * vy) / L2))
            px, py = a[0] + vx * t, a[1] + vy * t
            d = math.hypot(gx - px, gy - py)
            if best is None or d - w < best[0]:
                best = (d - w, px, py, d, w, vx, vy)
        return best
    keep = []
    for o in objects:
        if o[0] == "fountain" and not o[3]:
            hit = nearest_road(o[1], o[2])
            if hit and hit[0] < 0.12:
                _, px, py, d, w, vx, vy = hit
                if d > 1e-3:
                    nx, ny = (o[1] - px) / d, (o[2] - py) / d
                else:
                    L = math.hypot(vx, vy) or 1
                    nx, ny = -vy / L, vx / L
                gx, gy = px + nx * (w + 0.32), py + ny * (w + 0.32)
                again = nearest_road(gx, gy) if inside(gx, gy) else None
                if not inside(gx, gy) or grid[int(gy), int(gx)] in (RES, COM, IND, CIVIC, WATER) or \
                        again and again[0] < 0.28:
                    continue                    # no room beside the street
                o = ["fountain", round(gx, 2), round(gy, 2), 0]
        keep.append(o)
    objects[:] = keep
    # construction sites get a crane
    seen_cons = set()
    for y in range(GRID):
        for x in range(GRID):
            if grid[y, x] == CONSTRUCTION and (x // 10, y // 10) not in seen_cons:
                seen_cons.add((x // 10, y // 10))
                objects.append(["crane", x + 0.5, y + 0.5, 40])

    ferries = []
    for tags, rings, _h, geoms in ways:
        if tags.get("route") == "ferry":
            for g in geoms:
                pts = [[round(a, 2), round(b, 2)] for a, b in (tproj(p) for p in g)]
                if len(pts) > 1:
                    ferries.append(pts)

    # renumber building ids compactly
    used = sorted(set(int(v) for v in np.unique(bids)) - {0})
    lut = np.zeros(len(buildings) + 1, np.int32)
    for i, old in enumerate(used):
        lut[old] = i + 1
    new_bids = lut[bids]
    blist = [None] + [buildings[old] for old in used]
    heights = np.zeros((GRID, GRID), np.uint8)
    for y in range(GRID):
        for x in range(GRID):
            b = new_bids[y, x]
            if b:
                heights[y, x] = int(min(255, round(blist[b]["lv"])))
    return {"tiles": grid, "aux": aux, "heights": heights, "bids": new_bids,
            "buildings": blist, "objects": objects, "ferries": ferries,
            "roads": road_lines, "road_meta": road_meta, "rails": rail_lines, "rail_tram": rail_tram, "paths": path_lines,
            "road_layer": road_layer, "rail_layer": rail_layer,
            "climate": dict(climate, dry=dry) if climate else None,
            "portals": portals, "covered": sorted(covered), "buffers": buffers, "fields": fields,
            "water_hr": base64.b64encode(np.packbits(wet_hr).tobytes()).decode(), "water_ss": SS}


# ------------------------------------------------------------ sanity check ---
METRICS = os.path.join(os.path.dirname(DATA_DIR), "metrics.json")
CHECK_LIMIT = 0.15      # flag changes bigger than this (relative)


def metrics(baked):
    tiles, bids = np.asarray(baked["tiles"]), np.asarray(baked["bids"])
    land = int(((tiles != WATER) & (tiles != POOL)).sum()) or 1
    portals = baked.get("portals", [])
    return {
        "buildings": len(baked["buildings"]) - 1,
        "building cover %": round(100 * float((bids > 0).sum()) / land, 1),
        "water %": round(100 * float((tiles == WATER).sum()) / tiles.size, 1),
        "road tiles": int((tiles == ROAD).sum()),
        "rail tiles": int((tiles == RAIL).sum()),
        "road tunnels": sum(1 for p in portals if p[4] == "road"),
        "rail tunnels": sum(1 for p in portals if p[4] == "rail"),
        "buffer stops": len(baked.get("buffers", [])),
        "objects": len(baked["objects"]),
    }


def check(name, baked):
    """Compare this bake with the last one and warn about big swings, so a
    baking bug (like paving over Venice) shows up straight away."""
    try:
        with open(METRICS) as f:
            store = json.load(f)
    except (OSError, ValueError):
        store = {}
    new, old = metrics(baked), store.get(name)
    warnings = []
    if old:
        for k, v in new.items():
            o = old.get(k)
            if o is None:
                continue
            small = 2 if "%" in k else 10          # ignore tiny absolute wobbles
            if abs(v - o) > small and abs(v - o) > CHECK_LIMIT * max(abs(o), 1):
                warnings.append(f"{k} {o} -> {v}")
    if warnings:
        print(f"    CHECK {name}: " + "; ".join(warnings), flush=True)
    store[name] = new
    with open(METRICS, "w") as f:
        json.dump(store, f, indent=1)
    return warnings


def check_report():
    """Print the stored metrics for every city."""
    try:
        with open(METRICS) as f:
            store = json.load(f)
    except (OSError, ValueError):
        print("no metrics yet: run --rebake first")
        return
    keys = list(next(iter(store.values())).keys())
    print(f"{'city':24s}" + "".join(f"{k[:12]:>13s}" for k in keys))
    for name, m in sorted(store.items()):
        print(f"{name[:24]:24s}" + "".join(f"{m.get(k, ''):>13}" for k in keys))


# ------------------------------------------------------------------- save ---
def save(fn, name, lat, lon, baked):
    check(name, baked)
    out = {"format": FORMAT, "name": name, "lat": lat, "lon": lon, "grid": GRID}
    for k, v in baked.items():
        out[k] = v.tolist() if hasattr(v, "tolist") else v
    with open(fn, "w") as f:
        json.dump(out, f, separators=(",", ":"))
    print(f"    saved {os.path.basename(fn)}: {len(baked['buildings']) - 1} buildings, "
          f"{len(baked['objects'])} objects, {len(baked['ferries'])} ferry routes", flush=True)


def city_file(name):
    return os.path.join(DATA_DIR, name.replace("/", "_").replace(" ", "_") + ".json")


def fetch_city(name, lat, lon, force=False):
    """Returns True if the network was used."""
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(RAW_DIR, exist_ok=True)
    fn = city_file(name)
    raw = os.path.join(RAW_DIR, os.path.basename(fn))
    if os.path.exists(fn) and not force:
        print(f"  cached: {name}")
        return False
    print(f"  fetching {name} ...", flush=True)
    half = GRID * TILE_M / 2
    for attempt in range(6):
        try:
            osm, bbox = overpass_query(lat, lon, half)
            break
        except Exception as ex:  # rate limit / timeout: back off
            wait = 30 * (attempt + 1)
            print(f"    error ({ex}); retrying in {wait}s", flush=True)
            time.sleep(wait)
    else:
        print(f"    giving up on {name}")
        return True
    print(f"    {len(osm.get('elements', []))} OSM elements; baking", flush=True)
    climate = fetch_climate(lat, lon)
    with open(raw, "w") as f:
        json.dump({"osm": osm, "bbox": bbox, "name": name, "lat": lat, "lon": lon,
                   "climate": climate, "rail_tunnels": True, "places": True}, f)
    save(fn, name, lat, lon, bake(osm, bbox, lat, climate))
    return True


def add_rail_tunnels():
    """Older raw caches were fetched without railway tunnels; fetch just those
    (a small query per city) and merge them into the cache."""
    for raw in sorted(os.listdir(RAW_DIR)):
        path = os.path.join(RAW_DIR, raw)
        with open(path) as f:
            r = json.load(f)
        if r.get("rail_tunnels"):
            continue
        s, w, n, e = r["bbox"]
        q = f"""[out:json][timeout:90];
way["railway"~"^(rail|light_rail|subway|tram|narrow_gauge)$"]["tunnel"="yes"]({s},{w},{n},{e});
out geom qt;"""
        for attempt in range(5):
            try:
                body = urllib.parse.urlencode({"data": q}).encode()
                req = urllib.request.Request(OVERPASS, data=body, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=120) as resp:
                    extra = json.load(resp).get("elements", [])
                break
            except Exception as ex:
                print(f"    {raw}: error ({ex}); retrying", flush=True)
                time.sleep(20 * (attempt + 1))
        else:
            print(f"    {raw}: giving up")
            continue
        have = {(el["type"], el["id"]) for el in r["osm"]["elements"]}
        new = [el for el in extra if (el["type"], el["id"]) not in have]
        r["osm"]["elements"] += new
        r["rail_tunnels"] = True
        with open(path, "w") as f:
            json.dump(r, f)
        print(f"  {raw}: +{len(new)} rail tunnel ways", flush=True)
        time.sleep(3)


def add_places():
    """Fetch town / village center points for raw caches made before they were part
    of the download; then --rebake."""
    for raw in sorted(os.listdir(RAW_DIR)):
        path = os.path.join(RAW_DIR, raw)
        with open(path) as f:
            r = json.load(f)
        if r.get("places"):
            continue
        q = f"""[out:json][timeout:60];
node["place"~"^({PLACE_KINDS})$"]({places_bbox(*r["bbox"])});
out qt;"""
        for attempt in range(5):
            try:
                body = urllib.parse.urlencode({"data": q}).encode()
                req = urllib.request.Request(OVERPASS, data=body, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=90) as resp:
                    extra = json.load(resp).get("elements", [])
                break
            except Exception as ex:
                print(f"    {raw}: error ({ex}); retrying", flush=True)
                time.sleep(20 * (attempt + 1))
        else:
            print(f"    {raw}: giving up")
            continue
        have = {(el["type"], el["id"]) for el in r["osm"]["elements"]}
        new = [el for el in extra if (el["type"], el["id"]) not in have]
        r["osm"]["elements"] += new
        r["places"] = True
        with open(path, "w") as f:
            json.dump(r, f)
        print(f"  {raw}: +{len(new)} places", flush=True)
        time.sleep(3)


def add_climate():
    """Fetch climate records for cities whose raw cache has none; then --rebake."""
    for raw in sorted(os.listdir(RAW_DIR)):
        path = os.path.join(RAW_DIR, raw)
        with open(path) as f:
            r = json.load(f)
        if r.get("climate"):
            continue
        s, w, n, e = r["bbox"]
        r["climate"] = fetch_climate((s + n) / 2, (w + e) / 2)
        with open(path, "w") as f:
            json.dump(r, f)
        print(f"  {raw}: {'ok' if r['climate'] else 'no climate data'}", flush=True)
        time.sleep(1)


def add_missing_homes(ways, grid, bids, cover, buildings, line_tiles, tproj):
    """Housing the map has streets for but no buildings yet (new estates, places nobody
    has traced): put homes along the streets and driveways of residential areas that have
    next to none.  Made up, but there is certainly something there; areas without any
    way in stay empty.  Blocks of flats where the map says apartments, else houses."""
    access, drives = set(), set()
    for tags, _r, _h, geoms in ways:
        if tags.get("highway") == "service" and tags.get("tunnel") in (None, "no"):
            for g in geoms:
                drives.update((int(x), int(y)) for x, y in line_tiles([tproj(p) for p in g]))
    access |= drives
    access |= {(int(x), int(y)) for y, x in np.argwhere((grid == PARKING) | (grid == ROAD))}
    built = np.isin(grid, (RES, COM, IND, CIVIC))
    near = ((1, 0), (-1, 0), (0, 1), (0, -1))
    size = grid.shape[0]
    for tags, rings, _h, _g in ways:
        if tags.get("landuse") != "residential" or "building" in tags or not rings:
            continue
        img = Image.new("L", (size * SS, size * SS), 0)
        dr = ImageDraw.Draw(img)
        for r in rings:
            if len(r) > 2:
                dr.polygon(r, fill=1)
        mask = np.array(img).reshape(size, SS, size, SS).mean((1, 3)) > 0.6
        total = int(mask.sum())
        if total < 12 or built[mask].sum() > 0.03 * total:
            continue
        ys, xs = np.nonzero(mask)
        around = built[max(0, ys.min() - 6):ys.max() + 7, max(0, xs.min() - 6):xs.max() + 7]
        if total < 40 and around.mean() > 0.3:
            continue                            # a gap in the middle of town: leave it be
        free = {(int(x), int(y)) for y, x in np.argwhere(mask & (grid == LU_RES))} - drives
        rng = random.Random(f"homes {tags.get('name')} {total} {len(free)}")
        flats = tags.get("residential") == "apartments" or "apartment" in tags.get("name", "").lower()
        wall = rng.choice(("#b4694e", "#d8c29a", "#c79a70", "#dcd2bc"))
        roof = rng.choice(("#7a4a38", "#5a4e48", "#8a4234"))

        def put(tiles, lv, shape, wall=None, roof=None):
            buildings.append({"lv": lv, "kind": None, "wall": parse_color(wall), "roof": parse_color(roof),
                              "shape": shape, "part": False, "guessed": True})
            for x, y in tiles:
                grid[y, x], bids[y, x], cover[y, x] = RES, len(buildings) - 1, 0.6
                built[y, x] = True
                free.discard((x, y))
                if flats:                       # lawn between the blocks
                    for dx in (-1, 0, 1):
                        for dy in (-1, 0, 1):
                            free.discard((x + dx, y + dy))
                else:
                    for dx, dy in near:
                        free.discard((x + dx, y + dy))

        for x, y in sorted(free, key=lambda t: (t[1] // 3, t[0], t[1])):
            if (x, y) not in free:
                continue
            if not flats:
                if any((x + dx, y + dy) in access for dx, dy in near) and rng.random() < 0.9:
                    put([(x, y)], 1.6, None)
                continue
            for w, h in rng.sample(((4, 2), (2, 4), (3, 2), (2, 3)), 4):
                tiles = [(x + i, y + j) for i in range(w) for j in range(h)]
                if all(t in free for t in tiles) and \
                        any((a + dx, b + dy) in access for a, b in tiles for dx, dy in near):
                    put(tiles, 3, "hipped", wall, roof)
                    break


def add_settlements(places, grid, aux, bids, cover, buildings):
    """Towns and villages whose streets are mapped but whose buildings mostly aren't
    (much of South America, Africa and Asia): line the streets near each settlement's
    center with made-up houses, thinning out towards its edge, and some shops on the
    main roads near the middle.  Only where next to nothing is mapped round about,
    so a well-mapped city is left exactly as the map has it."""
    if not places:
        return
    size = grid.shape[0]
    built = np.isin(grid, (RES, COM, IND, CIVIC))
    road = grid == ROAD
    rc = np.where(road, aux & 3, 0)
    # mapped buildings and streets in the 9 x 9 tiles round each tile
    pad = lambda a: np.pad(a.astype(np.int32), 4)
    def box(a):
        c = pad(a).cumsum(0).cumsum(1)
        c = np.pad(c, ((1, 0), (1, 0)))
        return c[9:, 9:] - c[:-9, 9:] - c[9:, :-9] + c[:-9, :-9]
    mapped = box(built)
    streets = box(road & (rc < 3))
    # and across the half kilometer around: a well-mapped town has plenty of
    # buildings for its streets (0.25-1 building tiles a street tile); one whose
    # buildings nobody has traced has next to none
    def wide(a, k=12):
        c = np.pad(np.pad(a.astype(np.int64), k).cumsum(0).cumsum(1), ((1, 0), (1, 0)))
        m = 2 * k + 1
        return c[m:, m:] - c[:-m, m:] - c[m:, :-m] + c[:-m, :-m]
    untraced = wide(built) < 0.1 * np.maximum(wide(road), 1)
    untraced &= box(np.isin(grid, (PARK, FOREST, PITCH, CEMETERY))) < 20   # not a drive through a park
    ys, xs = np.mgrid[0:size, 0:size]
    reach = np.zeros((size, size))          # 1 at a center, 0 at the settlement's edge
    core = np.zeros((size, size), bool)
    for gx, gy, r, kind, _name in places:
        d = np.hypot(xs + 0.5 - gx, ys + 0.5 - gy) / max(r, 1)
        reach = np.maximum(reach, np.clip((1 - d) / 0.4, 0, 1))
        if kind in ("city", "town"):
            core |= d < 0.35
    if not reach.any():
        return
    open_ground = np.isin(grid, (GRASS, LU_RES, LU_COM, LU_IND))
    side = np.zeros((size, size), bool)        # next to a street (not a freeway)
    main = np.zeros((size, size), bool)        # next to a main road
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        sh = lambda a: np.roll(np.roll(a, dy, 0), dx, 1)
        side |= sh(road & (rc < 3) & (rc > 0))
        main |= sh(road & (rc == 2))
    cand = open_ground & side & (reach > 0) & (mapped <= 6) & (streets >= 4) & (bids == 0) & untraced
    cand[0, :] = cand[-1, :] = cand[:, 0] = cand[:, -1] = False
    names = "/".join(sorted(p[4] for p in places))
    rng = random.Random(f"settle {names} {int(cand.sum())}")
    added = 0
    for y, x in zip(*np.nonzero(cand)):
        if rng.random() > 0.85 * reach[y, x]:
            continue
        base = grid[y, x]
        if base == LU_IND:
            zone, lv = IND, rng.choice((1.5, 2, 2))
        elif base == LU_COM or (main[y, x] and core[y, x] and rng.random() < 0.45):
            zone, lv = COM, rng.choice((2, 2, 3, 3, 4))
        else:
            zone = RES
            lv = rng.choice((2, 3, 3, 4)) if core[y, x] else rng.choice((1.6, 1.6, 2, 2, 2.5))
        buildings.append({"lv": lv, "kind": None, "wall": None, "roof": None, "shape": None,
                          "part": False, "guessed": True})
        grid[y, x], bids[y, x], cover[y, x] = zone, len(buildings) - 1, 0.6
        added += 1
    # busier parts: a second row behind the street, so blocks aren't hollow
    filled = np.isin(grid, (RES, COM)) & ~built
    behind = np.zeros((size, size), bool)
    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        behind |= np.roll(np.roll(filled, dy, 0), dx, 1)
    second = open_ground & behind & ~side & (reach > 0.5) & (mapped <= 6) & (bids == 0) & untraced
    second[0, :] = second[-1, :] = second[:, 0] = second[:, -1] = False
    for y, x in zip(*np.nonzero(second)):
        if rng.random() > 0.7 * reach[y, x]:
            continue
        lv = rng.choice((2, 3, 3)) if core[y, x] else rng.choice((1.6, 2, 2))
        buildings.append({"lv": lv, "kind": None, "wall": None, "roof": None, "shape": None,
                          "part": False, "guessed": True})
        grid[y, x], bids[y, x], cover[y, x] = RES, len(buildings) - 1, 0.6
        added += 1
    return added


def wood_kind(tags):
    """Forest aux: what kind of trees, where the map says (leaf_type, leaf_cycle)."""
    lt, lc = tags.get("leaf_type", ""), tags.get("leaf_cycle", "")
    if lt == "needleleaved" or lc == "evergreen" and lt != "broadleaved":
        return WOOD_CONIFER
    if lt == "broadleaved" or lc == "deciduous":
        return WOOD_LEAFY
    if lt == "mixed" or lc == "mixed":
        return WOOD_MIXED
    return 0


def rebake_all():
    """Re-run the baking step from cached raw OSM data (no network)."""
    for raw in sorted(os.listdir(RAW_DIR)):
        with open(os.path.join(RAW_DIR, raw)) as f:
            r = json.load(f)
        fn = os.path.join(DATA_DIR, raw)
        if not os.path.exists(fn):
            continue                    # (a place that was taken out of the rotation)
        if "name" not in r:
            with open(fn) as f:
                meta = json.load(f)
            r.update(name=meta["name"], lat=meta["lat"], lon=meta["lon"])
        print(f"  rebaking {r['name']}", flush=True)
        save(fn, r["name"], r["lat"], r["lon"], bake(r["osm"], tuple(r["bbox"]), r["lat"], r.get("climate")))


def read_city_list():
    """cities.txt, plus the private list in ~/.config (same format, not in the repo)."""
    out = []
    for path in (os.path.join(HERE, "cities.txt"), PRIVATE_LIST):
        if not os.path.exists(path):
            continue
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                name, lat, lon = [p.strip() for p in line.rsplit(",", 2)]
                out.append((name, float(lat), float(lon)))
    return out


if __name__ == "__main__":
    args = sys.argv[1:]
    force = "--force" in args
    args = [a for a in args if a != "--force"]
    if "--check" in args:
        check_report()
    elif "--add-rail-tunnels" in args:
        add_rail_tunnels()
    elif "--add-climate" in args:
        add_climate()
    elif "--add-places" in args:
        add_places()
    elif "--rebake" in args:
        rebake_all()
    elif len(args) == 3:
        fetch_city(args[0], float(args[1]), float(args[2]), force=True)
    else:
        for name, lat, lon in read_city_list():
            if fetch_city(name, lat, lon, force):
                time.sleep(5)  # be polite to the public Overpass server
