"""Map tool: hover shows chainage/offset live; left-click places the selected sign."""
from __future__ import annotations

import math

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.core import (QgsCoordinateTransform, QgsGeometry, QgsPointXY, QgsProject)
from qgis.gui import QgsMapToolEmitPoint, QgsRubberBand

from .compat import GEOM_LINE, GEOM_POINT
from .rfd.junctions import BAY_KITS as J_BAY_KITS


class PlaceSignTool(QgsMapToolEmitPoint):
    hover = pyqtSignal(str)
    placed = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, canvas, store_getter, settings_getter):
        super().__init__(canvas)
        self.canvas = canvas
        self._store = store_getter
        self._settings = settings_getter
        self.band = QgsRubberBand(canvas, GEOM_LINE)
        self.band.setColor(QColor(255, 120, 0, 200))
        self.band.setWidth(2)
        self.mark = QgsRubberBand(canvas, GEOM_POINT)
        self.mark.setColor(QColor(255, 120, 0, 220))
        self.mark.setIconSize(10)
        self.setCursor(Qt.CursorShape.CrossCursor)

    # -- coordinates
    def _to_layer(self, pt):
        st = self._store()
        xf = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), st.signs.crs(),
                                    QgsProject.instance())
        return xf.transform(pt)

    def _to_canvas(self, pt):
        st = self._store()
        xf = QgsCoordinateTransform(st.signs.crs(), self.canvas.mapSettings().destinationCrs(),
                                    QgsProject.instance())
        return xf.transform(pt)

    def attach_tolerance(self):
        # ~12 screen pixels, in layer units (assumes a projected CRS in metres)
        return max(0.5, 12 * self.canvas.mapUnitsPerPixel())

    def preview(self, layer_pt):
        """Where a click at layer_pt would land, and the readout text."""
        st = self._store()
        s = self._settings()
        if s.get("attach"):
            host = st.nearest_post(layer_pt.x(), layer_pt.y(), self.attach_tolerance())
            if host is not None:
                p = host.geometry().asPoint()
                return p, p, f"Add face to post {host['post_ref']} ({host['chainage']} {host['side']})"
        sta, disp, off, side, in_range = st.locate(layer_pt.x(), layer_pt.y())
        if not in_range:
            return None, None, "Beyond the alignment ends"
        ref, ro = st.edge_info(sta, side, s.get("edge_ref"))
        if s.get("lock_offset") is not None:
            off = (abs(s["lock_offset"]) + (ro or 0.0)) * (1 if side == "R" else -1)
        if s.get("restrict") and st.al.edges:
            from .rfd.corridor import clamp_offset
            a, _ = clamp_offset(st.al.edges, side, sta, abs(off), ref or st.default_edge_ref())
            off = a * (1 if side == "R" else -1)
        x, y, _ = st.al.point_at(sta, off)
        cx, cy, _ = st.al.point_at(sta, 0.0)
        from .rfd.alignment import format_station
        text = f"Ch {format_station(disp, 2)}   {abs(off):.2f} m {'Right' if side == 'R' else 'Left'}"
        if ro is not None:
            text += f"   ({abs(off) - ro:+.2f} m from {ref})"
        if st.al.profile is not None:
            g = st.al.profile.grade(sta)
            if g is not None:
                text += f"   grade {g:+.1f}%"
        return QgsPointXY(x, y), QgsPointXY(cx, cy), text

    # -- events
    def canvasMoveEvent(self, e):
        if self._store() is None:
            return
        lp = self._to_layer(e.mapPoint())
        land, centre, text = self.preview(lp)
        self.band.reset(GEOM_LINE)
        self.mark.reset(GEOM_POINT)
        if land is not None:
            self.band.addPoint(self._to_canvas(centre), False)
            self.band.addPoint(self._to_canvas(land), True)
            self.mark.addPoint(self._to_canvas(land), True)
        self.hover.emit(text)

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self.canvas.unsetMapTool(self)
            return
        if e.button() != Qt.MouseButton.LeftButton or self._store() is None:
            return
        self.place_at(self._to_layer(e.mapPoint()))

    def place_at(self, layer_pt):
        st = self._store()
        s = self._settings()
        if not s.get("code"):
            self.failed.emit("Pick a sign type first")
            return None
        try:
            fid, vals = st.add_sign(layer_pt.x(), layer_pt.y(), s["code"], s.get("size"),
                                    s.get("facing", "Auto"), s.get("skew", 0.0),
                                    s.get("lock_offset"),
                                    self.attach_tolerance() if s.get("attach") else None,
                                    legend=s.get("legend", ""), road_class=s.get("road_class", ""),
                                    mirror=s.get("mirror", False), edge_ref=s.get("edge_ref"),
                                    restrict=s.get("restrict", False))
        except ValueError as ex:
            self.failed.emit(str(ex))
            return None
        sd = st.cat.signs[vals["sign_code"]]
        msg = (f"{vals['post_ref']}  {vals['sign_code']}  {vals['chainage']}  {vals['side']}  "
               f"{vals['offset_m']:.2f} m  {vals['facing']}  {vals['size']}"
               + (" (auto)" if vals.get("size_auto") else ""))
        self.placed.emit(msg)
        if sd.legend in ("directional", "plate") and not vals.get("legend"):
            self.failed.emit(f"{sd.code} needs a legend - type it in the Legend box, or use Edit legend… on the Signs tab")
        return fid

    def deactivate(self):
        self.band.reset(GEOM_LINE)
        self.mark.reset(GEOM_POINT)
        super().deactivate()


BAR_KINDS = ("hump_circular", "hump_trapezoidal", "speed_table", "raised_crossing")


def bars_text(d, cfg):
    """How the feature's approach bar markings went, for the placement message."""
    n = sum(1 for r in d.runs if r.code == "BAR-SET")
    if d.kind not in BAR_KINDS:
        return f"{n} bar set(s)" if n else "no bar sets"
    if cfg is not None and not cfg.bar_markings:
        return "no bar sets (Bar markings: None)"
    return f"{n} bar set(s) on the approaches"


