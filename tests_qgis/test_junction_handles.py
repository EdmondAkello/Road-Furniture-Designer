"""A project from a QGIS line, and junctions reshaped, swapped and fitted, on Qt5 and Qt6."""
import math
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "qgis_plugin"))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(__file__))

import pytest  # noqa: E402
from qgis.core import QgsApplication, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsRectangle, QgsVectorLayer  # noqa: E402

if QgsApplication.instance() is None:
    _app = QgsApplication([], True)
    _app.initQgis()

from qgis.PyQt.QtCore import QEvent, QPoint, Qt  # noqa: E402
from qgis.gui import QgsMapMouseEvent  # noqa: E402

from test_dock_layout import _iface  # noqa: E402

E0, N0 = 257000.0, 9857000.0
KEEP = []                           # docks and canvases live to the end: Qt aborts when they go in the wrong order


def lines(shapes, name="Roads", crs="EPSG:21037"):
    lyr = QgsVectorLayer(f"LineString?crs={crs}&field=name:string", name, "memory")
    fs = []
    for n, pts in shapes:
        f = QgsFeature(lyr.fields())
        f.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(E0 + x, N0 + y) for x, y in pts]))
        f["name"] = n
        fs.append(f)
    lyr.dataProvider().addFeatures(fs)
    QgsProject.instance().addMapLayer(lyr)
    return lyr


@pytest.fixture
def dock(tmp_path):
    from road_furniture_designer.dock import RsdDock
    QgsProject.instance().clear()
    iface, win = _iface()
    d = RsdDock(iface, win)
    d.canvas, d.win = iface.mapCanvas(), win
    KEEP.append((d, iface, win))
    lyr = lines([("Main", [(0, 0), (600, 0)]), ("Side", [(300, 0), (330, 200)]), ("Far", [(0, 900), (600, 900)])])
    st = d.create_from_line(str(tmp_path / "p.gpkg"), lyr, "R5", "R7")
    assert st is not None
    d.canvas.setDestinationCrs(lyr.crs())
    d.canvas.resize(900, 600)
    d.canvas.setExtent(QgsRectangle(E0 + 210, N0 - 40, E0 + 390, N0 + 80))
    yield d
    d.btn_jshape.setChecked(False)
    d.canvas.unsetMapTool(d.canvas.mapTool()) if d.canvas.mapTool() else None
    QgsProject.instance().clear()


def place(d, kit):
    d.cmb_jtype.setCurrentIndex(d.cmb_jtype.findData(kit))
    d.jn_tool.click(QgsPointXY(E0 + 300, N0 + 0.5))
    if kit == "RBT":
        return d.jn_tool.place_roundabout()
    return d.jn_tool.click(QgsPointXY(E0 + 306, N0 + 40))


def event(d, kind, x, y):
    t = {"Press": QEvent.Type.MouseButtonPress, "Move": QEvent.Type.MouseMove, "Release": QEvent.Type.MouseButtonRelease}[kind]
    b = Qt.MouseButton.LeftButton
    p = d.canvas.getCoordinateTransform().transform(QgsPointXY(x, y))
    e = QgsMapMouseEvent(d.canvas, t, QPoint(round(p.x()), round(p.y())), b, b, Qt.KeyboardModifier.NoModifier)
    getattr(d.sh_tool, f"canvas{kind}Event")(e)


def drag(d, key, dx, dy):
    h = next(h for h in d.sh_tool.edit.handles() if h.key == key)
    event(d, "Press", h.x, h.y)
    assert d.sh_tool.key == key
    event(d, "Move", h.x + dx, h.y + dy)
    event(d, "Release", h.x + dx, h.y + dy)


def shapes(d, jid):
    return sorted(f.geometry().asWkt(2) for f in d.store.junctions.layer.getFeatures() if f["junction_id"] == jid)


def test_a_road_line_makes_a_project(dock):
    st = dock.store
    assert st.al.name == "Main" and st.al.length == pytest.approx(600, abs=0.01)
    assert [a.name for a in st.junctions.others()] == ["Side"]                  # the far road is not one of its side roads
    assert st.al.edges.offset("ETW", "L", 300.0) == pytest.approx(3.5) and st.signs.crs().authid() == "EPSG:21037"
    from road_furniture_designer.store import SignStore
    assert SignStore.open(st.gpkg).al.length == pytest.approx(600, abs=0.01)     # and it opens again


