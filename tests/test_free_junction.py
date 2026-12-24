"""Junctions of any shape: arms, corners and elements."""
import math
import random

import pytest

from rfd import free_junction as FJ
from rfd import junctions as J
from rfd.alignment import Alignment
from rfd.junction_edit import Edit, Item, convert

T = J.load_templates()
SHAPED = [k for k, v in FJ.ELEMENTS.items() if v[1] in ("arm", "point")]


def road(pts=((0, 0), (600, 0))):
    return Alignment.from_polyline("M", list(pts))


def edit(bearings=(90,), al=None, drive="L", params=None):
    al = al or road()
    pl, P = J.place_free(al, 300, 0, [math.radians(b) for b in bearings], drive)
    return Edit(al, pl, "FREE", [Item("0", "free_junction", "", dict(P, **(params or {}))), Item("1", "splays")], T)


def ring_area(e):
    """The pavement enclosed by the outline, its arm ends closed."""
    return J.area([p for line in e.shape.outline() for p in line])


def test_a_t_junction_by_hand():
    e = edit((90,))
    s = e.shape
    assert [round(math.degrees(a["b"])) for a in s.arms] == [0, 90, 180] and len(s.outline()) == 3
    pts, u0, u1, mid = s.corner(0)
    assert u0 == pytest.approx(13.5) and u1 == pytest.approx(13.5)                  # 3.5 m edges and a 10 m radius
    assert pts[0] == pytest.approx((313.5, 3.5)) and pts[-1] == pytest.approx((303.5, 13.5))
    k = 10 * (1 - math.sqrt(0.5))
    assert mid == pytest.approx((303.5 + k, 3.5 + k))
    # 80 x 7 of main road, 36.5 x 7 of side road and two corners of (1 - pi / 4) r2
    assert ring_area(e) == pytest.approx(80 * 7 + 36.5 * 7 + 2 * (1 - math.pi / 4) * 100, abs=0.5)


def test_random_shapes_build_with_joined_edges():
    """Any number of arms at least 12 degrees apart: finite geometry, edges that start and end on the arms."""
    rnd = random.Random(4)
    for _ in range(300):
        n = rnd.randint(1, 7)
        b = sorted(rnd.uniform(0, 360) for _ in range(n))
        if any((q - p) % 360 < 12 for p, q in zip(b, b[1:] + b[:1])) and n > 1:
            continue
        arms = []
        for x in b:
            a = FJ.make_arm(arms, math.radians(x))
            a.update(entry=rnd.uniform(2.5, 9), exit=rnd.uniform(2.5, 9), r=rnd.choice([0, 3, 12, 30]))
            if rnd.random() < 0.3:
                a["turn_lane"] = {"width": 3.0, "full": 30.0, "taper": 20.0}
            arms.append(a)
        s = FJ.Shape((5.0, -7.0), {"drive": rnd.choice("LR"), "arms": arms})
        far, lines = s.reach(), s.outline()
        assert len(lines) == n
        for i, line in enumerate(lines):
            assert all(math.isfinite(v) for p in line for v in p)
            j = (i + 1) % n
            assert s.local(s.arms[i], *line[0])[0] == pytest.approx(far[i])
            assert s.local(s.arms[j], *line[-1])[0] == pytest.approx(far[j])


def test_the_corner_arc_is_tangent_to_both_edges():
    for gap in (40, 75, 120, 165, 200, 260, 320):
        arms = [dict(FJ.ARM, id="a1", bearing_deg=20.0, r=12.0, exit=4.0),
                dict(FJ.ARM, id="a2", bearing_deg=20.0 + gap, entry=5.0)]
        pts, *_ = FJ.Shape((0, 0), {"arms": arms}).corner(0)
        for p, q, b in ((pts[0], pts[1], 20.0), (pts[-1], pts[-2], 20.0 + gap)):
            along = math.degrees(math.atan2(q[1] - p[1], q[0] - p[0])) - b
            assert abs(math.remainder(along, 180)) < 3.0, gap                       # half a chord's turn