class PlaceRunTool(QgsMapToolEmitPoint):
    """Draw linear furniture by clicking along the road, or place a traffic calming feature.

    Run mode: first click sets the start (chainage, side and offset), second click the end.
    The offset is measured from the chosen corridor edge (or the centreline), or fixed.
    Feature mode: one click places a hump, table, bump, bar markings or crossing at that chainage.
    Right-click or Esc cancels a started run; a second right-click leaves the tool."""
    hover = pyqtSignal(str)
    placed = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, canvas, store_getter, settings_getter):
        super().__init__(canvas)
        self.canvas = canvas
        self._store = store_getter
        self._settings = settings_getter
        self.start = None                     # (station, side, offset_from_ref)
        self.band = QgsRubberBand(canvas, GEOM_LINE)
        self.band.setColor(QColor(0, 160, 120, 220))
        self.band.setWidth(3)
        self.mark = QgsRubberBand(canvas, GEOM_POINT)
        self.mark.setColor(QColor(0, 160, 120, 230))
        self.mark.setIconSize(10)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _xf(self, to_layer=True):
        st = self._store()
        a, b = self.canvas.mapSettings().destinationCrs(), st.signs.crs()
        return QgsCoordinateTransform(a, b, QgsProject.instance()) if to_layer else \
            QgsCoordinateTransform(b, a, QgsProject.instance())

    def resolve(self, layer_pt):
        """(station, side, offset from the reference, signed offset from centreline, text) for a click."""
        st = self._store()
        s = self._settings()
        sta, disp, off, side, in_range = st.locate(layer_pt.x(), layer_pt.y())
        if not in_range:
            return None
        from .rfd.alignment import format_station
        if s.get("mode") == "feature" or s.get("side") == "C":
            o = s.get("lock_offset") or 0.0
            return sta, "C", o, o, f"Ch {format_station(disp, 2)}   centre" + (f" {o:+.2f} m" if o else "")
        if s.get("side") in ("L", "R"):
            side = s["side"]
        ref = s.get("edge_ref")
        ro = st.al.edges.offset(ref, side, sta) if (ref and st.al.edges) else None
        if ref and ro is None:
            return sta, side, None, None, f"Ch {format_station(disp, 2)}   no {ref} edge here"
        base = ro or 0.0
        rel = s["lock_offset"] if s.get("lock_offset") is not None else abs(off) - base
        signed = (base + rel) * (1 if side == "R" else -1)
        return sta, side, rel, signed, (f"Ch {format_station(disp, 2)}   {'Right' if side == 'R' else 'Left'} "
                                        f"{rel:+.2f} m from {ref or 'centreline'}")

    def _preview(self, sta, side, rel):
        st = self._store()
        s = self._settings()
        from .rfd.linear import Run, geometry
        self.band.reset(GEOM_LINE)
        if self.start is None or rel is None:
            return
        a = self.start
        if a[2] is None:
            return
        try:
            r = Run(s.get("code") or "LM01", a[0], sta, side=a[1], offset=a[2],
                    edge_ref=s.get("edge_ref") if a[1] != "C" else None)
            for part in geometry(st.al, r, step=max(2.0, (abs(sta - a[0]) / 200) or 2.0))[:1]:
                xf = self._xf(False)
                for i, (x, y) in enumerate(part):
                    self.band.addPoint(xf.transform(QgsPointXY(x, y)), i == len(part) - 1)
        except ValueError:
            pass

    def canvasMoveEvent(self, e):
        if self._store() is None:
            return
        lp = self._xf().transform(e.mapPoint())
        res = self.resolve(lp)
        self.mark.reset(GEOM_POINT)
        if res is None:
            self.hover.emit("Beyond the alignment ends")
            return
        sta, side, rel, signed, text = res
        if signed is not None:
            x, y, _ = self._store().al.point_at(sta, signed)
            self.mark.addPoint(self._xf(False).transform(QgsPointXY(x, y)), True)
        self._preview(sta, side, rel)
        if self.start is not None:
            text += f"   length {abs(sta - self.start[0]):.1f} m"
        self.hover.emit(text)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.cancel()

    def cancel(self):
        self.start = None
        self.band.reset(GEOM_LINE)

    def canvasReleaseEvent(self, e):
        if self._store() is None:
            return
        if e.button() == Qt.MouseButton.RightButton:
            if self.start is not None:
                self.cancel()
            else:
                self.canvas.unsetMapTool(self)
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self.click(self._xf().transform(e.mapPoint()))

    def click(self, layer_pt):
        st = self._store()
        s = self._settings()
        res = self.resolve(layer_pt)
        if res is None:
            self.failed.emit("Beyond the alignment ends")
            return None
        sta, side, rel, _signed, _ = res
        from .rfd.alignment import format_station
        if s.get("mode") == "feature" and s.get("span"):          # crossing from kerb to kerb: two clicks
            sta_c, _d, off, _side, ok = st.locate(layer_pt.x(), layer_pt.y())
            if self.start is None:
                self.start = (sta_c, "C", off)
                self.placed.emit(f"First kerb at {format_station(st.al.display_station(sta_c), 1)}, "
                                 f"{off:+.1f} m - click the other kerb")
                return None
            a = self.start
            self.cancel()
            from dataclasses import replace
            cfg = replace(s.get("feature_cfg"), span=(a[2], off))
            try:
                d = st.add_feature("crossing", (a[0] + sta_c) / 2, cfg, s.get("auto_cfg"))
            except ValueError as ex:
                self.failed.emit(str(ex))
                return None
            self.placed.emit(d.summary + "".join(f" - {f.text}" for f in d.findings))
            return d
        if s.get("mode") == "feature":
            try:
                d = st.add_feature(s["kind"], sta, s.get("feature_cfg"), s.get("auto_cfg"))
            except ValueError as ex:
                self.failed.emit(str(ex))
                return None
            notes = [f.text for f in d.findings]
            self.placed.emit(f"{d.summary or s['kind']} at {format_station(st.al.display_station(sta), 1)}: "
                             f"{len(d.runs)} items, {len(d.signs)} signs, {bars_text(d, s.get('feature_cfg'))}"
                             + (" - " + "; ".join(notes) if notes else ""))
            return d
        it = st.lines.cat[s["code"]] if s.get("code") in st.lines.cat else None
        if it is not None and it.transverse:                      # zebra, bar set, hump ...: one click, centred
            from .rfd.features import FeatureConfig, carriageway_width, overlapping
            from .rfd.linear import CLICK_LENGTH, Run
            L = CLICK_LENGTH.get(it.code, 2.0)
            w, _src = carriageway_width(st.al, FeatureConfig(), sta)
            hits = overlapping(sta - L / 2, sta + L / 2, st.furniture_blocks()) \
                if it.code not in ("BAR-SET", "BM04") and hasattr(st, "furniture_blocks") else []
            try:
                fid = st.lines.add_run(Run(it.code, sta - L / 2, sta + L / 2, side="C", width=w))
            except ValueError as ex:
                self.failed.emit(str(ex))
                return None
            f = st.lines.layer.getFeature(fid)
            self.placed.emit(f"{it.code} {it.name} at {f['ch_from']}-{f['ch_to']}, {w:.1f} m across"
                             + "".join(f" - overlaps {h}: move one of them" for h in hits))
            st.lines.layer.triggerRepaint()
            return fid
        if rel is None:
            self.failed.emit(f"No {s.get('edge_ref')} edge at this chainage")
            return None
        if self.start is None:
            self.start = (sta, side, rel)
            self.placed.emit(f"Start {format_station(st.al.display_station(sta), 1)} - click the end")
            return None
        from .rfd.linear import Run
        a = self.start
        self.cancel()
        if abs(sta - a[0]) < 0.5:
            self.failed.emit("Start and end are the same chainage")
            return None
        try:
            fid = st.lines.add_run(Run(s["code"], a[0], sta, side=a[1], offset=a[2],
                                       edge_ref=s.get("edge_ref") if a[1] != "C" else None,
                                       no_overtaking=bool(s.get("no_overtaking")), flip=bool(s.get("flip"))))
        except ValueError as ex:
            self.failed.emit(str(ex))
            return None
        f = st.lines.layer.getFeature(fid)
        self.placed.emit(f"{f['item_code']} {f['ch_from']}-{f['ch_to']} {f['side']}: {f['quantity']:g} {f['unit']}")
        st.lines.layer.triggerRepaint()
        return fid

    def deactivate(self):
        self.cancel()
        self.mark.reset(GEOM_POINT)
        super().deactivate()