def test_the_selected_lines_joined_are_the_road(tmp_path):
    from road_furniture_designer.roadline import metric_crs, our_road
    lyr = lines([("A", [(0, 0), (100, 0)]), ("B", [(200, 10), (100, 0)]), ("C", [(0, 500), (900, 500)])])
    assert our_road(lyr, metric_crs(lyr))[0] == "C"
    ids = [f.id() for f in lyr.getFeatures()]
    lyr.selectByIds(ids[:2])
    name, pts = our_road(lyr, metric_crs(lyr))
    assert name in ("A", "B") and len(pts) == 3
    lyr.selectByIds([ids[0], ids[2]])
    with pytest.raises(ValueError, match="do not join"):
        our_road(lyr, metric_crs(lyr))


def test_a_web_map_layer_goes_to_its_utm_zone(tmp_path):
    from road_furniture_designer.roadline import layer_lines, metric_crs, our_road
    lyr = QgsVectorLayer("LineString?crs=EPSG:4326", "wgs", "memory")
    f = QgsFeature()
    f.setGeometry(QgsGeometry.fromWkt("LineString (36.80 -1.30, 36.81 -1.30)"))
    lyr.dataProvider().addFeatures([f])
    crs = metric_crs(lyr)
    assert crs.authid() == "EPSG:32737" and len(layer_lines(lyr, crs)) == 1
    (x0, _), (x1, _) = our_road(lyr, crs)[1]
    assert x1 - x0 == pytest.approx(1113, abs=3)


def test_the_minor_road_snaps_to_the_side_line(dock):
    jid = place(dock, "C")
    j = dock.store.junctions.edit_of(jid)
    assert math.degrees(j.pl.bearing) == pytest.approx(math.degrees(math.atan2(200, 30)), abs=0.1)


@pytest.mark.parametrize("kit", ["C", "A-1", "RBT", "SIG", "ACCESS"])
def test_every_handle_drags_and_undoes(dock, kit):
    jid = place(dock, kit)
    dock.btn_jshape.setChecked(True)
    dock.canvas.setExtent(QgsRectangle(E0 + 100, N0 - 80, E0 + 500, N0 + 187))
    assert dock.sh_tool.select(jid)
    for h in dock.sh_tool.edit.handles():
        before = shapes(dock, jid)
        drag(dock, h.key, 4.0, 5.0)
        assert shapes(dock, jid) != before, h.key
        assert len({f["piece_uuid"] for f in dock.store.junctions.layer.getFeatures()}) == len(dock.sh_tool.edit.items)
        dock.store.undo()
        assert shapes(dock, jid) == before, h.key
        dock.sh_tool.select(jid)


def test_clicking_picks_a_junction_and_escape_gives_a_drag_up(dock):
    jid = place(dock, "C")
    dock.btn_jshape.setChecked(True)
    dock.sh_tool.select(None)
    p = dock.store.junctions.edit_of(jid).returns()["other"][3]
    event(dock, "Press", *p)
    assert dock.sh_tool.edit is not None and dock._selected_junction() == jid
    before = shapes(dock, jid)
    h = next(h for h in dock.sh_tool.edit.handles() if h.key == "turn")
    event(dock, "Press", h.x, h.y)
    event(dock, "Move", h.x + 10, h.y)
    from qgis.PyQt.QtGui import QKeyEvent
    dock.sh_tool.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier))
    event(dock, "Release", h.x + 10, h.y)
    assert shapes(dock, jid) == before and dock.sh_tool.edit is not None


def test_swap_to_a_roundabout_and_back(dock):
    jid = place(dock, "C")
    b = dock.store.junctions.edit_of(jid).pl.bearing
    dock._select_junction(jid)
    dock.cmb_jtype.setCurrentIndex(dock.cmb_jtype.findData("RBT"))
    dock.swap_junction()
    j = {x["id"]: x for x in dock.store.junctions.junctions()}[jid]
    assert j["kit"] == "RBT" and j["rbt"]["n_arms"] == 3
    signs = {f["sign_code"] for f in dock.store.signs.getFeatures()}
    assert "R2" in signs and not signs & {"W2"}
    dock._select_junction(jid)
    dock.cmb_jtype.setCurrentIndex(dock.cmb_jtype.findData("B"))
    dock.swap_junction()
    e = dock.store.junctions.edit_of(jid)
    assert e.kit == "B" and e.pl.bearing == pytest.approx(b, abs=1e-3)
    dock.store.undo()
    dock.store.undo()
    assert dock.store.junctions.edit_of(jid).kit == "C"


def test_fit_to_existing_kerbs(dock):
    jid = place(dock, "C")
    made = dock.store.junctions.edit_of(jid).set_return("left_turn", 16.0)
    kerbs = lines([("k", [(x - E0, y - N0) for x, y in p]) for p in made.returns().values()], "Kerbs")
    dock._select_junction(jid)
    dock.fit_junction_to(jid, kerbs)
    g = dock.store.junctions.edit_of(jid).item("guides").params
    assert g["r2_left_turn"] == pytest.approx(16.0, abs=0.6) and g["r2_other"] == pytest.approx(8.0, abs=0.6)


