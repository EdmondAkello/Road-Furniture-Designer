"""Junctions of any shape: arms in any number and direction, and elements placed on them.

Nothing here comes from a national standard drawing. The shape is what the user draws:

  arm      {"id", "bearing_deg", "src": "ours" | "click" | "alg:<name>", "entry", "exit", "length", "r",
            "turn_lane": {"width", "full", "taper"}}
           entry / exit: width of the side carrying traffic to / from the junction, at the arm's centre line;
           r: radius of the corner between this arm and the next one counter-clockwise (0: a sharp corner);
           turn_lane: extra width on the entry side, full up to `full` m from the centre, then tapering.
  element  {"id", "type", "arm" (None: placed by itself), ...}, see ELEMENTS

An arm's own coordinates: u along it from the junction's centre, v to the left looking outwards. Traffic keeps to
the left or the right ("drive"): keeping left, traffic leaves the junction on v > 0 and arrives on v < 0.

Pure Python (no QGIS).
"""
from __future__ import annotations

import json
import math
from typing import Dict, List, Optional, Sequence, Tuple

Pt = Tuple[float, float]
SCHEMA = "rfd-junction-shape/1"
ARM = {"entry": 3.5, "exit": 3.5, "length": 40.0, "r": 10.0}
WIDTHS, LENGTHS, RADII = (0.0, 40.0), (8.0, 400.0), (0.0, 200.0)
PARALLEL = math.radians(1.5)        # arms this close to opposite run straight through
ARROWS = {"straight": "Straight on", "left": "Left", "right": "Right", "left_right": "Left and right",
          "straight_left": "Straight and left", "straight_right": "Straight and right", "all": "All directions"}
ARROW_CODES = {"straight": "AM01", "left": "AM02", "right": "AM03", "left_right": "AM06", "straight_left": "AM04",
               "straight_right": "AM05", "all": "AM07"}
# type: (name, how it is placed, defaults)
ELEMENTS: Dict[str, tuple] = {
    "splitter": ("Splitter island", "arm", {"u0": 12.0, "u1": 24.0, "v": 0.0, "width": 2.0, "raised": True}),
    "painted": ("Painted (hatched) island", "arm", {"u0": 12.0, "u1": 30.0, "v": 0.0, "width": 2.0, "raised": False}),
    "round": ("Round island", "point", {"x": 0.0, "y": 0.0, "radius": 2.0, "raised": True}),
    "polygon": ("Island of any shape", "polygon", {"pts": [], "raised": True}),
    "give_way": ("Give way line", "arm", {"u": 12.0}),
    "stop": ("Stop line", "arm", {"u": 12.0}),
    "crossing": ("Pedestrian crossing", "arm", {"u": 14.0, "depth": 3.0}),
    "centre_line": ("Centre line", "arm", {"u0": 12.0, "u1": 40.0, "v": 0.0}),
    "lane_line": ("Lane line, broken", "arm", {"u0": 12.0, "u1": 40.0, "v": -3.5}),
    "arrow": ("Lane arrow", "arm", {"u": 15.0, "v": -1.75, "kind": "all", "length": 5.0}),
    "turn_lane": ("Turning lane (widens the entry)", "arm", {}),
    "edge": ("Kerb or edge line", "line", {"pts": []}),
}


def _unit(a: float) -> Pt:
    return (math.cos(a), math.sin(a))


def _angle(a: float) -> float:
    return a % (2 * math.pi)


def new_id(items: Sequence[dict], prefix: str) -> str:
    n = max([int(i["id"][len(prefix):]) for i in items if str(i.get("id", "")).startswith(prefix)
             and str(i["id"])[len(prefix):].isdigit()] or [0])
    return f"{prefix}{n + 1}"


def make_arm(arms: Sequence[dict], bearing: float, src: str = "click", half: float = 3.5) -> dict:
    return dict(ARM, id=new_id(arms, "a"), bearing_deg=round(math.degrees(bearing), 3), src=src,
                entry=round(half, 2), exit=round(half, 2))


