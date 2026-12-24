"""A project from a road line in QGIS: the line becomes an alignment (rfd.plan_road) and gets a standard section."""
from __future__ import annotations

import os

from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeatureRequest, QgsGeometry, QgsPointXY,
                       QgsProject, QgsRectangle)
from qgis.PyQt.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel

from .rfd import plan_road
from .rfd.typical_section import DEFAULT, STANDARD, TypicalSection

NEAR = 60.0                         # m: a line this close to our road is a side road of it


def metric_crs(layer) -> QgsCoordinateReferenceSystem:
    """The layer's CRS where it measures true metres, else the UTM zone at its middle."""
    crs = layer.crs()
    if not crs.isValid():
        raise ValueError(f"The layer {layer.name()} has no coordinate system: set it first")
    from qgis.core import Qgis
    if not crs.isGeographic() and crs.authid() != "EPSG:3857" and crs.mapUnits() == Qgis.DistanceUnit.Meters:
        return crs
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    p = QgsCoordinateTransform(crs, wgs, QgsProject.instance()).transform(layer.extent().center())
    zone = min(max(int((p.x() + 180) // 6) + 1, 1), 60)
    return QgsCoordinateReferenceSystem(f"EPSG:{(32600 if p.y() >= 0 else 32700) + zone}")


def _parts(g):
    """Polylines of a geometry, arcs turned into short segments."""
    if g.isEmpty():
        return []
    g = QgsGeometry(g)
    g.convertToMultiType()
    return [[(p.x(), p.y()) for p in part] for part in g.asMultiPolyline() if len(part) > 1]


def _name(f, i):
    for n in ("name", "Name", "NAME", "road", "ref"):
        if f.fields().indexOf(n) >= 0 and str(f[n] or "").strip() not in ("", "NULL"):
            return str(f[n]).strip()
    return f"Road {i}"


def layer_lines(layer, crs, around=None, selected=False):
    """[(name, points)] of a line layer in the given CRS. around: (x, y, reach) in that CRS."""
    xf = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance())
    req = QgsFeatureRequest()
    if around:
        x, y, r = around
        back = QgsCoordinateTransform(crs, layer.crs(), QgsProject.instance())
        req.setFilterRect(back.transformBoundingBox(QgsRectangle(x - r, y - r, x + r, y + r)))
    out = []
    for i, f in enumerate(layer.selectedFeatures() if selected else layer.getFeatures(req), 1):
        g = QgsGeometry(f.geometry())
        if g.isNull() or g.isEmpty():
            continue
        g.transform(xf)
        out += [(_name(f, i), p) for p in _parts(g)]
    return out


def our_road(layer, crs):
    """(name, points) of our road: the selected lines joined end to end, else the longest line of the layer."""
    picked = layer_lines(layer, crs, selected=True)
    if not picked:
        rows = layer_lines(layer, crs)
        if not rows:
            raise ValueError(f"The layer {layer.name()} has no lines")
        return max(rows, key=lambda r: plan_road.length(r[1]))
    if len(picked) == 1:
        return picked[0]
    g = QgsGeometry.fromMultiPolylineXY([[QgsPointXY(*p) for p in pts] for _n, pts in picked]).mergeLines()
    parts = _parts(g)
    if len(parts) != 1:
        raise ValueError(f"The {len(picked)} selected lines do not join into one road")
    return picked[0][0], parts[0]


def project_from_line(gpkg, layer, section=DEFAULT, side_roads=""):
    """Create the project: the lines as LandXML beside it, and the road's edges from a standard section."""
    from .store import SignStore
    crs = metric_crs(layer)
    name, pts = our_road(layer, crs)
    mine = QgsGeometry.fromPolylineXY([QgsPointXY(*p) for p in pts])
    core = mine.buffer(0.5, 4)
    side = []
    for n, p in layer_lines(layer, crs):
        g = QgsGeometry.fromPolylineXY([QgsPointXY(*q) for q in p])
        if g.distance(mine) <= NEAR and g.difference(core).length() > plan_road.MIN_LENGTH:
            side.append((n, p))
    xml = os.path.splitext(gpkg)[0] + "_road.xml"
    epsg = crs.authid().split(":")[1] if crs.authid().startswith("EPSG:") else ""
    main = plan_road.write(xml, (name, pts), side, epsg, crs.description())
    st = SignStore.create(gpkg, xml, main, crs, QgsProject.instance().title())
    ts = TypicalSection.standard(section)
    ts.others = side_roads or section
    st.set_typical_section(ts)
    return st


class RoadLineDialog(QDialog):
    def __init__(self, layers, active=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Road from a line")
        self.layers = layers
        form = QFormLayout(self)
        self.cmb_layer, self.cmb_section, self.cmb_side = QComboBox(), QComboBox(), QComboBox()
        for lyr in layers:
            self.cmb_layer.addItem(lyr.name())
        if active is not None:
            self.cmb_layer.setCurrentIndex(layers.index(active))
        for k, v in STANDARD.items():
            self.cmb_section.addItem(v["name"], k)
            self.cmb_side.addItem(v["name"], k)
        self.cmb_section.setCurrentIndex(self.cmb_section.findData(DEFAULT))
        self.cmb_side.setCurrentIndex(self.cmb_side.findData("R7"))
        self.lbl = QLabel()
        self.lbl.setWordWrap(True)
        form.addRow("Line layer", self.cmb_layer)
        form.addRow("", self.lbl)
        form.addRow("Road section", self.cmb_section)
        form.addRow("Side roads", self.cmb_side)
        note = QLabel("Sections are the standard ones of RDM 1.3; change the widths on the Section tab afterwards.")
        note.setWordWrap(True)
        form.addRow("", note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)
        self.cmb_layer.currentIndexChanged.connect(self._say)
        self._say()

    def _say(self, *_):
        n = self.layers[self.cmb_layer.currentIndex()].selectedFeatureCount()
        self.lbl.setText(f"Our road: the {n} selected line(s). Other lines near it become side roads." if n else
                         "Our road: the longest line. Select another in the layer first to use that one.")

    def choice(self):
        return self.layers[self.cmb_layer.currentIndex()], self.cmb_section.currentData(), self.cmb_side.currentData()