# ---------------------------------------------------------------- junctions of any shape
def free(d, *arms):
    d.cmb_jtype.setCurrentIndex(d.cmb_jtype.findData("FREE"))
    d.jn_tool.click(QgsPointXY(E0 + 300, N0 + 0.5))
    for x, y in arms:
        d.jn_tool.click(QgsPointXY(E0 + x, N0 + y))
    return d.jn_tool.place_free()


def codes(d, jid):
    return {f["code"] for f in d.store.junctions.layer.getFeatures() if f["junction_id"] == jid}


def test_a_shape_is_placed_with_our_arms_the_side_line_and_clicked_ones(dock):
    jid = free(dock, (260, -40))
    e = dock.store.junctions.edit_of(jid)
    assert sorted(a["src"] for a in e.shape.arms) == ["alg:Side", "click", "ours", "ours"]
    assert codes(dock, jid) >= {"JEDGE", "SPLAY-A", "SPLAY-S"}
    assert dock.btn_jshape.isChecked() and dock.sh_tool.edit is not None                # its handles are up at once
    assert "own shape" in dock.lst_junctions.currentItem().text() and not dock.grp_free.isHidden()


def test_every_element_is_added_by_clicks_and_undone(dock):
    jid = free(dock)
    dock.canvas.setExtent(QgsRectangle(E0 + 210, N0 - 40, E0 + 390, N0 + 80))
    want = {"splitter": "KERB", "painted": "HM04", "round": "KERB", "give_way": "TM07", "stop": "TM01",
            "crossing": "BM02", "centre_line": "LM24", "lane_line": "LM03", "arrow": "AM01", "polygon": "KERB"}
    from road_furniture_designer.rfd.free_junction import ELEMENTS
    for kind, spec in ELEMENTS.items():
        before = shapes(dock, jid)
        dock.cmb_felem.setCurrentIndex(dock.cmb_felem.findData(kind))
        dock.btn_fadd.setChecked(True)
        assert dock.sh_tool.adding[0] == kind
        pts = [(304, 25)] if spec[1] not in ("polygon", "line") else [(320, 20), (330, 20), (325, 30)]
        for x, y in pts:
            event(dock, "Move", E0 + x, N0 + y)
            event(dock, "Press", E0 + x, N0 + y)
            event(dock, "Release", E0 + x, N0 + y)
        if len(pts) > 1:
            dock.sh_tool.finish_drawing()
        assert not dock.btn_fadd.isChecked() and shapes(dock, jid) != before, kind
        assert want.get(kind, "JEDGE") in codes(dock, jid), kind
        dock.store.undo()
        assert shapes(dock, jid) == before, kind
        dock.sh_tool.select(jid)


def test_delete_and_typed_values(dock):
    from qgis.PyQt.QtGui import QKeyEvent
    jid = free(dock, (260, -40))
    dock.canvas.setExtent(QgsRectangle(E0 + 210, N0 - 60, E0 + 390, N0 + 60))
    n = len(dock.sh_tool.edit.shape.arms)
    h = next(h for h in dock.sh_tool.edit.handles() if h.key.startswith("corner:"))
    dock.sh_tool.type_value(h.key, 18.5)
    assert next(q for q in dock.sh_tool.edit.handles() if q.key == h.key).value == 18.5
    arm = next(a for a in dock.sh_tool.edit.shape.arms if a["src"] == "click")
    h = next(h for h in dock.sh_tool.edit.handles() if h.key == f"arm:{arm['id']}")
    event(dock, "Move", h.x, h.y)
    dock.sh_tool.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier))
    assert len(dock.store.junctions.edit_of(jid).shape.arms) == n - 1