class Shape:
    """The geometry of a junction's parameters about its centre."""

    def __init__(self, centre: Pt, params: dict, al=None):
        self.c, self.P = centre, params
        self.left = params.get("drive", "L") != "R"
        ours = []
        if al is not None and any(a.get("src") == "ours" for a in params.get("arms") or []):
            from .roundabouts import circle_crossings
            ours = [b for _s, b in circle_crossings(al, centre[0], centre[1], 20.0)]
        self.arms = []
        for a in params.get("arms") or []:
            b = math.radians(a["bearing_deg"])
            if a.get("src") == "ours" and ours:             # follow our road when the junction moves along it
                near = min(ours, key=lambda o: abs(math.remainder(o - b, 2 * math.pi)))
                if abs(math.remainder(near - b, 2 * math.pi)) < math.radians(60):
                    b = near
            self.arms.append(dict(ARM, **a, b=_angle(b)))
        self.arms.sort(key=lambda a: a["b"])
        self.by_id = {a["id"]: a for a in self.arms}

    # ------------------------------------------------------------------ one arm
    def world(self, arm: dict, u: float, v: float = 0.0) -> Pt:
        d = _unit(arm["b"])
        return (self.c[0] + u * d[0] - v * d[1], self.c[1] + u * d[1] + v * d[0])

    def local(self, arm: dict, x: float, y: float) -> Pt:
        d, dx, dy = _unit(arm["b"]), x - self.c[0], y - self.c[1]
        return (dx * d[0] + dy * d[1], -dx * d[1] + dy * d[0])

    def side(self, arm: dict, side: int, u: float) -> float:
        """|v| of the edge on a side (1: v > 0, -1: v < 0) at u."""
        entry = (side < 0) == self.left
        w = float(arm["entry"] if entry else arm["exit"])
        t = arm.get("turn_lane")
        if entry and t:
            k = 1.0 if u <= t["full"] else max(0.0, 1.0 - (u - t["full"]) / max(t["taper"], 0.1))
            w += float(t["width"]) * k
        return w

    @property
    def entry_side(self) -> int:
        return -1 if self.left else 1

    def nearest(self, x: float, y: float) -> Optional[dict]:
        """The arm a point lies on or closest to in direction."""
        if not self.arms:
            return None
        b = math.atan2(y - self.c[1], x - self.c[0])
        return min(self.arms, key=lambda a: abs(math.remainder(a["b"] - b, 2 * math.pi)))

    # ------------------------------------------------------------------ outline
    def corner(self, i: int):
        """Corner between arm i and the next one counter-clockwise: (points, u on arm i, u on the next, bulge
        point). The points run from arm i's edge to the next arm's."""
        a, b = self.arms[i], self.arms[(i + 1) % len(self.arms)]
        wa, wb = self.side(a, 1, 0.0), self.side(b, -1, 0.0)
        gap = _angle(b["b"] - a["b"]) or 2 * math.pi
        if abs(gap - math.pi) < PARALLEL or abs(gap - 2 * math.pi) < 1e-9:
            if len(self.arms) == 1:                         # a single arm: a dead end, closed square
                p, q = self.world(a, 0.0, wa), self.world(a, 0.0, -wb)
                return [p, q], 0.0, 0.0, ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
            p, q = self.world(a, 0.0, wa), self.world(b, 0.0, -wb)
            if abs(wa - wb) > 0.05:                         # widths differ: a taper of 1 in 10
                t = 5.0 * abs(wa - wb)
                p, q = self.world(a, t, wa), self.world(b, t, -wb)
                return [p, q], t, t, ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
            return [p], 0.0, 0.0, p
        da, db = _unit(a["b"]), _unit(b["b"])
        P, Q = self.world(a, 0.0, wa), self.world(b, 0.0, -wb)
        den = da[0] * db[1] - da[1] * db[0]
        s = ((Q[0] - P[0]) * db[1] - (Q[1] - P[1]) * db[0]) / den
        X = (P[0] + s * da[0], P[1] + s * da[1])
        t = (X[0] - Q[0]) * db[0] + (X[1] - Q[1]) * db[1]
        phi = min(gap, 2 * math.pi - gap)
        r = max(float(a.get("r") or 0.0), 0.0)
        if r < 0.05:
            return [X], s, t, X
        T = r / math.tan(phi / 2)
        m = (da[0] + db[0], da[1] + db[1])
        n = math.hypot(*m)
        C = (X[0] + m[0] / n * r / math.sin(phi / 2), X[1] + m[1] / n * r / math.sin(phi / 2))
        p, q = (X[0] + T * da[0], X[1] + T * da[1]), (X[0] + T * db[0], X[1] + T * db[1])
        a0 = math.atan2(p[1] - C[1], p[0] - C[0])
        turn = math.remainder(math.atan2(q[1] - C[1], q[0] - C[0]) - a0, 2 * math.pi)
        k = max(4, int(math.ceil(abs(turn) * r / 0.5)))
        k = min(k, 60)
        pts = [(C[0] + r * math.cos(a0 + turn * j / k), C[1] + r * math.sin(a0 + turn * j / k)) for j in range(k + 1)]
        return pts, s + T, t + T, pts[k // 2]

    def edge(self, arm: dict, side: int, u0: float, u1: float) -> List[Pt]:
        """The arm's edge from u0 to u1, through its turning lane."""
        us = [u0]
        t = arm.get("turn_lane")
        if t and side == self.entry_side:
            us += [u for u in (t["full"], t["full"] + t["taper"]) if u0 < u < u1]
        return [self.world(arm, u, side * self.side(arm, side, u)) for u in us + [u1]]

    def reach(self) -> List[float]:
        """How far each arm is drawn: its length, or a little past the corners where they need more."""
        n = len(self.arms)
        need = [float(a["length"]) for a in self.arms]
        for i in range(n):
            _pts, s, t, _m = self.corner(i)
            need[i] = max(need[i], s + 2.0)
            need[(i + 1) % n] = max(need[(i + 1) % n], t + 2.0)
        return need

    def outline(self) -> List[List[Pt]]:
        """One edge line per corner, from the end of an arm round to the end of the next."""
        out, far = [], self.reach() if self.arms else []
        n = len(self.arms)
        for i, a in enumerate(self.arms):
            j = (i + 1) % n
            pts, s, t, _m = self.corner(i)
            line = self.edge(a, 1, s, far[i])[::-1] + list(pts) + self.edge(self.arms[j], -1, t, far[j])
            keep = [line[0]]
            for p in line[1:]:
                if math.hypot(p[0] - keep[-1][0], p[1] - keep[-1][1]) > 0.01:
                    keep.append(p)
            out.append(keep)
        return out

    # ------------------------------------------------------------------ elements
    def island_at(self, arm: dict, u: float) -> List[Tuple[float, float]]:
        """v ranges of the raised islands across the arm at u."""
        out = []
        for e in self.P.get("elements") or []:
            if e["type"] == "splitter" and e.get("arm") == arm["id"] and e["u0"] <= u <= e["u1"]:
                out.append((e["v"] - e["width"] / 2, e["v"] + e["width"] / 2))
        return out

    def _across(self, arm: dict, u: float) -> Tuple[float, float]:
        """The entry side's half of the arm at u, from the centre or an island on it out to the edge, as |v|."""
        sg = self.entry_side
        inner = 0.0
        for lo, hi in self.island_at(arm, u):
            v = max(sg * lo, sg * hi)
            if min(sg * lo, sg * hi) <= inner + 0.5:
                inner = max(inner, v)
        return inner, self.side(arm, sg, u)

    def parts(self, e: dict) -> List[Tuple[str, List[Pt], bool]]:
        """(marking code, points, closed) of an element."""
        from . import junctions as J
        kind = e["type"]
        arm = self.by_id.get(e.get("arm"))
        if kind in ("splitter", "painted", "give_way", "stop", "crossing", "centre_line", "lane_line", "arrow") \
                and arm is None:
            return []

        def island(poly, raised):
            if len(poly) < 3:
                return []
            if raised:
                return [("KERB", poly, True)]
            return [("LM27", poly, True)] + [("HM04", h, False) for h in J.hatch(poly, 45.0, 2.0)]
        if kind in ("splitter", "painted"):
            w, u0, u1 = e["width"], min(e["u0"], e["u1"]), max(e["u0"], e["u1"])
            L = max(u1 - u0, w)
            loc = [(u, v + e["v"]) for u, v in J.stadium(u0, L, w)]
            return island([self.world(arm, *p) for p in loc], e.get("raised", True))
        if kind == "round":
            n = max(16, min(72, int(4 * e["radius"])))
            c = (self.c[0] + e["x"], self.c[1] + e["y"])
            return island([(c[0] + e["radius"] * math.cos(2 * math.pi * i / n),
                            c[1] + e["radius"] * math.sin(2 * math.pi * i / n)) for i in range(n)], e.get("raised", True))
        if kind == "polygon":
            return island([(self.c[0] + x, self.c[1] + y) for x, y in e["pts"]], e.get("raised", True))
        if kind == "edge":
            return [("JEDGE", [(self.c[0] + x, self.c[1] + y) for x, y in e["pts"]], False)] if len(e["pts"]) > 1 else []
        if kind in ("give_way", "stop"):
            inner, outer = self._across(arm, e["u"])
            sg = self.entry_side
            if outer - inner < 0.3:
                return []
            if kind == "stop":
                return [("TM01", [self.world(arm, e["u"], sg * inner), self.world(arm, e["u"], sg * outer)], False)]
            out, v = [], inner
            while v < outer - 0.05:
                out.append(("TM07", [self.world(arm, e["u"], sg * v), self.world(arm, e["u"], sg * min(v + 0.6, outer))],
                            False))
                v += 0.9
            return out
        if kind == "crossing":
            u, d = e["u"], e["depth"]
            lo, hi = -self.side(arm, -1, u), self.side(arm, 1, u)
            isl = self.island_at(arm, u + d / 2)
            out, v = [], lo + 0.25
            while v + 0.5 <= hi - 0.2:
                if not any(a < v + 0.5 and b > v for a, b in isl):         # a gap through a raised island
                    out.append(("BM02", [self.world(arm, a, b) for a, b in
                                         ((u, v), (u + d, v), (u + d, v + 0.5), (u, v + 0.5))], True))
                v += 1.0
            return out
        if kind in ("centre_line", "lane_line"):
            code = "LM24" if kind == "centre_line" else "LM03"
            return [(code, [self.world(arm, e["u0"], e["v"]), self.world(arm, e["u1"], e["v"])], False)]
        if kind == "arrow":
            L = e["length"]
            # the arrow's axis runs with the traffic: inwards on the entry side, outwards on the other
            sg = -1 if (e["v"] < 0) == (self.entry_side < 0) else 1
            return [(ARROW_CODES[e["kind"]], [self.world(arm, e["u"] + sg * (x - L), e["v"] + sg * y) for x, y in poly],
                     True) for poly in arrow(e["kind"], L)]
        return []


def arrow(kind: str, L: float) -> List[List[Pt]]:
    """Outlines in the arrow's own frame: tail at x = 0, tip at x = L, y to the left of the traffic."""
    from . import junctions as J

    def flip(polys):
        return [[(x, -y) for x, y in reversed(p)] for p in polys]
    if kind in ("straight", "all"):
        return J.arrow_shapes(kind, L)
    if kind == "left_right":
        return J.arrow_shapes("both_turns", L)
    if kind in ("left", "right"):
        p = J.arrow_shapes("turn", L)
        return p if kind == "left" else flip(p)
    straight, left, right = J.arrow_shapes("all", L)
    return [straight, left if kind == "straight_left" else right]


def build(centre: Pt, params: dict, al=None):
    """[(code, points, closed)] and quantities."""
    from . import junctions as J
    s = Shape(centre, params, al)
    parts = [("JEDGE", p, False) for p in s.outline()] if params.get("outline", True) else []
    for e in params.get("elements") or []:
        parts += s.parts(e)
    codes = J.load_templates()["codes"]
    q: Dict[str, float] = {"kerb_m": 0.0, "island_m2": 0.0, "paint_m2": 0.0}
    for code, pts, closed in parts:
        n = J.length(pts, closed)
        if code == "KERB":
            q["kerb_m"] += n
            q["island_m2"] += J.area(pts)
        elif codes[code].get("fill"):
            q["paint_m2"] += J.area(pts)
        elif code != "JEDGE":
            q[f"{code}_m"] = q.get(f"{code}_m", 0.0) + n
            q["paint_m2"] += n * codes[code]["width"]
        else:
            q["edge_m"] = q.get("edge_m", 0.0) + n
    return parts, {k: round(v, 2) for k, v in q.items()}


def add_element(shape: Shape, kind: str, x: float, y: float, options: Optional[dict] = None) -> dict:
    """New parameters with an element of a kind placed at a point (in the junction's coordinates system)."""
    name, how, defaults = ELEMENTS[kind]
    P = json.loads(json.dumps(shape.P))
    els = P.setdefault("elements", [])
    e = dict(json.loads(json.dumps(defaults)), id=new_id(els, "e"), type=kind, **(options or {}))
    dx, dy = round(x - shape.c[0], 3), round(y - shape.c[1], 3)
    if how == "point":
        e.update(x=dx, y=dy)
    elif how == "arm":
        arm = shape.nearest(x, y)
        if arm is None:
            raise ValueError("Add an arm first")
        u, v = shape.local(arm, x, y)
        u = max(round(u, 2), 0.5)
        if kind == "turn_lane":
            for a in P["arms"]:
                if a["id"] == arm["id"]:
                    a["turn_lane"] = {"width": 3.0, "full": round(max(u, 10.0), 1), "taper": 30.0}
                    a["length"] = max(a.get("length", ARM["length"]), a["turn_lane"]["full"] + 35.0)
            return P
        e["arm"] = arm["id"]
        if "u0" in e:
            n = e["u1"] - e["u0"]
            e.update(u0=u, u1=round(max(u + n, u + 2.0), 2))
        else:
            e["u"] = u
        if kind in ("lane_line", "arrow"):
            e["v"] = round(v, 2)
    els.append(e)
    return P


def add_drawn(shape: Shape, kind: str, pts: Sequence[Pt]) -> dict:
    """New parameters with a drawn island (polygon) or edge line."""
    least = 3 if kind == "polygon" else 2
    if len(pts) < least:
        raise ValueError(f"Click at least {least} points")
    P = json.loads(json.dumps(shape.P))
    els = P.setdefault("elements", [])
    els.append(dict(ELEMENTS[kind][2], id=new_id(els, "e"), type=kind,
                    pts=[[round(x - shape.c[0], 3), round(y - shape.c[1], 3)] for x, y in pts]))
    return P


def remove(params: dict, key: str) -> dict:
    """New parameters without the arm or element a handle belongs to (an arm takes its elements along)."""
    P = json.loads(json.dumps(params))
    what, ident = key.split(":")[:2]
    if what == "lane":
        for a in P["arms"]:
            if a["id"] == ident:
                a.pop("turn_lane", None)
    elif what == "el":
        P["elements"] = [e for e in P.get("elements") or [] if e["id"] != ident]
    elif what in ("arm", "in", "out", "corner"):
        P["arms"] = [a for a in P["arms"] if a["id"] != ident]
        P["elements"] = [e for e in P.get("elements") or [] if e.get("arm") != ident]
    return P


# --------------------------------------------------------------------------- saved shapes
def to_file(shape: Shape, name: str = "") -> dict:
    """The shape with its bearings measured from its first arm, to place anywhere else."""
    P = json.loads(json.dumps(shape.P))
    first = next((a for a in shape.arms if a.get("src") == "ours"), shape.arms[0] if shape.arms else None)
    turn = first["b"] if first else 0.0
    c, s = math.cos(-turn), math.sin(-turn)
    for a in P["arms"]:
        a["bearing_deg"] = round(math.degrees(math.remainder(shape.by_id[a["id"]]["b"] - turn, 2 * math.pi)), 3)
        a["src"] = "click"
    for e in P.get("elements") or []:
        if "pts" in e:
            e["pts"] = [[round(x * c - y * s, 3), round(x * s + y * c, 3)] for x, y in e["pts"]]
        elif e["type"] == "round":
            e["x"], e["y"] = round(e["x"] * c - e["y"] * s, 3), round(e["x"] * s + e["y"] * c, 3)
    return {"schema": SCHEMA, "name": name, "shape": P}


def from_file(d: dict, heading: float) -> dict:
    """Parameters from a saved shape, its first arm turned to a heading (radians)."""
    if not isinstance(d, dict) or d.get("schema") != SCHEMA or not isinstance(d.get("shape"), dict):
        raise ValueError("Not a junction shape file")
    P = json.loads(json.dumps(d["shape"]))
    c, s = math.cos(heading), math.sin(heading)
    try:
        for a in P["arms"]:
            a["bearing_deg"] = round(math.degrees(_angle(math.radians(float(a["bearing_deg"])) + heading)), 3)
            for k in ARM:
                a[k] = float(a.get(k, ARM[k]))
            str(a["id"])
        for e in P.get("elements") or []:
            if e["type"] not in ELEMENTS:
                raise ValueError(f"Unknown element {e['type']!r}")
            if "pts" in e:
                e["pts"] = [[round(x * c - y * s, 3), round(x * s + y * c, 3)] for x, y in e["pts"]]
            elif e["type"] == "round":
                e["x"], e["y"] = round(e["x"] * c - e["y"] * s, 3), round(e["x"] * s + e["y"] * c, 3)
        Shape((0.0, 0.0), P).outline()
    except (KeyError, TypeError) as ex:
        raise ValueError(f"The junction shape file is not complete ({ex})") from None
    return P
