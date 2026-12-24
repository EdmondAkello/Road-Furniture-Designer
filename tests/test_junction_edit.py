"""Junctions changed by their handles, fitted to linework, and swapped for another type."""
import math

import pytest

from rfd import junctions as J
from rfd.alignment import Alignment
from rfd.junction_edit import R2_RANGE, Edit, Item, convert

T = J.load_templates()


def straight():
    return Alignment.from_polyline("M", [(0, 0), (600, 0)])


def edit(kit, angle=90, side=1, al=None, params=None):
    al = al or straight()
    if kit == "RBT":
        pl = J.place_roundabout(al, 300, 0)
        items = [Item("0", "roundabout", "", {"arms": [{"bearing_deg": 80.0, "src": "click", "half": 3.5}]})]
    else:
        b = math.radians(angle) * side
        pl = J.place(al, 300, 0.4, 300 + 30 * math.cos(b), 30 * math.sin(b))
        items = [Item(str(i), it["piece"], it.get("corner", ""), dict(it.get("params") or {}, **(params or {})))
                 for i, it in enumerate(J.kit_items(T, kit))]
    return Edit(al, pl, kit, items, T)


def handle(e, key):
    return next(h for h in e.handles() if h.key == key)


ALL = [(k, a, s) for k in J.JUNCTION_KITS + ("SIG", "ACCESS", "RBT") for a in (90, 70, 115) for s in (1, -1)]


@pytest.mark.parametrize("kit,angle,side", ALL)
def test_a_handle_dropped_where_it_is_changes_nothing(kit, angle, side):
    e = edit(kit, angle, side)
    for h in e.handles():
        again = handle(e.drag(h.key, h.x, h.y), h.key)
        assert math.hypot(again.x - h.x, again.y - h.y) < 0.12, h


@pytest.mark.parametrize("kit,angle,side", ALL)
def test_a_dragged_handle_comes_to_the_pointer_and_every_piece_builds(kit, angle, side):
    """Each handle pulled 3 m further out the way it can move."""
    e = edit(kit, angle, side)
    for h in e.handles():
        F = e.F
        if h.key == "move":
            to = (h.x + 3 * F.t[0], h.y + 3 * F.t[1])
        elif h.key == "turn" or h.key.startswith("arm:"):
            to = (h.x + 3, h.y)
        elif h.key.startswith("radius:"):
            m = handle(e.set_return(h.key[7:], 14.0), h.key)
            to = (m.x, m.y)
        elif h.key == "width":
            to = (h.x + F.left[0], h.y + F.left[1])
        elif h.key in ("nose", "tail", "length"):
            to = (h.x + 3 * F.d[0], h.y + 3 * F.d[1])
        elif h.key in ("icd", "centre"):
            r = math.hypot(h.x - F.p0[0], h.y - F.p0[1])
            to = (h.x + (h.x - F.p0[0]) / r, h.y + (h.y - F.p0[1]) / r)
        else:
            sg = -F.sigma * (-1 if h.key.startswith("lane") else 1)
            to = (h.x + 3 * sg * F.t[0], h.y + 3 * sg * F.t[1])
        new = e.drag(h.key, *to)
        got = handle(new, h.key)
        tol = 1.5 if h.kind == "turn" else 0.3          # a turned arm keeps its length, so it only points there
        assert math.hypot(got.x - to[0], got.y - to[1]) < tol, (h, to, got)
        assert new.changed(e) and len(new.build()) == len([i for i in e.items if i.piece != "approach_splay"])


def test_each_corner_has_its_own_radius():
    e = edit("C")
    new = e.set_return("left_turn", 20.0)
    a, b = e.returns(), new.returns()
    assert b["other"] == a["other"] and J.length(b["left_turn"]) > 1.5 * J.length(a["left_turn"])
    assert [i.piece for i in new.changed(e)] == ["guides"]


def test_moving_the_splitter_takes_the_centre_line_and_flare_along():
    e = edit("C")
    h = handle(e, "nose")
    new = e.drag("nose", h.x, h.y + 2.0)
    sp, cl, g = new.item("splitter_teardrop"), new.item("minor_centre_line"), new.item("guides")
    assert new.value(sp, "start") == 4.0 and new.value(sp, "end") == 24.0
    assert new.value(cl, "start") == 24.0 and g.params["minor_flare"]["to"] == 24.0 and g.params["nose"] == 4.0
    assert e.item("guides").params["minor_flare"]["to"] == 22.0        # the first edit is untouched


def test_the_ghost_island_follows_its_widening():
    e = edit("A-1")
    b, t = e.value(e.item("main_widening"), "to"), e.value(e.item("ghost_island"), "full")
    h = handle(e, "island")
    new = e.drag("island", h.x - e.F.sigma * 10 * e.F.t[0], h.y)
    assert new.value(new.item("main_widening"), "to") == pytest.approx(b + 10, abs=0.1)
    assert new.value(new.item("ghost_island"), "full") == pytest.approx(t + 10, abs=0.1)


def test_limits():
    e = edit("C")
    assert e.set_return("other", 500).item("guides").params["r2_other"] == R2_RANGE[1]
    with pytest.raises(ValueError):
        e.drag("turn", 400, 0.5)                        # along the main road
    with pytest.raises(ValueError):
        e.drag("move", 900, 0)
    r = edit("RBT")
    small = r.drag("icd", 300, 1)
    assert small.value(small.item("roundabout"), "icd") >= 18.0


@pytest.mark.parametrize("angle,side", [(90, 1), (75, -1), (110, 1)])
def test_fit_finds_the_radii_of_existing_kerbs(angle, side):
    made = edit("C", angle, side).set_return("left_turn", 17.0).set_return("other", 7.5)
    found, got = edit("C", angle, side).fit(list(made.returns().values()))
    assert got["left_turn"][0] == pytest.approx(17.0, abs=0.6) and got["other"][0] == pytest.approx(7.5, abs=0.6)
    assert max(m for _, m in got.values()) < 0.1
    assert found.item("guides").params["r2_left_turn"] == got["left_turn"][0]


def test_fit_leaves_a_junction_without_linework_nearby():
    e = edit("C")
    assert e.fit([[(0, 500), (600, 500)]]) == (e, {}) or e.fit([[(0, 500), (600, 500)]])[1] == {}


def test_swap_to_a_roundabout_and_back_keeps_the_minor_road():
    al = straight()
    e = edit("C", 75, al=al)
    pl, prm = convert(e.pl, "C", {}, "RBT", al)
    assert pl.role == "roundabout" and pl.junction_id == e.pl.junction_id
    back, prm2 = convert(pl, "RBT", prm, "B", al)
    assert back.role == "main" and back.bearing == pytest.approx(e.pl.bearing, abs=1e-3) and prm2 == {}


def test_an_island_of_any_length_builds():
    """(end - widest) / (end - widest) can round to just over 1."""
    for i in range(200):
        for p in J.teardrop(2.0, 9.0, 20.0 + i * 0.07, 3.4, 0.75):
            assert all(isinstance(v, float) for v in p)
