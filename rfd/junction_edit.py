"""Changing a placed junction by its handles.

An Edit is a placement with the parameters of its pieces. handles() gives the points to show on the map;
drag(key, x, y) gives a new Edit with what that handle controls brought to the point. Every change is a change of
the placement (station, bearing) or of the template parameters, so the pieces, quantities, checks and exports
follow as they do for a value typed in the properties table. Pure Python (no QGIS).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import junctions as J

Pt = Tuple[float, float]
ARM = 45.0                          # m from the main road's edge to the handle that turns the minor road
R2_RANGE = (3.0, 40.0)              # m: middle radius of a kerb return
SPLITTERS = ("splitter_a1", "splitter_a2", "splitter_teardrop")


@dataclass(frozen=True)
class Item:
    puuid: str                      # the piece's id in the layer
    piece: str
    corner: str = ""
    params: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Handle:
    key: str
    x: float
    y: float
    label: str                      # what it does, with the value now
    kind: str = "size"              # move | turn | size
    value: Optional[float] = None   # what can be typed instead of dragged


def _segment_distance(p: Pt, a: Pt, b: Pt) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = 0.0 if n < 1e-12 else min(max(((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n, 0.0), 1.0)
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _middle(pts: Sequence[Pt]) -> Pt:
    half, at = J.length(pts) / 2, 0.0
    for a, b in zip(pts, pts[1:]):
        n = math.hypot(b[0] - a[0], b[1] - a[1])
        if at + n >= half and n > 0:
            t = (half - at) / n
            return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
        at += n
    return pts[-1]


class Edit:
    def __init__(self, al, pl: J.Placement, kit: str, items: Iterable[Item], templates: Optional[dict] = None):
        """al: the road the junction's main-road pieces follow (junctions.main_alignment)."""
        self.al, self.pl, self.kit, self.items = al, pl, kit, tuple(items)
        self.T = templates or J.load_templates()
        self.F = pl.frame(al)
        add = next((float(it.params["edge_add"]) for it in self.items if it.params.get("edge_add")), 0.0)
        self.u_edge = (self.F.e + add) / self.F.sin       # a ghost island kit stands off the widened edge

    # ------------------------------------------------------------------ parameters
    def item(self, *pieces) -> Optional[Item]:
        return next((it for it in self.items if it.piece in pieces), None)

    def value(self, it: Item, key: str):
        v = it.params.get(key)
        return self.T["pieces"][it.piece]["params"].get(key) if v is None else v

    def _with(self, changes: Dict[str, dict]) -> "Edit":
        """changes: {puuid: {parameter: value}}."""
        items = [replace(it, params=dict(it.params, **changes[it.puuid])) if it.puuid in changes else it
                 for it in self.items]
        return Edit(self.al, self.pl, self.kit, items, self.T)

    def changed(self, other: "Edit") -> List[Item]:
        """This edit's items that differ from the other's; all of them when the placement does."""
        if (self.pl.station, self.pl.bearing) != (other.pl.station, other.pl.bearing):
            return list(self.items)
        return [a for a, b in zip(self.items, other.items) if a.params != b.params]

    def build(self, items: Optional[Iterable[Item]] = None) -> List[J.Piece]:
        return [J.build_piece(self.al, self.pl, it.piece, it.corner, it.params, self.T)
                for it in (self.items if items is None else items) if it.piece != "approach_splay"]

    # ------------------------------------------------------------------ geometry
    def _minor(self, u: float, v: float = 0.0) -> Pt:
        F, a = self.F, self.u_edge + u * self.F.s
        return (F.p0[0] + a * F.d[0] + v * F.s * F.left[0], F.p0[1] + a * F.d[1] + v * F.s * F.left[1])

    def _uv(self, x: float, y: float) -> Pt:
        F, dx, dy = self.F, x - self.F.p0[0], y - self.F.p0[1]
        return ((dx * F.d[0] + dy * F.d[1] - self.u_edge) / F.s, (dx * F.left[0] + dy * F.left[1]) / F.s)

    def _X(self, x: float, y: float) -> float:
        return -self.F.sigma * (self.al.station_offset(x, y).station - self.pl.station) / self.F.s

    def returns(self) -> Dict[str, List[Pt]]:
        """Kerb return curves: {left_turn: points, other: points}."""
        g = self.item("guides")
        if g is None:
            return {}
        pc = J.build_piece(self.al, self.pl, "guides", "", g.params, self.T)
        return {p.tag[7:]: p.pts for p in pc.parts if p.tag.startswith("return:")}

    # ------------------------------------------------------------------ handles
    def handles(self) -> List[Handle]:
        F, out = self.F, []
        if self.kit == "RBT":
            return self._roundabout_handles()
        if self.kit == "FREE":
            return self._free_handles()
        fixed = self.pl.role == "minor"                   # its point on our road, and the roads, are given
        if not fixed:
            out.append(Handle("move", *F.p0, "Move the junction along the road", "move"))
            out.append(Handle("turn", *self._minor(ARM / F.s), f"Turn the minor road (crossing angle "
                                                                f"{F.crossing_angle:.0f}°)", "turn"))
        g = self.item("guides")
        if g is not None:
            for corner, pts in self.returns().items():
                out.append(Handle(f"radius:{corner}", *_middle(pts),
                                  f"Kerb return, R2 {J.return_r2(self._full(g), corner):.1f} m"))
            w = float(self.value(g, "minor_width"))
            out.append(Handle("width", *self._minor(float(self.value(g, "reach")), w / 2),
                              f"Minor road, {w:.1f} m wide"))
        sp = self.item(*SPLITTERS)
        if sp is not None:
            out.append(Handle("nose", *self._minor(self.value(sp, "start")),
                              f"Splitter island, {self.value(sp, 'start'):.1f} m from the main road"))
            out.append(Handle("tail", *self._minor(self._tail(sp)), f"End of the island's hatching, {self._tail(sp):.1f} m"))
        mw = self.item("main_widening")
        if mw is not None:
            a, b = self.value(mw, "from"), self.value(mw, "to")
            t0, t1 = self.value(mw, "taper_from"), self.value(mw, "taper_to")
            w = self.value(mw, "width") / 2
            for key, X, off, text in (("lane", a, w, f"Right-turn lane, full width for {-a * F.s:.0f} m"),
                                      ("lane_taper", a - t0, 0.0, f"Taper into the lane, {t0 * F.s:.0f} m"),
                                      ("island", b, w, f"Island beyond the junction, {b * F.s:.0f} m"),
                                      ("island_taper", b + t1, 0.0, f"Closing taper, {t1 * F.s:.0f} m")):
                out.append(Handle(key, *F.main(X, F.e / F.s + off), text))
        ac = self.item("access")
        if ac is not None:
            n = float(self.value(ac, "length"))
            q = J._shoulder_edge(F) / F.sin + n
            out.append(Handle("length", F.p0[0] + q * F.d[0], F.p0[1] + q * F.d[1], f"Access, {n:.1f} m to the boundary"))
        return out

    def _full(self, it: Item) -> dict:
        return dict(self.T["pieces"][it.piece]["params"], **it.params)

    def _tail(self, sp: Item) -> float:
        if sp.piece == "splitter_a1":
            return self.value(sp, "start") + self.value(sp, "raised") + self.value(sp, "tail")
        return self.value(sp, "end")

    def _roundabout(self):
        from . import roundabouts as RB
        it = self.item("roundabout")
        island = float(self.value(it, "island"))
        return it, island, float(self.value(it, "icd") or RB.min_icd(island)), \
            J.roundabout_arms(self.al, self.pl, self._full(it))

    def _roundabout_handles(self) -> List[Handle]:
        it, island, icd, arms = self._roundabout()
        c = self.F.p0
        b = sorted(a["bearing"] % (2 * math.pi) for a in arms) or [0.0]
        gaps = [((q - p) % (2 * math.pi) or 2 * math.pi, p) for p, q in zip(b, b[1:] + b[:1])]
        gap, start = max(gaps)
        m = start + gap / 2                               # in the widest space between two arms
        out = [Handle("move", *c, "Move the roundabout along the road", "move")]
        for key, d, text in (("icd", icd, f"Inscribed circle, {icd:.1f} m"),
                             ("centre", island, f"Central island, {island:.1f} m")):
            out.append(Handle(key, c[0] + d / 2 * math.cos(m), c[1] + d / 2 * math.sin(m), text))
        for i, a in enumerate(self.value(it, "arms") or []):
            t, r = math.radians(a["bearing_deg"]), icd / 2 + ARM
            out.append(Handle(f"arm:{i}", c[0] + r * math.cos(t), c[1] + r * math.sin(t), "Turn this arm", "turn"))
        return out

    # ------------------------------------------------------------------ dragging
    def drag(self, key: str, x: float, y: float) -> "Edit":
        """A new Edit with the handle brought to (x, y). ValueError says why it cannot."""
        if key == "move":
            so = self.al.station_offset(x, y)
            if not so.in_range:
                raise ValueError("Beyond the end of the road")
            return Edit(self.al, replace(self.pl, station=so.station), self.kit, self.items, self.T)
        if self.kit == "FREE":
            return self._drag_free(key, x, y)
        c = self.F.p0
        d, b = math.hypot(x - c[0], y - c[1]), math.atan2(y - c[1], x - c[0])
        if key == "turn":
            if d < 2.0:
                raise ValueError("Drag it away from the junction point")
            return Edit(self.al, replace(self.pl, bearing=b), self.kit, self.items, self.T)
        if key in ("icd", "centre") or key.startswith("arm:"):
            return self._drag_roundabout(key, d, b)
        if key.startswith("radius:"):
            return self._drag_return(key[7:], (x, y))
        u, v = self._uv(x, y)
        if key == "width":
            return self._with({self.item("guides").puuid: {"minor_width": round(min(max(2 * abs(v), 2.5), 30.0), 1)}})
        if key == "nose":
            return self._shift_splitter(min(max(u, 0.5), 15.0) - self.value(self.item(*SPLITTERS), "start"))
        if key == "tail":
            return self._stretch_splitter(u)
        if key == "length":
            u = (x - c[0]) * self.F.d[0] + (y - c[1]) * self.F.d[1] - J._shoulder_edge(self.F) / self.F.sin
            return self._with({self.item("access").puuid: {"length": round(min(max(u, 3.0), 100.0), 1)}})
        if key in ("lane", "lane_taper", "island", "island_taper"):
            return self._drag_widening(key, self._X(x, y))
        raise ValueError(f"No handle {key!r}")

    def set_return(self, corner: str, r2: float) -> "Edit":
        return self._with({self.item("guides").puuid:
                           {f"r2_{corner}": round(min(max(r2, R2_RANGE[0]), R2_RANGE[1]), 1)}})

    def _drag_return(self, corner: str, p: Pt) -> "Edit":
        """The radius whose curve has its middle nearest p, by projecting p on the line that middle moves along."""
        e, r = self, J.return_r2(self._full(self.item("guides")), corner)
        for _ in range(4):
            r1 = r + 2.0 if r + 2.0 <= R2_RANGE[1] else r - 2.0
            m0 = _middle(e.returns()[corner])
            m1 = _middle(e.set_return(corner, r1).returns()[corner])
            sx, sy = (m1[0] - m0[0]) / (r1 - r), (m1[1] - m0[1]) / (r1 - r)
            step = ((p[0] - m0[0]) * sx + (p[1] - m0[1]) * sy) / max(sx * sx + sy * sy, 1e-9)
            new = min(max(r + step, R2_RANGE[0]), R2_RANGE[1])
            e, done, r = e.set_return(corner, new), abs(new - r) < 0.05, round(new, 1)
            if done:
                break
        return e

    def _follow_splitter(self, shift: float, end: float) -> Dict[str, dict]:
        """What goes with the island: the turning arcs' nose with its start; the centre line and the minor
        road's flare with its end."""
        out = {}
        g, cl = self.item("guides"), self.item("minor_centre_line")
        if g is not None:
            out[g.puuid] = {"nose": round(self.value(g, "nose") + shift, 2)}
            fl = g.params.get("minor_flare")
            if fl:
                out[g.puuid]["minor_flare"] = dict(fl, to=round(max(fl["to"] + end, 5.0), 2))
        if cl is not None:
            out[cl.puuid] = {"start": round(max(self.value(cl, "start") + end, 1.0), 2)}
        return out

    def _shift_splitter(self, by: float) -> "Edit":
        sp = self.item(*SPLITTERS)
        keys = ("start",) if sp.piece == "splitter_a1" else ("start", "widest", "raised_to", "end")
        ch = self._follow_splitter(by, by)
        ch[sp.puuid] = {k: round(self.value(sp, k) + by, 2) for k in keys}
        return self._with(ch)

    def _stretch_splitter(self, u: float) -> "Edit":
        sp = self.item(*SPLITTERS)
        if sp.piece == "splitter_a1":
            lo = self.value(sp, "start") + self.value(sp, "raised") + 1.0
            u = min(max(u, lo), 150.0)
            new = {"tail": round(u - lo + 1.0, 2)}
        else:
            u = min(max(u, self.value(sp, "raised_to") + 1.0), 150.0)
            new = {"end": round(u, 2)}
        ch = self._follow_splitter(0.0, u - self._tail(sp))
        ch[sp.puuid] = new
        return self._with(ch)

    def _drag_widening(self, key: str, X: float) -> "Edit":
        """The main road's widening with the hatching that fills it."""
        mw = self.item("main_widening")
        a, b = self.value(mw, "from"), self.value(mw, "to")
        gi, gw, gl = self.item("ghost_island"), self.item("ghost_wedge"), self.item("ghost_lead")
        ch: Dict[str, dict] = {}

        def grow(it, k, by, least=1.0):
            if it is not None:
                ch.setdefault(it.puuid, {})[k] = round(max(self.value(it, k) + by, least), 2)
        if key == "lane":
            new = min(X, -5.0)
            ch[mw.puuid] = {"from": round(new, 1)}
            grow(gl, "length", a - new)
        elif key == "lane_taper":
            ch[mw.puuid] = {"taper_from": round(min(max(a - X, 5.0), 400.0), 1)}
        elif key == "island":
            least = 10.0 if gi is not None else (self.value(gw, "start") + self.value(gw, "rise") if gw else 5.0)
            new = max(X, least)
            ch[mw.puuid] = {"to": round(new, 1)}
            grow(gi, "full", new - b)
            grow(gw, "full", new - b)
        else:
            new = min(max(X - b, 5.0), 400.0)
            ch[mw.puuid] = {"taper_to": round(new, 1)}
            grow(gi, "taper", new - self.value(mw, "taper_to"))
        return self._with(ch)

    def _drag_roundabout(self, key: str, d: float, b: float) -> "Edit":
        it, island, icd, _ = self._roundabout()
        apron = float(self.value(it, "apron") or 0.0)
        if key == "icd":
            return self._with({it.puuid: {"icd": round(min(max(2 * d, island + 2 * apron + 8.0), 150.0), 1)}})
        if key == "centre":
            return self._with({it.puuid: {"island": round(min(max(2 * d, 1.0), icd - 2 * apron - 8.0), 1), "icd": icd}})
        if d < 2.0:
            raise ValueError("Drag it away from the centre")
        arms = [dict(a) for a in (self.value(it, "arms") or [])]
        arms[int(key[4:])].update(bearing_deg=round(math.degrees(b), 2), src="click")
        return self._with({it.puuid: {"arms": arms}})

    # ------------------------------------------------------------------ junctions of any shape
    @property
    def shape(self):
        from .free_junction import Shape
        return Shape(self.F.p0, self._full(self.item("free_junction")), self.al)

    def with_shape(self, params: dict) -> "Edit":
        """This junction with other arms and elements; its sight triangles follow the side road."""
        it = self.item("free_junction")
        e = self._with({it.puuid: params})
        b = J.free_bearing(self.al, self.pl.station, params["arms"])
        return e if b == self.pl.bearing else Edit(self.al, replace(self.pl, bearing=b), self.kit, e.items, self.T)

    def _free_handles(self) -> List[Handle]:
        s, c = self.shape, self.F.p0
        out = [Handle("move", *c, "Move the junction along the road", "move")]
        far = s.reach() if s.arms else []
        for i, a in enumerate(s.arms):
            n = a["id"]
            out.append(Handle(f"arm:{n}", *s.world(a, far[i]), f"Arm, {far[i]:.1f} m long"
                              + ("" if a.get("src") == "ours" else ": turn or stretch it"), "turn", far[i]))
            for side, key in ((s.entry_side, "in"), (-s.entry_side, "out")):
                w = float(a["entry" if key == "in" else "exit"])
                u = 0.75 * far[i]
                t = a.get("turn_lane")
                if t and key == "in":
                    u = min(max(u, t["full"] + t["taper"]), far[i])
                out.append(Handle(f"{key}:{n}", *s.world(a, u, side * w), f"{'Entry' if key == 'in' else 'Exit'} side, "
                                                                          f"{w:.2f} m wide", value=w))
            gap = (s.arms[(i + 1) % len(s.arms)]["b"] - a["b"]) % (2 * math.pi)
            if len(s.arms) > 1 and abs(gap - math.pi) > math.radians(5):       # no corner where the road runs through
                r = float(a.get("r") or 0.0)
                out.append(Handle(f"corner:{n}", *s.corner(i)[3], f"Corner radius, {r:.1f} m", value=r))
            t = a.get("turn_lane")
            if t:
                sg = s.entry_side
                out.append(Handle(f"lane:{n}:full", *s.world(a, t["full"], sg * s.side(a, sg, t["full"])),
                                  f"Turning lane, {t['width']:.1f} m wide to {t['full']:.0f} m", value=t["full"]))
                e = t["full"] + t["taper"]
                out.append(Handle(f"lane:{n}:taper", *s.world(a, e, sg * s.side(a, sg, e)),
                                  f"Its taper, {t['taper']:.0f} m", value=t["taper"]))
        for e in s.P.get("elements") or []:
            out += self._element_handles(s, e)
        return out

    @staticmethod
    def _element_handles(s, e) -> List[Handle]:
        from .free_junction import ELEMENTS
        k, name, kind = f"el:{e['id']}", ELEMENTS[e["type"]][0], e["type"]
        if kind == "round":
            x, y = s.c[0] + e["x"], s.c[1] + e["y"]
            return [Handle(k + ":m", x, y, name, "move"),
                    Handle(k + ":r", x + e["radius"], y, f"{name}, radius {e['radius']:.1f} m", value=e["radius"])]
        if kind in ("polygon", "edge"):
            pts = [(s.c[0] + x, s.c[1] + y) for x, y in e["pts"]]
            m = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
            return [Handle(k + ":m", *m, f"Move the {name[0].lower() + name[1:]}", "move")] + \
                [Handle(f"{k}:{i}", *p, "Corner point", "move") for i, p in enumerate(pts)]
        a = s.by_id.get(e.get("arm"))
        if a is None:
            return []
        if kind in ("give_way", "stop", "crossing"):
            v = s.entry_side * sum(s._across(a, e["u"])) / 2 if kind != "crossing" else 0.0
            u = e["u"] + (e["depth"] / 2 if kind == "crossing" else 0.0)
            return [Handle(k + ":m", *s.world(a, u, v), f"{name}, {e['u']:.1f} m from the centre", "move", e["u"])]
        if kind == "arrow":
            return [Handle(k + ":m", *s.world(a, e["u"], e["v"]), name, "move")]
        ends = [Handle(k + ":0", *s.world(a, e["u0"], e["v"]), f"{name}, from {e['u0']:.1f} m", "move", e["u0"]),
                Handle(k + ":1", *s.world(a, e["u1"], e["v"]), f"{name}, to {e['u1']:.1f} m", "move", e["u1"])]
        if "width" in e:
            ends.append(Handle(k + ":w", *s.world(a, (e["u0"] + e["u1"]) / 2, e["v"] + e["width"] / 2),
                               f"{name}, {e['width']:.1f} m wide", value=e["width"]))
        return ends

    def _drag_free(self, key: str, x: float, y: float) -> "Edit":
        from . import free_junction as FJ
        s = self.shape
        what, n, *rest = key.split(":")
        P = json.loads(json.dumps(s.P))
        c = s.c
        if what == "el":
            e = next((q for q in P["elements"] if q["id"] == n), None)
            if e is None:
                raise ValueError("No such element")
            self._drag_element(s, e, rest[0], x, y)
            return self.with_shape(P)
        i = next((j for j, a in enumerate(s.arms) if a["id"] == n), None)
        if i is None:
            raise ValueError(f"No handle {key!r}")
        arm, raw = s.arms[i], next(a for a in P["arms"] if a["id"] == n)
        u, v = s.local(arm, x, y)

        def limit(val, lohi, places=1):
            return round(min(max(val, lohi[0]), lohi[1]), places)
        if what == "arm":
            d = math.hypot(x - c[0], y - c[1])
            if d < 5.0:
                raise ValueError("Drag it away from the centre")
            raw["length"] = limit(d, FJ.LENGTHS)
            if arm.get("src") != "ours":
                raw["bearing_deg"], raw["src"] = round(math.degrees(math.atan2(y - c[1], x - c[0])), 3), "click"
        elif what in ("in", "out"):
            sg = s.entry_side if what == "in" else -s.entry_side
            raw["entry" if what == "in" else "exit"] = limit(sg * v, FJ.WIDTHS, 2)
        elif what == "corner":
            # the middle of the arc is on the corner's bisector, r (1 / sin(phi / 2) - 1) from where the edges meet
            b = s.arms[(i + 1) % len(s.arms)]
            raw0 = dict(s.P, arms=[dict(a, r=0.0) if a["id"] == n else a for a in s.P["arms"]])
            X = FJ.Shape(c, raw0, self.al).corner(i)[3]
            gap = (b["b"] - arm["b"]) % (2 * math.pi)
            k = 1 / math.sin(min(gap, 2 * math.pi - gap) / 2) - 1
            if k < 1e-3:
                raise ValueError("These arms run straight through: there is no corner")
            m = (math.cos(arm["b"]) + math.cos(b["b"]), math.sin(arm["b"]) + math.sin(b["b"]))
            along = ((x - X[0]) * m[0] + (y - X[1]) * m[1]) / math.hypot(*m)
            raw["r"] = limit(along / k, FJ.RADII)
        elif what == "lane":
            t = raw["turn_lane"]
            if rest[0] == "full":
                t["full"] = limit(u, (5.0, 300.0))
                t["width"] = limit(s.entry_side * v - raw["entry"], (0.5, 15.0))
            else:
                t["taper"] = limit(u - t["full"], (1.0, 300.0))
        else:
            raise ValueError(f"No handle {key!r}")
        return self.with_shape(P)

    @staticmethod
    def _drag_element(s, e: dict, part: str, x: float, y: float) -> None:
        dx, dy = round(x - s.c[0], 3), round(y - s.c[1], 3)
        if e["type"] == "round":
            if part == "m":
                e["x"], e["y"] = dx, dy
            else:
                e["radius"] = round(min(max(math.hypot(dx - e["x"], dy - e["y"]), 0.3), 100.0), 1)
            return
        if "pts" in e:
            if part == "m":
                n = len(e["pts"])
                mx, my = sum(p[0] for p in e["pts"]) / n, sum(p[1] for p in e["pts"]) / n
                e["pts"] = [[round(px + dx - mx, 3), round(py + dy - my, 3)] for px, py in e["pts"]]
            else:
                e["pts"][int(part)] = [dx, dy]
            return
        a = s.by_id[e["arm"]]
        if part == "m" and s.nearest(x, y)["id"] != a["id"]:     # taken across to another arm
            a = s.nearest(x, y)
            e["arm"] = a["id"]
        u, v = s.local(a, x, y)
        if part == "m":
            e["u"] = round(max(u - (e["depth"] / 2 if e["type"] == "crossing" else 0.0), 0.5), 2)
            if e["type"] == "arrow":
                e["v"] = round(v, 2)
        elif part == "w":
            e["width"] = round(min(max(2 * abs(v - e["v"]), 0.3), 40.0), 1)
        else:
            k, other = ("u0", "u1") if part == "0" else ("u1", "u0")
            lo = max(e.get("width", 0.5), 0.5)
            e[k] = round(min(max(u, 0.0), e[other] - lo) if k == "u0" else max(u, e[other] + lo), 2)
            e["v"] = 0.0 if abs(v) < 0.25 else round(v, 2)       # settles on the arm's centre line

    def set_value(self, key: str, value: float) -> "Edit":
        """A handle's value typed in (corner radii, widths and lengths of a junction of any shape)."""
        if self.kit != "FREE":
            raise ValueError("Type this value in the properties table")
        from . import free_junction as FJ
        value = float(value)
        if not math.isfinite(value) or value < 0:
            raise ValueError("Give a value of 0 or more")
        P = json.loads(json.dumps(self.shape.P))
        what, n, *rest = key.split(":")
        if what == "el":
            e = next(q for q in P["elements"] if q["id"] == n)
            k = {"m": "u", "r": "radius", "w": "width", "0": "u0", "1": "u1"}.get(rest[0])
            if k not in e:
                raise ValueError("This handle has no value to type")
            e[k] = value
            if "u0" in e and e["u1"] - e["u0"] < 0.5:
                raise ValueError("It would end before it starts")
            if k in ("radius", "width") and value < 0.3:
                raise ValueError("At least 0.3 m")
        else:
            a = next(q for q in P["arms"] if q["id"] == n)
            if what == "lane":
                a["turn_lane"][rest[0]] = max(value, 1.0)
            else:
                k, (lo, hi) = {"arm": ("length", FJ.LENGTHS), "in": ("entry", FJ.WIDTHS), "out": ("exit", FJ.WIDTHS),
                               "corner": ("r", FJ.RADII)}[what]
                if not lo <= value <= hi:
                    raise ValueError(f"Between {lo:g} and {hi:g} m")
                a[k] = value
        return self.with_shape(P)

    # ------------------------------------------------------------------ fitting to a plan
    def fit(self, lines: Sequence[Sequence[Pt]], reach: float = 6.0) -> Tuple["Edit", Dict[str, Tuple[float, float]]]:
        """Kerb returns with the radius that lies closest to existing linework. Returns the new Edit and, for each
        corner fitted, (R2, mean distance to the lines). A corner more than `reach` m from any line is left alone,
        and so is one with a corner island, whose return is set by the turning roadway."""
        g, found, e = self.item("guides"), {}, self
        if self.kit == "FREE":
            return self._fit_free(lines, reach)
        if g is None:
            return self, found
        slip = self._full(g).get("slip") or {}
        curves = self.returns()
        for corner, pts in curves.items():
            if slip.get(corner):
                continue
            m = _middle(pts)
            near = [(a, b) for ln in lines for a, b in zip(ln, ln[1:]) if _segment_distance(m, a, b) < 60.0]
            if not near:
                continue

            r, miss = self._closest(lambda r, c=corner: self.set_return(c, r).returns()[c], near, *R2_RANGE)
            if miss <= reach:
                e = e.set_return(corner, r)
                found[corner] = (r, round(miss, 2))
        return e, found

    @staticmethod
    def _closest(curve, near, lo: float, hi: float) -> Tuple[float, float]:
        """The radius in [lo, hi] whose curve lies nearest the segments, and its mean distance from them."""
        def cost(r):
            c = curve(r)
            c = c[:: max(1, len(c) // 24)]
            return sum(min(_segment_distance(p, a, b) for a, b in near) for p in c) / len(c)
        step = (hi - lo) / 18
        best = min((lo + step * i for i in range(19)), key=cost)
        a, b, k = max(best - 1.02 * step, lo), min(best + 1.02 * step, hi), (math.sqrt(5) - 1) / 2
        while b - a > 0.05:
            p, q = b - k * (b - a), a + k * (b - a)
            a, b = (a, q) if cost(p) < cost(q) else (p, b)
        r = round((a + b) / 2, 1)
        return r, cost(r)

    def _fit_free(self, lines, reach: float):
        """Corner radii of a junction of any shape, keyed by the arm each corner follows."""
        from .free_junction import Shape
        s, found, P = self.shape, {}, json.loads(json.dumps(self.shape.P))
        for i, a in enumerate(s.arms):
            gap = (s.arms[(i + 1) % len(s.arms)]["b"] - a["b"]) % (2 * math.pi)
            if len(s.arms) < 2 or abs(gap - math.pi) < math.radians(5):
                continue
            m = s.corner(i)[3]
            near = [(p, q) for ln in lines for p, q in zip(ln, ln[1:]) if _segment_distance(m, p, q) < 60.0]
            if not near:
                continue

            def curve(r, i=i, n=a["id"]):
                return Shape(s.c, dict(P, arms=[dict(x, r=r) if x["id"] == n else x for x in P["arms"]]),
                             self.al).corner(i)[0]
            r, miss = self._closest(curve, near, 1.0, 60.0)
            if miss <= reach:
                next(x for x in P["arms"] if x["id"] == a["id"])["r"] = r
                found[a["id"]] = (r, round(miss, 2))
        return (self.with_shape(P) if found else self), found


def convert(pl: J.Placement, kit: str, params: dict, new_kit: str, al) -> Tuple[J.Placement, dict]:
    """(placement, parameters) to place new_kit where a junction of another type stands: a roundabout takes the
    minor road as an arm, and the minor road comes from a roundabout's first arm that is not our road."""
    if pl.role == "minor" and new_kit in ("RBT", "FREE"):
        raise ValueError("Our road joins another road here: this type goes on our own road")
    x, y, _ = al.point_at(pl.station)
    if new_kit == "FREE":
        return _to_free(pl, kit, params, al, x, y)
    if kit == "FREE":
        arm = next((a for a in params.get("arms") or [] if a.get("src") != "ours"), None)
        if arm is None:
            raise ValueError("The junction has no arm besides our road: no minor road to keep")
        pl, kit, params = replace(pl, bearing=math.radians(arm["bearing_deg"])), "", {}
        if new_kit != "RBT":
            return pl, {}
    if new_kit == "RBT":
        half = float(params.get("minor_width") or 7.0) / 2
        arms = [{"bearing_deg": round(math.degrees(pl.bearing), 2), "src": "click", "half": half}]
        return replace(J.place_roundabout(al, x, y), junction_id=pl.junction_id), {"arms": arms}
    if kit == "RBT":
        full = dict(J.load_templates()["pieces"]["roundabout"]["params"], **params)
        arm = next((a for a in J.roundabout_arms(al, pl, full) if a["src"] != "ours"), None)
        if arm is None:
            raise ValueError("The roundabout has no arm besides our road: no minor road to keep")
        return replace(pl, role="main", bearing=arm["bearing"], scale=1.0), {}
    return pl, {}


def _to_free(pl: J.Placement, kit: str, params: dict, al, x: float, y: float) -> Tuple[J.Placement, dict]:
    """A standard junction as a shape to change freely: its roads, widths and corner radii, with a give way line
    on the side roads and the splitter island where it had one."""
    from . import free_junction as FJ
    if kit == "RBT":
        full = dict(J.load_templates()["pieces"]["roundabout"]["params"], **params)
        sides = [a["bearing"] for a in J.roundabout_arms(al, pl, full) if a["src"] != "ours"]
    else:
        sides = [pl.bearing] + ([pl.bearing + math.pi] if kit == "SIG" else [])
    new, P = J.place_free(al, x, y, sides, junction_id=pl.junction_id)
    half = float(params.get("minor_width") or 7.0) / 2
    e = pl.frame(al).u_edge if kit != "RBT" else 3.5
    for a in P["arms"]:
        if a["src"] == "ours":
            continue
        a["entry"] = a["exit"] = half
        P["elements"].append({"id": FJ.new_id(P["elements"], "e"), "type": "give_way", "arm": a["id"],
                              "u": round(e + 0.7, 2)})
        if kit in J.JUNCTION_KITS:
            P["elements"].append(dict(FJ.ELEMENTS["splitter"][2], id=FJ.new_id(P["elements"], "e"), type="splitter",
                                      arm=a["id"], u0=round(e + 2.0, 2), u1=round(e + 14.0, 2)))
    if kit in J.JUNCTION_KITS:
        for a in P["arms"]:
            a["r"] = round(J.return_r2(dict(J.load_templates()["pieces"]["guides"]["params"], **params), "other"), 1)
    return new, P