def test_the_other_side_of_the_road_mirrors_the_markings():
    out = {}
    for drive in "LR":
        s = edit((90,), drive=drive).shape
        arm = next(a for a in s.arms if a["src"] == "click")
        P = FJ.add_element(s, "stop", 300, 14)
        (_c, pts, _), = FJ.Shape(s.c, P).parts(P["elements"][0])
        out[drive] = sorted(s.local(arm, *p)[1] for p in pts)
    assert out["L"] == pytest.approx([-3.5, 0]) and out["R"] == pytest.approx([0, 3.5])


def test_arrows_point_with_the_traffic_and_turn_the_right_way():
    s = edit((90,)).shape                               # the side road leaves north; traffic keeps left
    for kind, turn in (("left", -1), ("right", 1)):     # driving south, left is east
        P = FJ.add_element(s, "arrow", 301.75, 20, {"kind": kind})
        assert P["elements"][0]["v"] == pytest.approx(-1.75)
        (_c, pts, _), = FJ.Shape(s.c, P).parts(P["elements"][0])
        tip = min(pts, key=lambda p: p[1])
        assert max(p[1] for p in pts) - tip[1] > 3 and (tip[0] - 301.75) * -turn > 0.5
    away = FJ.add_element(s, "arrow", 298.25, 20, {"kind": "straight"})
    (_c, pts, _), = FJ.Shape(s.c, away).parts(away["elements"][0])
    assert max(p[1] for p in pts) == pytest.approx(20, abs=0.01)                     # outbound: its tip is outwards


def test_a_crossing_leaves_a_gap_and_a_line_stops_at_an_island():
    s = edit((90,)).shape
    P = FJ.add_element(s, "splitter", 300, 10)
    P = FJ.add_element(FJ.Shape(s.c, P), "crossing", 300, 14)
    P = FJ.add_element(FJ.Shape(s.c, P), "give_way", 300, 13)
    s2 = FJ.Shape(s.c, P)
    arm = next(a for a in s2.arms if a["src"] == "click")
    vs = [s2.local(arm, *p)[1] for _c, pts, _ in s2.parts(P["elements"][1]) for p in pts]
    assert vs and min(abs(v) for v in vs) >= 1.0
    gw = [s2.local(arm, *p)[1] for _c, pts, _ in s2.parts(P["elements"][2]) for p in pts]
    assert max(gw) == pytest.approx(-1.0) and -3.5 <= min(gw) < -3.2


@pytest.mark.parametrize("drive", ["L", "R"])
@pytest.mark.parametrize("bearings", [(90,), (60, 250), (35, 100, 200)])
def test_every_handle_of_every_element_drags(drive, bearings):
    e = edit(bearings, drive=drive)
    for i, kind in enumerate(SHAPED):
        a = e.shape.arms[i % len(e.shape.arms)]
        e = e.with_shape(FJ.add_element(e.shape, kind, *e.shape.world(a, 18.0 + i, 0.5)))
    e = e.with_shape(FJ.add_drawn(e.shape, "polygon", [(310, 20), (316, 20), (313, 26)]))
    e = e.with_shape(FJ.add_drawn(e.shape, "edge", [(280, 30), (285, 40)]))
    assert len({h.key for h in e.handles()}) == len(e.handles())
    for h in e.handles():
        same = {q.key: q for q in e.drag(h.key, h.x, h.y).handles()}[h.key]
        assert math.hypot(same.x - h.x, same.y - h.y) < 0.3, h
        if h.key.startswith("corner:") and h.value is not None:
            i = next(i for i, a in enumerate(e.shape.arms) if a["id"] == h.key[7:])
            b = e.shape.arms
            if abs(math.remainder(b[(i + 1) % len(b)]["b"] - b[i]["b"], 2 * math.pi)) > math.radians(170):
                continue                                # nearly straight through: hardly any corner to drag
        new = e.drag(h.key, h.x + 1.5, h.y + 1.0)
        assert new.build(), h
        if h.kind == "move" and h.key.count(":") == 2 and h.value is None:
            got = {q.key: q for q in new.handles()}[h.key]
            assert math.hypot(got.x - h.x - 1.5, got.y - h.y - 1.0) < 0.05, h