def test_traffic_side_and_saved_shape(dock, tmp_path, monkeypatch):
    from qgis.PyQt.QtWidgets import QFileDialog
    jid = free(dock)
    dock.sh_tool.start_adding("stop")
    dock.sh_tool.add_at(QgsPointXY(E0 + 303, N0 + 20))
    left = shapes(dock, jid)
    dock.cmb_fdrive.setCurrentIndex(1)
    assert shapes(dock, jid) != left and dock.store.junctions.edit_of(jid).shape.P["drive"] == "R"
    p = str(tmp_path / "mine.junction.json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (p, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (p, ""))
    dock.save_shape()
    dock.btn_fload.setChecked(True)
    assert dock.jn_tool._settings()["shape"] is not None
    dock.jn_tool.click(QgsPointXY(E0 + 100, N0 + 0.5))
    dock.jn_tool.click(QgsPointXY(E0 + 160, N0 + 0.5))
    new = dock.jn_tool.place_free()
    a, b = dock.store.junctions.edit_of(jid).shape, dock.store.junctions.edit_of(new).shape
    assert len(a.arms) == len(b.arms) and [e["type"] for e in b.P["elements"]] == ["stop"]
    assert not dock.btn_fload.isChecked()
    dock.cmb_fdrive.setCurrentIndex(0)


def test_a_standard_junction_opens_up_and_exports(dock, tmp_path):
    jid = place(dock, "C")
    dock.refresh()
    dock._select_junction(jid)
    dock.cmb_jtype.setCurrentIndex(dock.cmb_jtype.findData("FREE"))
    dock.swap_junction()
    e = dock.store.junctions.edit_of(jid)
    assert e.kit == "FREE" and codes(dock, jid) >= {"JEDGE", "KERB", "TM07"}
    made = e.set_value(next(h.key for h in e.handles() if h.key.startswith("corner:")), 21.0)
    dock.fit_junction_to(jid, lines([("k", [(x - E0, y - N0) for x, y in p]) for p in made.shape.outline()], "K2"))
    r = sorted(a["r"] for a in dock.store.junctions.edit_of(jid).shape.arms)
    assert r[-1] == pytest.approx(21.0, abs=0.3)
    out = str(tmp_path / "p.json")
    try:
        dock.store.export_civil3d(out, str(tmp_path / "p.dxf"))
    except ValueError as ex:
        pytest.skip(str(ex))
    text = open(tmp_path / "p.dxf", encoding="utf-8", errors="replace").read()
    assert "RSD-JN-JEDGE" in text


def test_handles_follow_undo_and_removal(dock):
    jid = place(dock, "C")
    dock.refresh()
    dock._select_junction(jid)
    dock.btn_jshape.setChecked(True)
    x = dock.sh_tool.edit.pl.station
    drag(dock, "move", 10.0, 0.0)
    assert dock.sh_tool.edit.pl.station == pytest.approx(x + 10, abs=0.3)
    dock.store.undo()
    dock.refresh()
    assert dock.sh_tool.edit.pl.station == pytest.approx(x, abs=0.01)
    dock.store.remove_junction(jid)
    dock.refresh()
    assert dock.sh_tool.edit is None


def _signs(d):
    return sorted((f["sign_code"], f["facing"], f["side"], round(f["chainage_m"], 2), round(f["offset_m"], 2))
                  for f in d.store.signs.getFeatures())


def test_the_traffic_side_of_own_shapes_leaves_signs_and_standard_types_alone(dock, tmp_path):
    from road_furniture_designer.rfd.autoplace import AutoConfig
    out = []
    for side in "LR":
        dock.cmb_fdrive.setCurrentIndex(dock.cmb_fdrive.findData(side))
        jid = place(dock, "C")
        rbt = dock.jn_tool
        dock.cmb_jtype.setCurrentIndex(dock.cmb_jtype.findData("RBT"))
        rbt.click(QgsPointXY(E0 + 480, N0 + 0.5))
        r = rbt.place_roundabout()
        shape = free_at(dock, 120)
        x = QgsPointXY(E0 + 200, N0 + 6)
        dock.store.add_sign(x.x(), x.y(), "P1", facing="Auto")
        dock.store.refresh_junction_warnings(AutoConfig())
        assert not [f for f in dock.store.signs.getFeatures() if f["rule"] == f"junction:{shape}"]
        out.append((_signs(dock), shapes(dock, jid), shapes(dock, r)))
        for j in (jid, r, shape):
            dock.store.remove_junction(j)
        dock.store.signs.dataProvider().truncate()
        dock.store.signs.reload()
    assert {"W2", "R2", "W17", "P1"} <= {c for c, *_ in out[0][0]}                # junction, roundabout and placed signs
    assert out[0] == out[1]
    assert dock.store.meta["drive"] == "R"
    dock.create_from_line(str(tmp_path / "other.gpkg"), dock._road_line_layers()[0], "R5", "R7")
    assert dock.junction_settings()["drive"] == "L"                              # another project starts on the left


def free_at(d, x):
    d.cmb_jtype.setCurrentIndex(d.cmb_jtype.findData("FREE"))
    d.jn_tool.click(QgsPointXY(E0 + x, N0 + 0.5))
    d.jn_tool.click(QgsPointXY(E0 + x, N0 + 50))
    return d.jn_tool.place_free()