class PlaceJunctionTool(QgsMapToolEmitPoint):
    """Place junction islands and markings from a template with two clicks.

    First click: the junction point (snapped to the main road centreline). Then move the
    mouse up the minor road - the pieces follow, with the skew shown - and click to place.
    Right-click or Esc cancels; a second right-click leaves the tool."""
    hover = pyqtSignal(str)
    placed = pyqtSignal(str)
    failed = pyqtSignal(str)

    shaped = pyqtSignal(str)                            # a junction of any shape was placed: show its handles

    def __init__(self, canvas, store_getter, settings_getter):
        super().__init__(canvas)
        self.canvas = canvas
        self._store = store_getter
        self._settings = settings_getter        # {"kit", "piece", "scale", "guides"}
        self.p0 = None
        self._params = None
        self._legs = []                         # crossroads: the other legs' placements (second_leg)
        self._rb_arms = []                      # roundabout: arms clicked or found on other alignments
        self.band = QgsRubberBand(canvas, GEOM_LINE)
        self.band.setColor(QColor(200, 60, 160, 220))
        self.band.setWidth(1)
        self.mark = QgsRubberBand(canvas, GEOM_POINT)
        self.mark.setColor(QColor(200, 60, 160, 230))
        self.mark.setIconSize(10)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _xf(self, to_layer=True):
        st = self._store()
        a, b = self.canvas.mapSettings().destinationCrs(), st.signs.crs()
        return QgsCoordinateTransform(a, b, QgsProject.instance()) if to_layer else \
            QgsCoordinateTransform(b, a, QgsProject.instance())

    def _snap(self, lp):
        st = self._store()
        so = st.al.station_offset(lp.x(), lp.y())
        if not so.in_range:
            return None
        sta = so.station
        s = self._settings()
        if s.get("role") == "minor" and s.get("kit") not in J_BAY_KITS + ("ACCESS", "RBT", "FREE"):
            # our road joining another road usually ends there: near an end, snap to it (as place_minor does)
            from .rfd.junctions import END_SNAP
            if sta - st.al.sta_start < END_SNAP:
                sta = st.al.sta_start
            elif st.al.sta_end - sta < END_SNAP:
                sta = st.al.sta_end
        x, y, _ = st.al.point_at(sta)
        return sta, x, y

    def _rb_params(self, extra=None):
        s = self._settings()
        arms = list(self._rb_arms) + ([extra] if extra else [])
        return dict(s.get("rbt") or {}, arms=arms)

    def _rb_bearing(self, lp):
        import math
        st = self._store()
        x, y, _ = st.al.point_at(self.p0[0])
        return math.degrees(math.atan2(lp.y() - y, lp.x() - x)), math.hypot(lp.x() - x, lp.y() - y)

    def _rb_pieces(self, lp=None):
        from .rfd import junctions as J
        st = self._store()
        x, y, _ = st.al.point_at(self.p0[0])
        pl = J.place_roundabout(st.al, x, y)
        extra = None
        if lp is not None:
            b, d = self._rb_bearing(lp)
            if d > 10.0:
                extra = {"bearing_deg": round(b, 2), "src": "click", "half": 3.5}
        params = self._rb_params(extra)
        return pl, [J.build_piece(st.al, pl, "roundabout", "", params, st.junctions.templates)], params

    def _rb_found(self):
        """Arms of the other alignments of the LandXML crossing the inscribed circle."""
        import math
        from .rfd import roundabouts as RB
        st, s = self._store(), self._settings()
        r = s.get("rbt") or {}
        icd = r.get("icd") or RB.min_icd(r.get("island") or RB.DEFAULTS["island"])
        x, y, _ = st.al.point_at(self.p0[0])
        arms = RB.auto_arms(st.al, x, y, icd / 2, others=st.junctions.others())
        return [{"bearing_deg": round(math.degrees(a["bearing"]), 2), "src": a["src"], "half": round(a["half"], 2)}
                for a in arms if a["src"] != "ours"]

    def _free(self, extra=None):
        """(placement, parameters) of the junction of any shape being placed."""
        from .rfd import junctions as J
        st, s = self._store(), self._settings()
        x, y, _ = st.al.point_at(self.p0[0])
        arms = [math.radians(a["bearing_deg"]) for a in self._rb_arms] + ([math.radians(extra)] if extra is not None else [])
        saved = s.get("shape")
        pl, P = J.place_free(st.al, x, y, arms, s.get("drive") or "L", others=st.junctions.others())
        if saved:                                       # a saved shape, its first arm along the last click
            from .rfd.free_junction import from_file
            heading = arms[-1] if arms else st.al.point_at(self.p0[0])[2]
            P = from_file(saved, heading)
            pl.bearing = J.free_bearing(st.al, pl.station, P["arms"])
        return pl, P

    def _free_bearing(self, lp):
        """The clicked arm's direction, along another alignment where one passes near the mouse."""
        from .rfd.junctions import snap_bearing
        st = self._store()
        b, d = self._rb_bearing(lp)
        x, y, _ = st.al.point_at(self.p0[0])
        near = snap_bearing(x, y, lp.x(), lp.y(), st.junctions.others())
        return (math.degrees(near) if near is not None else b), d

    def place_free(self):
        st = self._store()
        if self.p0 is None:
            return None
        try:
            pl, P = self._free()
            st.add_junction(pl, "FREE", "", False, P, self._settings().get("splays", True),
                            self._settings().get("splay"))
        except ValueError as ex:
            self.failed.emit(str(ex))
            return None
        self.cancel()
        self.placed.emit(f"Junction with {len(P['arms'])} arms placed: drag its handles, or add elements")
        self.shaped.emit(pl.junction_id)
        return pl.junction_id

    def place_roundabout(self):
        st = self._store()
        from .rfd import junctions as J
        from .rfd.alignment import format_station
        if self.p0 is None:
            return None
        x, y, _ = st.al.point_at(self.p0[0])
        pl = J.place_roundabout(st.al, x, y)
        try:
            n, finds, nsigns = st.add_junction(pl, "RBT", "", False, self._rb_params(), False, None)
        except ValueError as ex:
            self.failed.emit(str(ex))
            return None
        j = next((j for j in st.junctions.junctions() if j["id"] == pl.junction_id), None)
        notes = [t for lvl, t in (j["rbt"]["notes"] if j and j.get("rbt") else []) if lvl != "info"]
        self.cancel()
        self.placed.emit(f"Roundabout at Ch {format_station(st.al.display_station(pl.station), 1)}, "
                         f"{j['rbt']['n_arms'] if j else '?'} arms, {nsigns} sign(s) proposed"
                         + "".join(f" - {t}" for t in notes))
        return pl.junction_id

    def _road_lines(self, layer_id, x, y, reach=40.0):
        """Polylines (project CRS) of a road layer near (x, y), for the clicked main road to snap to."""
        if not layer_id:
            return []
        from qgis.core import (QgsCoordinateTransform, QgsFeatureRequest, QgsProject, QgsRectangle)
        lyr = QgsProject.instance().mapLayer(layer_id)
        if lyr is None:
            return []
        prj = QgsProject.instance()
        to_l = QgsCoordinateTransform(prj.crs(), lyr.crs(), prj)
        to_p = QgsCoordinateTransform(lyr.crs(), prj.crs(), prj)
        box = to_l.transformBoundingBox(QgsRectangle(x - reach, y - reach, x + reach, y + reach))
        out = []
        for f in lyr.getFeatures(QgsFeatureRequest().setFilterRect(box)):
            g = f.geometry()
            if g is None or g.isEmpty():
                continue
            g.transform(to_p)
            parts = g.asMultiPolyline() if g.isMultipart() else [g.asPolyline()]
            out += [[(p.x(), p.y()) for p in part] for part in parts if len(part) > 1]
        return out

    def _placement(self, lp):
        from .rfd import junctions as J
        st, s = self._store(), self._settings()
        if s.get("kit") in J_BAY_KITS:
            pl, B = J.place_bay(st.al, self.p0[1], self.p0[2], lp.x(), lp.y())
            self._params = {"bay": B}
            return pl, st.al
        self._params = dict(s["access"]) if s.get("kit") == "ACCESS" and s.get("access") else None
        self._legs = []
        if s.get("role") == "minor" and s.get("kit") != "ACCESS":
            both = bool(s.get("both")) and not s.get("piece")
            lines = self._road_lines(s.get("lines_layer") or "", self.p0[1], self.p0[2])
            pl = st.junctions.placement_minor(self.p0[1], self.p0[2], lp.x(), lp.y(), major=s.get("major") or "",
                                              scale=s.get("scale", 1.0), both=both, lines=lines)
            if both:
                pl, self._legs = pl[0], pl[1:]
        else:
            # the minor road's bearing snaps to another alignment of the LandXML near the cursor
            pl = J.place(st.al, self.p0[1], self.p0[2], lp.x(), lp.y(), others=st.junctions.others(),
                         scale=s.get("scale", 1.0))
        return pl, st.junctions.main_of(pl)

    def _leg_text(self, pl):
        """Which way our road's leg runs from the junction, in chainage terms."""
        import math
        from .rfd.alignment import format_station
        st = self._store()
        s0 = pl.our_station
        _, _, h = st.al.point_at(s0)
        up = math.cos(pl.bearing - h) > 0
        return f"leg towards {'higher' if up else 'lower'} chainage from Ch " \
               f"{format_station(st.al.display_station(s0), 1)}"

    def _pieces(self, lp):
        from .rfd import junctions as J
        st, s = self._store(), self._settings()
        pl, main = self._placement(lp)
        if s.get("piece"):
            kit_items = [it for it in st.junctions.templates["kits"].get(s["kit"], []) if it["piece"] == s["piece"]]
            it = kit_items[0] if kit_items else {"piece": s["piece"], "corner": "left_turn"}
            pcs = [J.build_piece(main, pl, it["piece"], it.get("corner", ""),
                                 dict(it.get("params") or {}, **(self._params or {})), st.junctions.templates)]
        elif self._params:
            pcs = []
            for it in st.junctions.templates["kits"][s["kit"]]:
                prm = dict(it.get("params") or {}, **self._params)
                if it["piece"] == "splays":
                    if not s.get("splays", True):
                        continue
                    prm.update({k: v for k, v in (s.get("splay") or {}).items() if v})
                pcs.append(J.build_piece(main, pl, it["piece"], it.get("corner", ""), prm, st.junctions.templates))
        else:
            pcs = J.build_kit(main, pl, s["kit"], st.junctions.templates, guides=s.get("guides", True),
                              splays=s.get("splays", True), splay=s.get("splay"))
            for leg in self._legs:
                pcs += J.build_kit(main, leg, s["kit"], st.junctions.templates, guides=s.get("guides", True),
                                   splays=s.get("splays", True), splay=s.get("splay"), second_leg=True)
        return pl, pcs

    def canvasMoveEvent(self, e):
        st = self._store()
        if st is None:
            return
        lp = self._xf().transform(e.mapPoint())
        self.mark.reset(GEOM_POINT)
        self.band.reset(GEOM_LINE)
        from .rfd import junctions as J
        if self.p0 is not None and self._settings().get("kit") == "FREE":
            from .rfd.free_junction import build
            b, d = self._free_bearing(lp)
            try:
                pl, P = self._free(b if d > 10.0 else None)
                parts, _q = build(st.al.point_at(pl.station)[:2], P, st.al)
            except ValueError as ex:
                self.hover.emit(str(ex))
                return
            xf = self._xf(False)
            self.band.setToGeometry(QgsGeometry.fromMultiPolylineXY(
                [[xf.transform(QgsPointXY(x, y)) for x, y in p + ([p[0]] if closed else [])]
                 for _c, p, closed in parts]), None)
            self.hover.emit(f"{len(P['arms'])} arms - click to add the one at the mouse, right-click or Enter to "
                            "place without it")
            return
        from .rfd.alignment import format_station
        if self.p0 is None:
            sn = self._snap(lp)
            if sn is None:
                self.hover.emit("Beyond the alignment ends")
                return
            self.mark.addPoint(self._xf(False).transform(QgsPointXY(sn[1], sn[2])), True)
            what = "Roundabout centre" if self._settings().get("kit") == "RBT" else "Junction point"
            self.hover.emit(f"{what} Ch {format_station(st.al.display_station(sn[0]), 1)} - click")
            return
        try:
            if self._settings().get("kit") == "RBT":
                pl, pcs, params = self._rb_pieces(lp)
                xf = self._xf(False)
                lines = [[xf.transform(QgsPointXY(x, y)) for x, y in (p.pts + ([p.pts[0]] if p.closed else []))]
                         for pc in pcs for p in pc.parts]
                self.band.setToGeometry(QgsGeometry.fromMultiPolylineXY(lines), None)
                self.hover.emit(f"{pcs[0].params['n_arms']} arms with the one at the mouse - click to add it, "
                                f"right-click or Enter to place without it")
                return
            pl, pcs = self._pieces(lp)
        except ValueError as ex:
            self.hover.emit(str(ex))
            return
        xf = self._xf(False)
        lines = [[xf.transform(QgsPointXY(x, y)) for x, y in (part.pts + ([part.pts[0]] if part.closed else []))]
                 for pc in pcs for part in pc.parts]
        self.band.setToGeometry(QgsGeometry.fromMultiPolylineXY(lines), None)
        F = pl.frame(st.junctions.main_of(pl))
        if pl.role == "bay":
            st0, s1, s2, s3 = pcs[0].params["stations"]
            self.hover.emit(f"{pcs[0].params.get('kind', 'bus bay').capitalize()} {abs(s2 - s1):.0f} m on the "
                            f"{'left' if F.side == 'L' else 'right'}, "
                            f"tapers {pcs[0].params['entry']:g} / {pcs[0].params['exit']:g} m - click to place")
            return
        if pl.role == "minor":
            which = ("both legs (crossroads)" if self._legs else self._leg_text(pl)
                     + (" - move the mouse across the main road for the other leg"
                        if pl.main_ref.startswith("alg:") and len(J.minor_legs(st.al, pl.our_station, F.al)) > 1
                        else ""))
            self.hover.emit(f"Our road joins {('alignment ' + pl.main_ref[4:]) if pl.main_ref.startswith('alg:') else 'the main road'}"
                            f" at {F.crossing_angle:.0f} deg, {which} - click to place")
        else:
            self.hover.emit(f"Crossing angle {F.crossing_angle:.0f} deg, minor road on the "
                            f"{'left' if F.side == 'L' else 'right'} - click to place")

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.cancel()
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.p0 is not None:
            if self._settings().get("kit") == "RBT":
                self.place_roundabout()
            elif self._settings().get("kit") == "FREE":
                self.place_free()

    def cancel(self):
        self.p0 = None
        self._legs = []
        self._rb_arms = []
        self.band.reset(GEOM_LINE)

    def canvasReleaseEvent(self, e):
        st = self._store()
        if st is None:
            return
        if e.button() == Qt.MouseButton.RightButton:
            if self.p0 is not None and self._settings().get("kit") == "RBT":
                self.place_roundabout()
            elif self.p0 is not None and self._settings().get("kit") == "FREE":
                self.place_free()
            elif self.p0 is not None:
                self.cancel()
            else:
                self.canvas.unsetMapTool(self)
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.click(self._xf().transform(e.mapPoint()))

    def click(self, lp):
        st, s = self._store(), self._settings()
        from .rfd.alignment import format_station
        if self.p0 is None:
            sn = self._snap(lp)
            if sn is None:
                self.failed.emit("Beyond the alignment ends")
                return None
            self.p0 = sn
            if s.get("kit") == "RBT":
                self._rb_arms = self._rb_found()
                self.placed.emit(f"Roundabout centre Ch {format_station(st.al.display_station(sn[0]), 1)}: our road's arms"
                                 + (f" and {len(self._rb_arms)} on other alignments" if self._rb_arms else "")
                                 + " - click any other arm, then right-click or Enter to place")
                return None
            if s.get("kit") == "FREE":
                self.placed.emit("Centre set: click the direction of each other arm, then right-click or Enter")
                return None
            nxt = ("now click where the bay ends" if s.get("kit") in ("BUS", "TRUCK", "BCA")
                   else "now click where the full-width lane ends" if s.get("kit") in ("CLIMB", "DESC")
                   else "now click a point further along: the ramp runs that far" if s.get("kit") == "RAMP"
                   else "now click a point along the main road" if s.get("role") == "minor" and not s.get("major")
                   else ("click again to place both legs" if s.get("both") else
                         "move the mouse to the side of our road's leg, then click to place")
                   if s.get("role") == "minor"
                   else "now click a point up the minor road")
            self.placed.emit(f"Junction point Ch {format_station(st.al.display_station(sn[0]), 1)} - {nxt}")
            return None
        if s.get("kit") in ("RBT", "FREE"):             # another arm
            b, d = self._rb_bearing(lp) if s.get("kit") == "RBT" else self._free_bearing(lp)
            if d <= 10.0:
                self.failed.emit("Click further from the centre to give an arm's direction")
                return None
            self._rb_arms.append({"bearing_deg": round(b, 2), "src": "click", "half": 3.5})
            self.placed.emit(f"Arm added ({len(self._rb_arms)} besides our road's) - another, or right-click / Enter "
                             f"to place")
            return None
        try:
            pl, _ = self._placement(lp)
            n, finds, nsigns = st.add_junction(pl, s["kit"], s.get("piece") or "", s.get("guides", True),
                                               self._params, s.get("splays", True), s.get("splay"))
            for leg in self._legs:
                n2, f2, s2 = st.add_junction(leg, s["kit"], "", s.get("guides", True), self._params,
                                             s.get("splays", True), s.get("splay"), second_leg=True)
                n, nsigns = n + n2, nsigns + s2
                finds = list(finds) + [f for f in f2 if f not in finds]
        except ValueError as ex:
            self.failed.emit(str(ex))
            return None
        self.cancel()
        what = s.get("piece") or f"type {s['kit']} kit"
        our = pl.our_station if pl.role == "minor" else pl.station
        self.placed.emit(f"{what}: {n} piece(s) at Ch {format_station(st.al.display_station(our), 1)}"
                         + (f", {nsigns} sign(s) proposed" if nsigns else "")
                         + ("".join(f" - {lvl}: {t}" for lvl, t in finds)))
        return pl.junction_id

    def deactivate(self):
        self.cancel()
        self.mark.reset(GEOM_POINT)
        super().deactivate()