def test_a_corner_dragged_to_a_point_passes_through_it():
    e = edit((70,))
    h = next(h for h in e.handles() if h.key.startswith("corner:"))
    big = e.set_value(h.key, 25.0)
    to = {q.key: q for q in big.handles()}[h.key]
    got = {q.key: q for q in e.drag(h.key, to.x, to.y).handles()}[h.key]
    assert got.value == pytest.approx(25.0, abs=0.1)


def test_typed_values_are_checked():
    e = edit((90,))
    h = {q.key: q for q in e.handles()}
    k = next(k for k in h if k.startswith("in:"))
    assert {q.key: q for q in e.set_value(k, 6.25).handles()}[k].value == 6.25
    for bad in (-1, float("nan"), 500):
        with pytest.raises(ValueError):
            e.set_value(k, bad)


def test_removing_an_arm_takes_its_elements():
    e = edit((90, 200))
    s = e.shape
    arm = next(a for a in s.arms if a["src"] == "click")
    P = FJ.add_element(s, "stop", *s.world(arm, 15))
    Q = FJ.remove(P, f"arm:{arm['id']}")
    assert len(Q["arms"]) == len(P["arms"]) - 1 and Q["elements"] == [] and len(P["elements"]) == 1
    assert FJ.remove(P, "el:e1:m")["elements"] == []


def test_our_arms_follow_the_road_when_it_moves():
    al = road([(0, 0), (300, 0), (600, 60)])
    pl, P = J.place_free(al, 150, 0, [math.pi / 2])
    e = Edit(al, pl, "FREE", [Item("0", "free_junction", "", P)], T)
    moved = e.drag("move", 480, 36)
    ours = [math.degrees(a["b"]) % 180 for a in moved.shape.arms if a["src"] == "ours"]
    assert ours == pytest.approx([math.degrees(math.atan2(60, 300))] * 2, abs=0.2)
    assert [a["b"] for a in moved.shape.arms if a["src"] == "click"] == pytest.approx([math.pi / 2])


def test_a_saved_shape_comes_back_turned():
    e = edit((60, 200))
    s = e.shape
    P = FJ.add_drawn(FJ.Shape(s.c, FJ.add_element(s, "round", 305, 2)), "polygon", [(310, 20), (316, 20), (313, 26)])
    d = FJ.to_file(FJ.Shape(s.c, P), "mine")
    Q = FJ.from_file(d, s.arms[0]["b"])
    a, _ = FJ.build(s.c, P)
    b, _ = FJ.build(s.c, Q)
    assert len(a) == len(b)
    for (ca, pa, _), (cb, pb, _) in zip(sorted(a, key=str), sorted(b, key=str)):
        assert ca == cb and all(math.hypot(p[0] - q[0], p[1] - q[1]) < 0.02 for p, q in zip(pa, pb))
    for bad in ({}, {"schema": FJ.SCHEMA}, {"schema": FJ.SCHEMA, "shape": {"arms": [{}]}},
                {"schema": FJ.SCHEMA, "shape": {"arms": [], "elements": [{"type": "bomb"}]}}):
        with pytest.raises(ValueError):
            FJ.from_file(bad, 0.0)


@pytest.mark.parametrize("kit", ["A-1", "C", "SIG", "RBT"])
def test_a_standard_type_becomes_a_shape_to_change(kit):
    al = road()
    if kit == "RBT":
        pl, prm = J.place_roundabout(al, 300, 0), {"arms": [{"bearing_deg": 75.0, "src": "click", "half": 3.5}]}
    else:
        pl, prm = J.place(al, 300, 0, 310, 40), {}
    new, P = convert(pl, kit, prm, "FREE", al)
    assert new.junction_id == pl.junction_id and len(P["arms"]) == (4 if kit == "SIG" else 3)
    parts, q = FJ.build((300, 0), P, al)
    assert {c for c, *_ in parts} >= {"JEDGE", "TM07"} and (q["kerb_m"] > 0) == (kit in J.JUNCTION_KITS)
    back, _ = convert(new, "FREE", P, "C", al)
    want = math.radians(75) if kit == "RBT" else pl.bearing
    assert back.bearing == pytest.approx(want, abs=1e-3)