class ReshapeJunctionTool(QgsMapToolEmitPoint):
    """Drag a junction's handles: its point on the main road, the minor road's direction, each kerb return, the
    splitter island, the tapers, or a roundabout's circles and arms. Click a junction to show its handles. The
    pieces are redrawn from their templates while dragging and written once, on release."""
    hover = pyqtSignal(str)
    placed = pyqtSignal(str)
    failed = pyqtSignal(str)
    picked = pyqtSignal(str)
    ask = pyqtSignal(str, str, float)                   # a handle double-clicked: key, label, value
    added = pyqtSignal()                                # an element was added (or adding was given up)
    GRAB = 12                                           # pixels

    def __init__(self, canvas, store_getter):
        super().__init__(canvas)
        self.canvas = canvas
        self._store = store_getter
        self.edit = self.new = None                     # as stored; as dragged
        self.key = None
        self.adding = None                              # (kind, options) of the element the next click adds
        self.drawn = []                                 # points clicked so far of a drawn element
        self.mouse = None                               # where it is, in layer coordinates
        self.points = QgsRubberBand(canvas, GEOM_POINT)
        self.points.setColor(QColor(255, 255, 255, 255))
        self.points.setStrokeColor(QColor(200, 60, 160, 255))
        self.points.setIcon(QgsRubberBand.IconType.ICON_FULL_BOX)
        self.points.setIconSize(9)
        self.points.setWidth(2)
        self.band = QgsRubberBand(canvas, GEOM_LINE)
        self.band.setColor(QColor(200, 60, 160, 220))
        self.band.setWidth(2)

    def _xf(self, to_layer=True):
        st = self._store()
        a, b = self.canvas.mapSettings().destinationCrs(), st.junctions.layer.crs()
        return QgsCoordinateTransform(a, b, QgsProject.instance()) if to_layer else \
            QgsCoordinateTransform(b, a, QgsProject.instance())

    def select(self, junction_id):
        """Show a junction's handles. False where it has none (bays, lanes)."""
        st = self._store()
        self.edit = st.junctions.edit_of(junction_id) if st and junction_id else None
        self.new = self.key = None
        self.band.reset(GEOM_LINE)
        self._draw_handles()
        return self.edit is not None

    def _draw_handles(self, edit=None):
        self.points.reset(GEOM_POINT)
        e = edit or self.edit
        if e is None:
            return
        xf = self._xf(False)
        hs = e.handles()
        for i, h in enumerate(hs):
            self.points.addPoint(xf.transform(QgsPointXY(h.x, h.y)), i == len(hs) - 1)

    def handle_at(self, lp):
        """The handle within reach of a point in layer coordinates."""
        if self.edit is None:
            return None
        xf, m2p = self._xf(False), self.canvas.getCoordinateTransform()
        p = m2p.transform(xf.transform(lp))
        best = None
        for h in self.edit.handles():
            q = m2p.transform(xf.transform(QgsPointXY(h.x, h.y)))
            d = ((q.x() - p.x()) ** 2 + (q.y() - p.y()) ** 2) ** 0.5
            if d <= self.GRAB and (best is None or d < best[0]):
                best = (d, h)
        return best[1] if best else None

    def snapped(self, e):
        """The event's point in layer coordinates, on the project's snapping where it is on."""
        m = self.canvas.snappingUtils().snapToMap(e.mapPoint()) if self.canvas.snappingUtils() else None
        return self._xf().transform(m.point() if m is not None and m.isValid() else e.mapPoint())

    # ---- junctions of any shape: adding, removing and typing
    def start_adding(self, kind, options=None):
        """The next click adds an element ("arm" too); a drawn one takes points until a right-click."""
        self.adding, self.drawn = (kind, options or {}), []
        self.band.reset(GEOM_LINE)
        from .rfd.free_junction import ELEMENTS
        how = "" if kind == "arm" else ELEMENTS[kind][1]
        self.hover.emit("Click the arm's direction" if kind == "arm" else
                        "Click its points, then right-click" if how in ("polygon", "line") else
                        "Click where it goes")

    def stop_adding(self):
        on, self.adding, self.drawn = self.adding, None, []
        self.band.reset(GEOM_LINE)
        if on:
            self.added.emit()

    def add_at(self, lp):
        from .rfd import free_junction as FJ
        kind, options = self.adding
        s = self.edit.shape
        if kind != "arm" and FJ.ELEMENTS[kind][1] in ("polygon", "line"):
            self.drawn.append((lp.x(), lp.y()))
            return
        if kind == "arm":
            import json
            P = json.loads(json.dumps(s.P))
            b = math.atan2(lp.y() - s.c[1], lp.x() - s.c[0])
            P["arms"].append(dict(FJ.make_arm(P["arms"], b),
                                  length=round(max(math.hypot(lp.x() - s.c[0], lp.y() - s.c[1]), 15.0), 1)))
        else:
            P = FJ.add_element(s, kind, lp.x(), lp.y(), options)
        self._commit(self.edit.with_shape(P), "Added")
        self.stop_adding()

    def finish_drawing(self):
        from .rfd.free_junction import add_drawn
        try:
            new = self.edit.with_shape(add_drawn(self.edit.shape, self.adding[0], self.drawn))
        except ValueError as ex:
            self.failed.emit(str(ex))
            return
        self._commit(new, "Added")
        self.stop_adding()

    def remove_at(self, lp):
        """Delete the arm or element whose handle is at a point."""
        h = self.handle_at(lp)
        if h is None or self.edit.kit != "FREE" or h.key == "move":
            return False
        from .rfd.free_junction import remove
        P = remove(self.edit.shape.P, h.key)
        if not P["arms"]:
            self.failed.emit("The last arm stays: remove the junction instead")
            return False
        return self._commit(self.edit.with_shape(P), "Removed")

    def type_value(self, key, value):
        try:
            return self._commit(self.edit.set_value(key, value), "Changed")
        except ValueError as ex:
            self.failed.emit(str(ex))
            return False

    def _commit(self, new, text):
        old = self.edit
        try:
            self._store().edit_junction(new, old)
        except ValueError as ex:
            self.failed.emit(str(ex))
            return False
        self.select(new.pl.junction_id)
        self.placed.emit(text)
        return True

    def canvasDoubleClickEvent(self, e):
        if self.edit is None or self.adding:
            return
        h = self.handle_at(self._xf().transform(e.mapPoint()))
        if h is not None and h.value is not None:
            self.key = self.new = None
            self.ask.emit(h.key, h.label, float(h.value))

    def canvasPressEvent(self, e):
        if self._store() is None or e.button() != Qt.MouseButton.LeftButton:
            return
        if self.adding and self.edit is not None:
            try:
                self.add_at(self.snapped(e))
            except ValueError as ex:
                self.failed.emit(str(ex))
            return
        lp = self._xf().transform(e.mapPoint())
        h = self.handle_at(lp)
        if h is not None:
            self.key = h.key
            return
        st = self._store()
        tol = max(5.0, self.GRAB * self.canvas.mapUnitsPerPixel()) if not \
            self.canvas.mapSettings().destinationCrs().isGeographic() else 5.0
        hit = st.junctions.piece_at(lp.x(), lp.y(), tol, ("SPLAY-A", "SPLAY-S", "SPLAY-M"))
        if hit is None:
            self.select(None)
            self.hover.emit("Click a junction to show its handles")
        elif self.select(hit[1]):
            self.picked.emit(hit[1])
            self.hover.emit("Drag a handle")
        else:
            self.failed.emit("Bays and lanes have no handles here: use 'Move a piece' on their ends")

    def canvasMoveEvent(self, e):
        if self._store() is None or self.edit is None:
            return
        lp = self._xf().transform(e.mapPoint())
        self.mouse = lp
        if self.adding:
            self._preview_adding(self.snapped(e))
            return
        if self.key is not None:
            lp = self.snapped(e) if self.edit.kit == "FREE" else lp
        if self.key is None:
            h = self.handle_at(lp)
            self.setCursor(Qt.CursorShape.OpenHandCursor if h else Qt.CursorShape.ArrowCursor)
            if h:
                self.hover.emit(h.label)
            return
        self.drag(lp)

    def _preview_adding(self, lp):
        from .rfd import free_junction as FJ
        kind, options = self.adding
        s, xf = self.edit.shape, self._xf(False)
        if kind == "arm":
            lines = [[s.c, (lp.x(), lp.y())]]
        elif FJ.ELEMENTS[kind][1] in ("polygon", "line"):
            lines = [self.drawn + [(lp.x(), lp.y())]]
        else:
            try:
                P = FJ.add_element(s, kind, lp.x(), lp.y(), options)
            except ValueError as ex:
                self.hover.emit(str(ex))
                return
            t = FJ.Shape(s.c, P, self.edit.al)
            lines = [p + ([p[0]] if closed else []) for _c, p, closed in t.parts(P["elements"][-1])] \
                if kind != "turn_lane" else t.outline()
        self.band.setToGeometry(QgsGeometry.fromMultiPolylineXY(
            [[xf.transform(QgsPointXY(x, y)) for x, y in ln] for ln in lines if len(ln) > 1]), None)

    def drag(self, lp):
        """Preview the dragged handle at a point in layer coordinates."""
        try:
            new = self.edit.drag(self.key, lp.x(), lp.y())
            pcs = new.build(new.changed(self.edit))
        except ValueError as ex:
            self.hover.emit(str(ex))
            return
        self.new = new
        xf = self._xf(False)
        self.band.setToGeometry(QgsGeometry.fromMultiPolylineXY(
            [[xf.transform(QgsPointXY(x, y)) for x, y in p.pts + ([p.pts[0]] if p.closed else [])]
             for pc in pcs for p in pc.parts]), None)
        self._draw_handles(new)
        self.hover.emit(next((h.label for h in new.handles() if h.key == self.key), ""))

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            if self.adding:
                self.finish_drawing() if self.drawn else self.stop_adding()
            elif self.edit is None:
                self.canvas.unsetMapTool(self)
            else:
                self.select(None)
            return
        if e.button() == Qt.MouseButton.LeftButton and self.key is not None:
            self.drop()

    def drop(self):
        old, new, key = self.edit, self.new, self.key
        self.key = self.new = None
        self.band.reset(GEOM_LINE)
        if new is None or not new.changed(old):
            self._draw_handles()
            return 0
        text = next((h.label for h in new.handles() if h.key == key), "")
        try:
            n = self._store().edit_junction(new, old)
        except ValueError as ex:
            self.failed.emit(str(ex))
            self._draw_handles()
            return 0
        self.select(new.pl.junction_id)
        self.placed.emit(f"{text}. {n} piece(s) redrawn")
        return n

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self.adding and self.drawn:
                self.drawn.pop()
            elif self.edit is not None and self.key is None and self.mouse is not None:
                self.remove_at(self.mouse)
            e.accept()                                  # QGIS would otherwise delete the layer's selection
        elif e.key() == Qt.Key.Key_Escape:
            if self.adding:
                self.stop_adding()
            elif self.key is not None:                  # give the drag up
                self.key = self.new = None
                self.band.reset(GEOM_LINE)
                self._draw_handles()
            else:
                self.select(None)

    def deactivate(self):
        self.stop_adding()
        self.select(None)
        super().deactivate()


class MovePieceTool(QgsMapToolEmitPoint):
    """Move a placed junction piece along its road: click the piece, then where it should go (the preview
    follows the mouse). Shift moves the whole junction (where our road is the main road). The piece is rebuilt
    from its template at the new chainage, so it keeps its shape, skew and scale. Right-click or Esc cancels."""
    hover = pyqtSignal(str)
    placed = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, canvas, store_getter):
        super().__init__(canvas)
        self.canvas = canvas
        self._store = store_getter
        self.sel = None                         # (piece_uuid, junction_id, role, station of the first click, main al)
        self.band = QgsRubberBand(canvas, GEOM_LINE)
        self.band.setColor(QColor(200, 60, 160, 220))
        self.band.setWidth(2)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _xf(self, to_layer=True):
        st = self._store()
        a, b = self.canvas.mapSettings().destinationCrs(), st.junctions.layer.crs()
        return QgsCoordinateTransform(a, b, QgsProject.instance()) if to_layer else \
            QgsCoordinateTransform(b, a, QgsProject.instance())

    def _delta(self, lp):
        so = self.sel[4].station_offset(lp.x(), lp.y())
        return so.station - self.sel[3]

    def canvasMoveEvent(self, e):
        st = self._store()
        if st is None:
            return
        lp = self._xf().transform(e.mapPoint())
        if self.sel is None:
            hit = st.junctions.piece_at(lp.x(), lp.y())
            self.hover.emit("Click a junction piece to move it (Shift: the whole junction)" if hit
                            else "No junction piece here")
            return
        d = self._delta(lp)
        self.band.reset(GEOM_LINE)
        xf = self._xf(False)
        for f in st.junctions.layer.getFeatures():
            if f["piece_uuid"] != self.sel[0]:
                continue
            g = QgsGeometry(f.geometry())
            # preview: the piece shifted along the road at its own station (exact on straights)
            sta = float(f["sta"])
            al = self.sel[4]
            x0, y0, _ = al.point_at(min(max(sta, al.sta_start), al.sta_end))
            x1, y1, _ = al.point_at(min(max(sta + d, al.sta_start), al.sta_end))
            g.translate(x1 - x0, y1 - y0)
            g.transform(xf)
            self.band.addGeometry(g, None)
        self.hover.emit(f"Move {d:+.1f} m along the road - click to place")

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.cancel()

    def cancel(self):
        self.sel = None
        self.band.reset(GEOM_LINE)
        self.hover.emit("Click a junction piece to move it (Shift: the whole junction); click a bay's or lane's "
                        "start or end to drag that end")

    def canvasReleaseEvent(self, e):
        st = self._store()
        if st is None:
            return
        if e.button() == Qt.MouseButton.RightButton:
            if self.sel is not None:
                self.cancel()
            else:
                self.canvas.unsetMapTool(self)
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.click(self._xf().transform(e.mapPoint()), bool(e.modifiers() & Qt.KeyboardModifier.ShiftModifier))

    def click(self, lp, whole=False):
        st = self._store()
        if self.sel is None:
            hit = st.junctions.piece_at(lp.x(), lp.y())
            if hit is None:
                self.failed.emit("No junction piece here")
                return None
            pu, jid, role = hit
            f = st.junctions._group(pu)[0]
            from .rfd import junctions as J
            pl = J.Placement(float(f["sta"]), 0.0, role=role, main_ref=f["main_ref"] or "")
            al = st.junctions.main_of(pl)
            here = al.station_offset(lp.x(), lp.y()).station
            end = self._bay_end(f, here) if not whole else None
            self.sel = (pu, jid, role, here, al, whole, end)
            self.placed.emit(f"The bay's {end} picked - click where it should be (the other end stays)" if end
                             else "Piece picked - click where it should go")
            return None
        d = self._delta(lp)
        pu, whole, end = self.sel[0], whole or self.sel[5], self.sel[6] if len(self.sel) > 6 else None
        new_sta = self.sel[4].station_offset(lp.x(), lp.y()).station
        self.cancel()
        try:
            if end:
                mover = getattr(st, "move_bay_end", None) or st.junctions.move_bay_end
                mover(pu, end, new_sta)
                self.placed.emit(f"Bay {end} moved {d:+.1f} m")
                return 1
            if hasattr(st, "move_piece"):
                n = st.move_piece(pu, d, whole=whole)     # undoable; W1 / W2 / W5 follow the junction
            else:
                n = st.junctions.move(pu, d, whole=whole)
        except ValueError as ex:
            self.failed.emit(str(ex))
            return None
        self.placed.emit(f"{n} piece(s) moved {d:+.1f} m along the road")
        return n

    HANDLE = 8.0            # m: a click this close (along the road) to a bay's start or end drags that end

    @staticmethod
    def _bay_end(f, station):
        """'start' or 'end' when the click is on a bay's or lane's full-width start or end, else None."""
        import json
        try:
            b = json.loads(f["bay"]) if f["bay"] else None
        except (ValueError, TypeError):
            return None
        if not b or b.get("kind") == "escape ramp":
            return None
        s1, s2 = b["stations"][1], b["stations"][2]
        if abs(station - s1) <= MovePieceTool.HANDLE:
            return "start"
        if abs(station - s2) <= MovePieceTool.HANDLE:
            return "end"
        return None

    def deactivate(self):
        self.cancel()
        super().deactivate()
