"""Road Furniture Designer dock: project, sign palette, placement options, live inventory, exports."""
from __future__ import annotations

import os

from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDockWidget, QDoubleSpinBox, QFileDialog,
    QFormLayout, QFrame, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QTabWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)
from qgis.core import QgsCoordinateReferenceSystem, QgsProject

from .compat import MSG_INFO, MSG_LEVELS, MSG_SUCCESS, MSG_WARNING
from .maptool import PlaceJunctionTool, PlaceSignTool, ReshapeJunctionTool
from .rfd.junctions import BAY_KITS as J_BAY_KITS
from .rfd.alignment import alignment_names, format_station
from .rfd.legend import SCHEMES, summary as legend_summary
from .store import SignStore

SETTINGS_KEY = "road_furniture_designer/last_project"


class _busy:
    """Wait cursor while a LandXML is read, so a short pause never looks like a hang."""
    def __enter__(self):
        from qgis.PyQt.QtWidgets import QApplication
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

    def __exit__(self, *a):
        from qgis.PyQt.QtWidgets import QApplication
        QApplication.restoreOverrideCursor()
        return False


class RsdDock(QDockWidget):
    def __init__(self, iface, parent=None):
        super().__init__("Road Furniture Designer", parent)
        self.iface = iface
        self.store = None
        self.setObjectName("RoadFurnitureDesignerDock")
        w = QWidget()
        lay = QVBoxLayout(w)

        # project row
        row = QHBoxLayout()
        self.btn_new = QPushButton("New project…")
        self.btn_line = QPushButton("From a line…")
        self.btn_line.setToolTip("Start from a road drawn or traced as a line in QGIS, without a LandXML: select the "
                                 "line in its layer first, or take the longest one")
        self.btn_open = QPushButton("Open…")
        self.btn_undo = QPushButton("Undo"); self.btn_redo = QPushButton("Redo")
        for b in (self.btn_undo, self.btn_redo):
            b.setEnabled(False); b.setMaximumWidth(60)
        row.addWidget(self.btn_undo); row.addWidget(self.btn_redo)
        self.btn_guide = QPushButton("Guide")
        self.btn_guide.setMaximumWidth(60)
        self.btn_guide.setToolTip("Open the User Guide and Technical Manual (PDF) for this version")
        from .links import open_guide
        self.btn_guide.clicked.connect(open_guide)
        row.addWidget(self.btn_guide)
        first = QHBoxLayout()                           # two rows, so the dock still fits beside another panel
        for b in (self.btn_new, self.btn_line, self.btn_open):
            first.addWidget(b)
        lay.addLayout(first)
        lay.addLayout(row)
        self.lbl_project = QLabel("No project open")
        self.lbl_project.setWordWrap(True)
        lay.addWidget(self.lbl_project)

        tabs = QTabWidget()
        lay.addWidget(tabs)
        pages = {}

        # ---------------- Place tab
        pw = QWidget(); pl = QVBoxLayout(pw)
        frow = QHBoxLayout()
        self.cmb_cat = QComboBox(); self.cmb_cat.addItem("All categories")
        self.search = QLineEdit(); self.search.setPlaceholderText("Search code or name…")
        frow.addWidget(self.cmb_cat); frow.addWidget(self.search, 1)
        pl.addLayout(frow)
        self.palette = QListWidget()
        self.palette.setViewMode(QListWidget.ViewMode.IconMode)
        self.palette.setIconSize(QSize(44, 44))
        self.palette.setGridSize(QSize(112, 90))
        self.palette.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.palette.setWordWrap(True)
        self.palette.setMovement(QListWidget.Movement.Static)
        pl.addWidget(self.palette, 1)
        form = QFormLayout()
        self.cmb_size = QComboBox()
        self.cmb_facing = QComboBox(); self.cmb_facing.addItems(["Auto (by side)", "Forward", "Backward"])
        self.cmb_ref = QComboBox()
        self.cmb_ref.addItem("Centreline", None)
        self.chk_lock = QCheckBox("Fix offset at")
        self.spn_offset = QDoubleSpinBox(); self.spn_offset.setRange(0.0, 100.0)
        self.spn_offset.setSingleStep(0.5); self.spn_offset.setValue(3.5); self.spn_offset.setSuffix(" m")
        orow = QHBoxLayout(); orow.addWidget(self.chk_lock); orow.addWidget(self.spn_offset)
        self.spn_skew = QDoubleSpinBox(); self.spn_skew.setRange(-180, 180); self.spn_skew.setSuffix("°")
        self.chk_attach = QCheckBox("Add to an existing post (click on it)")
        self.chk_restrict = QCheckBox("Keep inside the corridor (RDM 0.6–3.0 m beyond the edge)")
        self.chk_mirror = QCheckBox("Mirrored (left/right version)")
        form.addRow("Size", self.cmb_size)
        form.addRow("", self.chk_mirror)
        form.addRow("Facing", self.cmb_facing)
        form.addRow("Offset from", self.cmb_ref)
        form.addRow("Offset", orow)
        form.addRow("Skew", self.spn_skew)
        form.addRow("", self.chk_attach)
        form.addRow("", self.chk_restrict)
        pl.addLayout(form)
        self.grp_legend = QGroupBox("Legend")
        gl = QVBoxLayout(self.grp_legend)
        self.txt_legend = QPlainTextEdit()
        self.txt_legend.setPlaceholderText("One destination per line, e.g.\n< Nakuru A104 18\n> Eldoret A104 140\n"
                                           "(^ ahead, < left, > right; route and km optional)")
        self.txt_legend.setFixedHeight(76)
        self.cmb_class = QComboBox()
        for k, v in SCHEMES.items():
            self.cmb_class.addItem(v["label"], k)
        self.cmb_class.setCurrentIndex(1)
        gl.addWidget(self.txt_legend); gl.addWidget(self.cmb_class)
        pl.addWidget(self.grp_legend)
        self.btn_place = QPushButton("Place signs on map")
        self.btn_place.setCheckable(True)
        pl.addWidget(self.btn_place)
        self.lbl_hover = QLabel("—"); self.lbl_hover.setStyleSheet("font-weight: bold;")
        self.lbl_last = QLabel(""); self.lbl_last.setWordWrap(True)
        pl.addWidget(self.lbl_hover); pl.addWidget(self.lbl_last)
        pages["Place"] = pw

        # ---------------- Inventory tab
        iw = QWidget(); il = QVBoxLayout(iw)
        self.lbl_totals = QLabel("")
        il.addWidget(self.lbl_totals)
        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Item", "Size", "No."])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.verticalHeader().setVisible(False)
        il.addWidget(self.tbl, 2)
        il.addWidget(QLabel("Checks"))
        self.lst_issues = QListWidget()
        il.addWidget(self.lst_issues, 1)
        rv = QHBoxLayout()
        rv.addWidget(QLabel("Furniture checks"))
        self.btn_review = QPushButton("Run checks")
        self.btn_review.setToolTip("The report's furniture checks (markings, barriers, signs, calming, junctions, bays, "
                                   "ramps, the corridor round trip) run now; double-click one to zoom to it")
        rv.addStretch(1); rv.addWidget(self.btn_review)
        il.addLayout(rv)
        self.lst_review = QListWidget()
        self.lst_review.setWordWrap(True)
        il.addWidget(self.lst_review, 1)
        self.btn_inv = QPushButton("Export inventory (Excel + CSV)…")
        self.btn_c3d = QPushButton("Export to Civil 3D (DXF)…")
        self.btn_c3d.setToolTip("Georeferenced DXF of the signs, markings, barriers and junctions to paste into "
                                "a Civil 3D drawing at the true coordinates (COPYBASE / PASTEORIG)")
        self.btn_rb = QPushButton("Import Civil 3D read-back…")
        self.btn_rb.setVisible(False)          # parked with the Dynamo link
        self.btn_recalc = QPushButton("Recompute all chainages")
        self.btn_report = QPushButton("Road furniture report (PDF + PNG sheets + Excel)…")
        for b in (self.btn_report, self.btn_inv, self.btn_c3d, self.btn_rb, self.btn_recalc):
            il.addWidget(b)
        pages["Inventory"] = iw

        # ---------------- Auto tab (rule-based proposals)
        aw = QWidget(); al_ = QVBoxLayout(aw)
        self.chk_r_curves = QCheckBox("Curves: bend / sharp-turn warnings, series + distance plate, chevrons")
        self.chk_r_grades = QCheckBox("Steep grades: W30 descent > 5 %, W31 ascent > 10 % (RDM 4.6.4)")
        self.chk_r_overtake = QCheckBox("No overtaking where crest sight distance < passing sight distance")
        for c in (self.chk_r_curves, self.chk_r_grades, self.chk_r_overtake):
            c.setChecked(True); al_.addWidget(c)
        af = QFormLayout()
        def spin(lo, hi, val, suffix, step=1.0):
            w = QDoubleSpinBox(); w.setRange(lo, hi); w.setValue(val); w.setSuffix(suffix); w.setSingleStep(step)
            return w
        self.spn_warn = spin(0, 60, 10, " km/h")
        self.spn_chev = spin(0, 80, 20, " km/h")
        self.spn_sharp = spin(0, 80, 30, " km/h")
        self.spn_e = spin(0, 12, 4, " %", 0.5)
        self.spn_clear = spin(0.6, 3.0, 1.0, " m", 0.1)
        self.spn_from = spin(-1e6, 1e6, 0, " m", 100); self.spn_to = spin(-1e6, 1e6, 0, " m", 100)
        self.cmb_crit = QComboBox()
        self.btn_crit = QPushButton("Add…")
        self.btn_crit.setToolTip("Add a criteria file (JSON) for another manual; see docs/criteria in the repository")
        self._load_criteria_list()
        self.chk_psd_red = QCheckBox("Reduced PSD for no-overtaking (RDM 1.3 Table 3.20)")
        self.chk_psd_red.setChecked(True)
        cr = QHBoxLayout(); cr.addWidget(self.cmb_crit, 1); cr.addWidget(self.btn_crit)
        af.addRow("Design criteria", cr)
        af.addRow("", self.chk_psd_red)
        self.spn_msight = QDoubleSpinBox(); self.spn_msight.setRange(0, 30); self.spn_msight.setDecimals(1)
        self.spn_msight.setSuffix(" m"); self.spn_msight.setSpecialValueText("Off (crests only)")
        self.spn_msight.setToolTip("Distance from the centreline to whatever blocks the view on the inside of bends "
                                   "(cut face, wall, vegetation), for the no-overtaking signs and centre line. "
                                   "0 checks visibility over crests only.")
        af.addRow("Sight obstruction on bends", self.spn_msight)
        af.addRow("Warn if curve speed below design by", self.spn_warn)
        af.addRow("Chevrons if below by", self.spn_chev)
        af.addRow("Sharp turn (W19/W21) if below by", self.spn_sharp)
        af.addRow("Superelevation if not in LandXML", self.spn_e)
        af.addRow("Post clearance beyond edge", self.spn_clear)
        rr = QHBoxLayout(); rr.addWidget(self.spn_from); rr.addWidget(QLabel("to")); rr.addWidget(self.spn_to)
        af.addRow("Chainage (internal) from", rr)
        al_.addLayout(af)
        self.btn_propose = QPushButton("Propose signs")
        al_.addWidget(self.btn_propose)
        self.lbl_auto = QLabel("Proposals appear with an orange ring. Review them, then accept or remove.")
        self.lbl_auto.setWordWrap(True)
        al_.addWidget(self.lbl_auto)
        self.lst_findings = QListWidget()
        al_.addWidget(self.lst_findings, 1)
        ar = QHBoxLayout()
        self.btn_accept = QPushButton("Accept all proposals")
        self.btn_reject = QPushButton("Remove all proposals")
        self.btn_accept.setToolTip("Accept every proposal: signs, and markings, studs and barriers (Linear tab)")
        self.btn_reject.setToolTip("Remove every open proposal: signs, and markings, studs and barriers")
        ar.addWidget(self.btn_accept); ar.addWidget(self.btn_reject)
        al_.addLayout(ar)
        pages["Auto"] = aw

        # ---------------- Section tab: typical section for a centreline-only LandXML
        tw = QWidget(); tl = QVBoxLayout(tw)
        self.lbl_tsource = QLabel("Road edges: —"); self.lbl_tsource.setWordWrap(True)
        tl.addWidget(self.lbl_tsource)
        tsr = QHBoxLayout()
        self.cmb_tstd = QComboBox()
        from .rfd.typical_section import STANDARD
        for k, v in STANDARD.items():
            self.cmb_tstd.addItem(k, k)
            self.cmb_tstd.setItemData(self.cmb_tstd.count() - 1, v["name"], Qt.ItemDataRole.ToolTipRole)
        from .rfd.typical_section import DEFAULT as _TS_DEFAULT
        self.cmb_tstd.setCurrentIndex(self.cmb_tstd.findData(_TS_DEFAULT))
        self.cmb_tstd.setToolTip("RDM 1.3 Tables 4.23 / 4.24, single carriageways")
        self.btn_tstd = QPushButton("Use standard")
        self.btn_tstd.setToolTip("Replace the ranges with one range of this standard section for the whole road")
        tsr.addWidget(self.cmb_tstd, 1); tsr.addWidget(self.btn_tstd)
        tl.addLayout(tsr)
        self.tbl_ts = QTableWidget(0, 4)
        self.tbl_ts.setHorizontalHeaderLabels(["From", "To", "Left", "Right"])
        self.tbl_ts.setToolTip("One row per chainage range (blank From / To: the road's start / end). Left and "
                               "right: elements from the centreline outwards as CODE width, e.g. "
                               "ETW 3.5, EPS 2.0, Walkway 3.0")
        hh = self.tbl_ts.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hh.setStretchLastSection(True)
        for col, cw in ((0, 52), (1, 52), (2, 110)):
            self.tbl_ts.setColumnWidth(col, cw)
        tl.addWidget(self.tbl_ts, 1)
        trb = QHBoxLayout()
        self.btn_tadd = QPushButton("Add range"); self.btn_tdel = QPushButton("Remove range")
        trb.addWidget(self.btn_tadd); trb.addWidget(self.btn_tdel)
        tl.addLayout(trb)
        tf = QFormLayout()

        def _spin(lo, hi, val, suffix, step, dec=2):
            sp = QDoubleSpinBox(); sp.setRange(lo, hi); sp.setDecimals(dec); sp.setSingleStep(step)
            sp.setSuffix(suffix); sp.setValue(val)
            return sp
        self.spn_ttrans = _spin(0, 500, 30, " m", 5, 0)
        self.spn_tcross = _spin(0, 10, 2.5, " %", 0.5)
        self.spn_tverge = _spin(0, 20, 4.0, " %", 0.5)
        self.spn_tfill = _spin(0.5, 10, 2.0, " : 1", 0.5, 1)
        self.spn_tcut = _spin(0.5, 10, 1.5, " : 1", 0.5, 1)
        tf.addRow("Width changes over", self.spn_ttrans)
        tf.addRow("Crossfall (paved)", self.spn_tcross)
        tf.addRow("Verge fall", self.spn_tverge)
        tf.addRow("Fill batter (H : V)", self.spn_tfill)
        tf.addRow("Cut batter (H : V)", self.spn_tcut)
        tl.addLayout(tf)
        self.chk_tover = QCheckBox("Use it even where the LandXML has a corridor")
        tl.addWidget(self.chk_tover)
        tof = QFormLayout()
        self.cmb_tothers = QComboBox()
        self.cmb_tothers.addItem("None (3.5 m assumed at junctions)", "")
        for k in STANDARD:
            self.cmb_tothers.addItem(k, k)
        self.cmb_tothers.setToolTip("Edges for the LandXML's other alignments that have no corridor, so a "
                                    "junction on them sits at their edge: a standard section from RDM 1.3 "
                                    "Tables 4.23 / 4.24")
        tof.addRow("Side roads", self.cmb_tothers)
        tl.addLayout(tof)
        tab_ = QHBoxLayout()
        self.btn_tapply = QPushButton("Apply section"); self.btn_toff = QPushButton("Switch off")
        tab_.addWidget(self.btn_tapply); tab_.addWidget(self.btn_toff)
        tl.addLayout(tab_)
        tfl = QHBoxLayout()
        self.btn_tsave = QPushButton("Save to file…"); self.btn_tload = QPushButton("Load from file…")
        self.btn_tsave.setToolTip("Keep this section for other projects (a small JSON file)")
        self.btn_tload.setToolTip("Fill the tab from a section saved from another project; then Apply")
        tfl.addWidget(self.btn_tsave); tfl.addWidget(self.btn_tload)
        tl.addLayout(tfl)
        self.btn_tfl = QPushButton("Feature lines for Civil 3D (LandXML)…")
        self.btn_tfl.setToolTip("Road edges and the widenings of bays, climbing lanes and junctions as 3D "
                                "feature lines (levels from the design profile and the section), to import "
                                "into Civil 3D as corridor targets")
        self.lbl_tinfo = QLabel("For a LandXML with only the alignment and its profiles: the edges (ETW, EPS ...) "
                                "come from this section, so signs, markings, barriers, bays and junctions use "
                                "them as they would a corridor's. Fill heights for barriers come from the design "
                                "and existing ground profiles at the centreline and the fill batter.")
        self.lbl_tinfo.setWordWrap(True)
        tl.addWidget(self.lbl_tinfo)
        pages["Section"] = tw

        # ---------------- Signs tab (by chainage)
        sw = QWidget(); sl_ = QVBoxLayout(sw)
        self.tbl_signs = QTableWidget(0, 7)
        self.tbl_signs.setHorizontalHeaderLabels(["Post", "Chainage", "Side", "Clear", "Sign", "Size", "Legend"])
        hh = self.tbl_signs.horizontalHeader()
        for c in range(7):
            hh.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch if c == 4 else QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_signs.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_signs.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_signs.verticalHeader().setVisible(False)
        sl_.addWidget(QLabel("Double-click a sign to zoom to it."))
        sl_.addWidget(self.tbl_signs, 1)
        brow = QHBoxLayout()
        self.btn_legend = QPushButton("Edit legend…")
        self.btn_renum = QPushButton("Renumber posts by chainage")
        brow.addWidget(self.btn_legend); brow.addWidget(self.btn_renum)
        sl_.addLayout(brow)
        pages["Signs"] = sw

        # ---------------- Linear tab (markings, road studs, barriers)
        lw = QWidget(); ll_ = QVBoxLayout(lw)
        lf = QFormLayout()
        self.cmb_litem = QComboBox()
        self.spn_lfrom = QDoubleSpinBox(); self.spn_lto = QDoubleSpinBox()
        for sp in (self.spn_lfrom, self.spn_lto):
            sp.setRange(-1e6, 1e6); sp.setDecimals(1); sp.setSuffix(" m"); sp.setSingleStep(10)
        self.cmb_lside = QComboBox()
        for lab, v in (("From click (map)", "click"), ("Centre", "C"), ("Left", "L"), ("Right", "R")):
            self.cmb_lside.addItem(lab, v)
        self.cmb_lref = QComboBox()
        self.spn_loff = QDoubleSpinBox(); self.spn_loff.setRange(-50, 50); self.spn_loff.setDecimals(2)
        self.spn_loff.setSuffix(" m"); self.spn_loff.setSingleStep(0.05)
        self.chk_lfix = QCheckBox("Fixed offset (else taken from the click)")
        self.chk_lnoot = QCheckBox("No-overtaking section (closer stud interval)")
        self.chk_lflip = QCheckBox("Combined line prohibits traffic against chainage")
        lr = QHBoxLayout(); lr.addWidget(self.spn_lfrom); lr.addWidget(QLabel("to")); lr.addWidget(self.spn_lto)
        lf.addRow("Item", self.cmb_litem)
        lf.addRow("Chainage (internal)", lr)
        lf.addRow("Side", self.cmb_lside)
        lf.addRow("Offset from", self.cmb_lref)
        lf.addRow("Offset", self.spn_loff)
        lf.addRow("", self.chk_lfix)
        lf.addRow("", self.chk_lnoot)
        lf.addRow("", self.chk_lflip)
        ll_.addLayout(lf)
        lb0 = QHBoxLayout()
        self.btn_ldraw = QPushButton("Draw on map (start, end; one click for crossings and humps)")
        self.btn_ldraw.setCheckable(True)
        self.btn_ladd = QPushButton("Add run at chainages")
        lb0.addWidget(self.btn_ldraw); lb0.addWidget(self.btn_ladd)
        ll_.addLayout(lb0)
        self.lbl_lhover = QLabel("")
        ll_.addWidget(self.lbl_lhover)
        mg = QGroupBox("Propose markings and studs (RDM 6.1)")
        mf = QFormLayout(mg)
        self.cmb_mclass = QComboBox()
        self.cmb_mclass.addItem("By design speed", "")
        for c in ("A", "B", "C", "D", "E", "UA", "UC", "UL"):
            self.cmb_mclass.addItem(f"Class {c}", c)
        self.cmb_mstuds = QComboBox()
        for lab, v in (("Auto (all on class A, else no-overtaking sections)", "auto"),
                       ("No-overtaking sections only", "no_overtaking"), ("Everywhere", "all"), ("None", "none")):
            self.cmb_mstuds.addItem(lab, v)
        mf.addRow("Road class", self.cmb_mclass)
        mf.addRow("Road studs", self.cmb_mstuds)
        self.spn_mwidth = QDoubleSpinBox(); self.spn_mwidth.setRange(0, 30); self.spn_mwidth.setDecimals(2)
        self.spn_mwidth.setSuffix(" m"); self.spn_mwidth.setSingleStep(0.5)
        self.spn_mwidth.setSpecialValueText("From the corridor (ETW)")
        self.spn_mwidth.setToolTip("Carriageway width between edge lines. Needed when the LandXML has no corridor "
                                   "edges; otherwise it overrides the measured width for the 5.5 m check.")
        mf.addRow("Carriageway width", self.spn_mwidth)
        self.btn_mprop = QPushButton("Propose markings")
        mf.addRow(self.btn_mprop)
        note = QLabel("The continuous centre line follows the no-overtaking zones of the Auto tab "
                      "(criteria, PSD, sight obstruction, chainage range), so it agrees with the signs.")
        note.setWordWrap(True)
        mf.addRow(note)
        ll_.addWidget(mg)
        bg = QGroupBox("Propose barriers (RDM 1.3 Fig 12.4)")
        bf = QFormLayout(bg)
        self.cmb_bground = QComboBox()
        self.chk_bjudge = QCheckBox("Also where the warrant leaves it to judgement")
        self.spn_baadt = QDoubleSpinBox(); self.spn_baadt.setRange(0, 500000); self.spn_baadt.setDecimals(0)
        self.spn_baadt.setSingleStep(1000); self.spn_baadt.setSpecialValueText("Not given")
        self.spn_baadt.setToolTip("AADT of 12,000 or more with a speed over 80 km/h gives a 0.75 m set-back "
                                  "instead of 0.5 m (RDM 1.3 12.6.6)")
        bf.addRow("Original ground", self.cmb_bground)
        bf.addRow("AADT", self.spn_baadt)
        bf.addRow("", self.chk_bjudge)
        self.btn_bprop = QPushButton("Propose barriers")
        bf.addRow(self.btn_bprop)
        ll_.addWidget(bg)
        self.tbl_lines = QTableWidget(0, 6)
        self.tbl_lines.setHorizontalHeaderLabels(["Item", "From", "To", "Side", "Qty", "Status"])
        hl = self.tbl_lines.horizontalHeader()
        for c in range(6):
            hl.setSectionResizeMode(c, QHeaderView.ResizeMode.Stretch if c == 0 else QHeaderView.ResizeMode.ResizeToContents)
        self.tbl_lines.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_lines.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_lines.verticalHeader().setVisible(False)
        ll_.addWidget(QLabel("Double-click a run to zoom to it. Edit stations, side or offset in the "
                             "attribute table; the run is redrawn."))
        ll_.addWidget(self.tbl_lines, 1)
        lb = QHBoxLayout()
        self.btn_ldel = QPushButton("Delete selected")
        self.btn_laccept = QPushButton("Accept proposed")
        self.btn_lreject = QPushButton("Remove proposed")
        lb.addWidget(self.btn_ldel); lb.addWidget(self.btn_laccept); lb.addWidget(self.btn_lreject)
        ll_.addLayout(lb)
        pages["Linear"] = lw

        # ---------------- Calming tab (humps, tables, bumps, bar markings, crossings)
        cw_ = QWidget(); cl_ = QVBoxLayout(cw_)
        cf = QFormLayout()
        from .rfd.features import KINDS
        self.cmb_fkind = QComboBox()
        for k, lab in KINDS.items():
            self.cmb_fkind.addItem(lab, k)
        self.spn_fspeed = QDoubleSpinBox(); self.spn_fspeed.setRange(20, 50); self.spn_fspeed.setSingleStep(5)
        self.spn_fspeed.setDecimals(0); self.spn_fspeed.setValue(30); self.spn_fspeed.setSuffix(" km/h")
        self.spn_fwidth = QDoubleSpinBox(); self.spn_fwidth.setRange(1, 6); self.spn_fwidth.setSingleStep(0.5)
        self.spn_fwidth.setValue(3.0); self.spn_fwidth.setSuffix(" m")
        self.chk_fsigns = QCheckBox("Warning signs on both approaches"); self.chk_fsigns.setChecked(True)
        self.cmb_fdir = QComboBox()
        for lab, v in (("Both approaches", "both"), ("Forward traffic only", "forward"),
                       ("Backward traffic only", "backward"), ("None", "none")):
            self.cmb_fdir.addItem(lab, v)
        self.cmb_fdir.setToolTip("Bar sets at the Table 2.3 distances before humps, speed tables and raised crossings "
                                 "(RDM 6.4). Sets that would fall on a junction, roundabout, crossing or another hump "
                                 "are left out and reported. None: no bar markings.")
        self.spn_fsta = QDoubleSpinBox(); self.spn_fsta.setRange(-1e6, 1e6); self.spn_fsta.setDecimals(1)
        self.spn_fsta.setSuffix(" m")
        cf.addRow("Feature", self.cmb_fkind)
        cf.addRow("Bar markings", self.cmb_fdir)
        cf.addRow("Hump crossing speed", self.spn_fspeed)
        cf.addRow("Crossing width", self.spn_fwidth)
        self.spn_frefuge = QDoubleSpinBox(); self.spn_frefuge.setRange(0, 30); self.spn_frefuge.setSingleStep(0.5)
        self.spn_frefuge.setSuffix(" m"); self.spn_frefuge.setSpecialValueText("None")
        self.spn_frefuge.setToolTip("Refuge island or median width. The crossing is split into two zebras with "
                                    "the refuge between them, on the centreline when the crossing spans it.")
        self.chk_fspan = QCheckBox("Crossing ends by two clicks")
        self.chk_fspan.setToolTip("Click one kerb, then the other: the crossing runs exactly between them "
                                  "(part of the road, a dual carriageway, a road without corridor edges)")
        cf.addRow("Refuge / median", self.spn_frefuge)
        cf.addRow("", self.chk_fspan)
        cf.addRow("", self.chk_fsigns)
        cl_.addLayout(cf)
        fb = QHBoxLayout()
        self.btn_fplace = QPushButton("Place on map"); self.btn_fplace.setCheckable(True)
        self.btn_fadd = QPushButton("Add at chainage")
        fb.addWidget(self.btn_fplace); fb.addWidget(self.spn_fsta); fb.addWidget(self.btn_fadd)
        cl_.addLayout(fb)
        self.lbl_fhover = QLabel("Signs, hump markings and bar sets are added as proposals with the feature.")
        self.lbl_fhover.setWordWrap(True)
        cl_.addWidget(self.lbl_fhover)
        self.lst_features = QListWidget()
        cl_.addWidget(self.lst_features, 1)
        self.btn_fdel = QPushButton("Remove selected feature (with its signs and markings)")
        cl_.addWidget(self.btn_fdel)
        pages["Calming"] = cw_

        # ---------------- Speed limits tab (RDM 6.2 3.5): zones chosen by the designer, signed by RFD
        zw = QWidget(); zl = QVBoxLayout(zw)
        zf = QFormLayout()
        self.cmb_zlimit = QComboBox()
        from .rfd.speedzones import LIMIT_SIGNS, LIMIT_TEXT
        for v, code in LIMIT_SIGNS.items():
            self.cmb_zlimit.addItem(f"{code}  {LIMIT_TEXT[v]}", v)
        self.spn_zfrom = QDoubleSpinBox(); self.spn_zto = QDoubleSpinBox()
        for sp in (self.spn_zfrom, self.spn_zto):
            sp.setRange(-1e6, 1e6); sp.setDecimals(1); sp.setSuffix(" m"); sp.setSingleStep(100)
        self.spn_zrep = QDoubleSpinBox(); self.spn_zrep.setRange(0, 5000); self.spn_zrep.setSingleStep(250)
        self.spn_zrep.setDecimals(0); self.spn_zrep.setSuffix(" m"); self.spn_zrep.setSpecialValueText("Middle only")
        zf.addRow("Limit", self.cmb_zlimit)
        zf.addRow("From chainage", self.spn_zfrom)
        zf.addRow("To chainage", self.spn_zto)
        zf.addRow("Repeaters every", self.spn_zrep)
        zl.addLayout(zf)
        zb = QHBoxLayout()
        self.btn_zadd = QPushButton("Add zone")
        self.btn_zsuggest = QPushButton("Propose from design speed")
        self.btn_zsuggest.setToolTip("50 km/h (built-up area) zones where the design speed is 50 km/h. The posted "
                                     "limit is your decision: check each before accepting the signs.")
        zb.addWidget(self.btn_zadd); zb.addWidget(self.btn_zsuggest)
        zl.addLayout(zb)
        self.lbl_zinfo = QLabel("Limit signs at both ends of the zone for each direction, repeaters at the middle "
                                "(RDM 6.2 3.5) and P9 where traffic leaves the zone. Signs are added as proposals.")
        self.lbl_zinfo.setWordWrap(True)
        zl.addWidget(self.lbl_zinfo)
        self.lst_zones = QListWidget()
        zl.addWidget(self.lst_zones, 1)
        self.btn_zdel = QPushButton("Remove selected zone (with its signs)")
        zl.addWidget(self.btn_zdel)
        pages["Speed limits"] = zw

        # ---------------- Junctions tab: islands and markings from the standard drawings, placed by the user
        jw = QWidget(); jl = QVBoxLayout(jw)
        jf = QFormLayout()
        self.cmb_jtype = QComboBox()
        self.cmb_jpiece = QComboBox()
        self.spn_jscale = QDoubleSpinBox(); self.spn_jscale.setRange(0.5, 2.0); self.spn_jscale.setSingleStep(0.05)
        self.spn_jscale.setValue(1.0)
        self.chk_jguides = QCheckBox("Guide lines (edges, kerb returns, Rc arcs)"); self.chk_jguides.setChecked(True)
        self.cmb_jrole = QComboBox()
        self.cmb_jrole.addItem("Our road is the main road", "main")
        self.cmb_jrole.addItem("Our road joins another road", "minor")
        self.cmb_jmajor = QComboBox()
        jf.addRow("Junction", self.cmb_jrole)
        jf.addRow("Main road", self.cmb_jmajor)
        self.chk_jboth = QCheckBox("Both legs (our road crosses it)")
        self.chk_jboth.setToolTip("Crossroads: Give Way markings, islands and an R2 sign on both of our road's "
                                  "approaches; the main-road pieces are drawn once")
        jf.addRow("", self.chk_jboth)
        jf.addRow("Type", self.cmb_jtype)
        jf.addRow("Place", self.cmb_jpiece)
        jf.addRow("Scale", self.spn_jscale)
        jf.addRow("", self.chk_jguides)
        self.chk_jsplays = QCheckBox("Visibility splays (RDM 1.3 9.5.4)"); self.chk_jsplays.setChecked(True)
        self.chk_jsplays.setToolTip("Approach (give way, Figure 9.11) and stop (Figure 9.12) sight triangles on both "
                                    "sides, from Tables 9.7 and 9.8 at the main road's design speed")
        self.spn_jspeed = QDoubleSpinBox(); self.spn_jspeed.setRange(0, 140); self.spn_jspeed.setSingleStep(10)
        self.spn_jspeed.setDecimals(0); self.spn_jspeed.setSuffix(" km/h")
        self.spn_jspeed.setSpecialValueText("From the alignment")
        self.spn_jspeed.setToolTip("Design speed of the main road for the visibility splays. 'From the alignment' "
                                   "uses its speed stations; without them 80 km/h is assumed and flagged.")
        jf.addRow("", self.chk_jsplays)
        jf.addRow("Main road speed", self.spn_jspeed)
        self.spn_awidth = QDoubleSpinBox(); self.spn_awidth.setRange(2.0, 15.0); self.spn_awidth.setSingleStep(0.5)
        self.spn_awidth.setValue(3.0); self.spn_awidth.setSuffix(" m")
        self.spn_aradius = QDoubleSpinBox(); self.spn_aradius.setRange(3.0, 25.0); self.spn_aradius.setSingleStep(1.0)
        self.spn_aradius.setValue(6.0); self.spn_aradius.setSuffix(" m")
        self.spn_aradius.setToolTip("Entry and exit radius: 6 m or more, for the turning traffic (RDM 1.3 9.11.16)")
        self.spn_alength = QDoubleSpinBox(); self.spn_alength.setRange(3.0, 60.0); self.spn_alength.setSingleStep(1.0)
        self.spn_alength.setValue(10.0); self.spn_alength.setSuffix(" m")
        self.spn_alength.setToolTip("From the road edge to the fence or boundary line: at least 10 m (Figure 9.33)")
        self.spn_rbisland = QDoubleSpinBox(); self.spn_rbisland.setRange(1.0, 60.0); self.spn_rbisland.setSingleStep(2.0)
        self.spn_rbisland.setValue(10.0); self.spn_rbisland.setSuffix(" m")
        self.spn_rbisland.setToolTip("Central island diameter (RDM 1.3 Table 10.1: 4-18 m; at least 4 m kerbed)")
        self.spn_rbicd = QDoubleSpinBox(); self.spn_rbicd.setRange(0.0, 150.0); self.spn_rbicd.setSingleStep(2.0)
        self.spn_rbicd.setSuffix(" m"); self.spn_rbicd.setSpecialValueText("Table 10.1 minimum")
        self.spn_rbicd.setToolTip("Inscribed circle diameter; the Table 10.1 minimum for the island and the 15.5 m "
                                  "articulated vehicle by default; not over 100 m")
        self.spn_rbentry = QDoubleSpinBox(); self.spn_rbentry.setRange(5.0, 60.0); self.spn_rbentry.setValue(15.0)
        self.spn_rbentry.setSuffix(" m"); self.spn_rbentry.setToolTip("Entry kerb return radius")
        self.spn_rbexit = QDoubleSpinBox(); self.spn_rbexit.setRange(5.0, 80.0); self.spn_rbexit.setValue(20.0)
        self.spn_rbexit.setSuffix(" m"); self.spn_rbexit.setToolTip("Exit kerb return radius")
        self._rbt_rows = []
        for cap, spn in (("Central island", self.spn_rbisland), ("Inscribed circle", self.spn_rbicd),
                         ("Entry radius", self.spn_rbentry), ("Exit radius", self.spn_rbexit)):
            jf.addRow(cap, spn)
            self._rbt_rows.append((jf.labelForField(spn), spn))
        self._access_rows = []
        for cap, spn in (("Access width", self.spn_awidth), ("Return radius", self.spn_aradius),
                         ("To the boundary", self.spn_alength)):
            jf.addRow(cap, spn)
            self._access_rows.append((jf.labelForField(spn), spn))
        jl.addLayout(jf)
        self.btn_jplace = QPushButton("Place on map"); self.btn_jplace.setCheckable(True)
        self.btn_jmove = QPushButton("Move a piece"); self.btn_jmove.setCheckable(True)
        self.btn_jmove.setToolTip("Click a placed piece, then where it should go along the road; hold Shift for the "
                                  "whole junction. The piece is rebuilt from its template there.")
        jrow = QHBoxLayout(); jrow.addWidget(self.btn_jplace); jrow.addWidget(self.btn_jmove)
        jl.addLayout(jrow)
        self.btn_jshape = QPushButton("Reshape"); self.btn_jshape.setCheckable(True)
        self.btn_jshape.setToolTip("Click a junction and drag its handles: the junction point, the minor road, each kerb "
                                   "return, the island, the tapers, or a roundabout's circles and arms")
        self.btn_jswap = QPushButton("Swap type")
        self.btn_jswap.setToolTip("Put the type chosen above in place of the selected junction, on the same roads. "
                                  "Dimensions you changed go back to the new type's drawing. Undo brings it back.")
        self.btn_jfit = QPushButton("Fit to plan…")
        self.btn_jfit.setToolTip("Give the selected junction's kerb returns the radii of the kerbs in a line layer")
        jrow2 = QHBoxLayout()
        for b in (self.btn_jshape, self.btn_jswap, self.btn_jfit):
            jrow2.addWidget(b)
        jl.addLayout(jrow2)
        # a junction of the user's own shape: what to add, its traffic side, and saved shapes
        self.grp_free = QGroupBox("Own shape: add to the selected junction")
        gf = QVBoxLayout(self.grp_free)
        from .rfd.free_junction import ARROWS, ELEMENTS
        self.cmb_felem = QComboBox()
        self.cmb_felem.addItem("Arm (another road)", "arm")
        for k, v in ELEMENTS.items():
            self.cmb_felem.addItem(v[0], k)
        self.cmb_farrow = QComboBox()
        for k, v in ARROWS.items():
            self.cmb_farrow.addItem(v, k)
        self.btn_fadd = QPushButton("Add on map"); self.btn_fadd.setCheckable(True)
        self.btn_fadd.setToolTip("Click where the element goes. An island of any shape or an edge line takes several "
                                 "clicks, then a right-click. Delete over a handle removes what it belongs to; a "
                                 "double-click on it lets you type the value.")
        fr = QHBoxLayout(); fr.addWidget(self.cmb_felem, 1); fr.addWidget(self.btn_fadd)
        gf.addLayout(fr); gf.addWidget(self.cmb_farrow)
        self.cmb_fdrive = QComboBox()
        self.cmb_fdrive.addItem("Traffic keeps left", "L"); self.cmb_fdrive.addItem("Traffic keeps right", "R")
        self.cmb_fdrive.setToolTip("For the lines, arrows and turning lanes of junctions of your own shape in this "
                                   "project. Signs, standard junctions and roundabouts always follow the RDM: "
                                   "traffic keeps left.")
        self.btn_fsave = QPushButton("Save shape…"); self.btn_fload = QPushButton("Use a saved shape…")
        self.btn_fload.setCheckable(True)
        self.btn_fload.setToolTip("Place a shape saved from another junction: click the centre, then the direction of "
                                  "its first arm")
        fr2 = QHBoxLayout(); fr2.addWidget(self.btn_fsave); fr2.addWidget(self.btn_fload)
        gf.addWidget(self.cmb_fdrive); gf.addLayout(fr2)
        jl.addWidget(self.grp_free)
        self._saved_shape = None
        self.spn_jaadt = QDoubleSpinBox(); self.spn_jaadt.setRange(0, 200000); self.spn_jaadt.setDecimals(0)
        self.spn_jaadt.setSingleStep(500); self.spn_jaadt.setSpecialValueText("AADT not given")
        self.spn_jaadt.setSuffix(" pcu (year 10)")
        self.spn_jtrucks = QDoubleSpinBox(); self.spn_jtrucks.setRange(0, 100000); self.spn_jtrucks.setDecimals(0)
        self.spn_jtrucks.setSingleStep(100); self.spn_jtrucks.setSpecialValueText("Trucks per day not given")
        self.spn_jtrucks.setSuffix(" trucks / day")
        self.spn_jtrucks.setToolTip("Brake check areas are recommended at about 500 trucks a day (RDM 1.3 12.5)")
        self.btn_jclimb = QPushButton("Propose climbing lanes from the profile")
        jl.addWidget(self.spn_jaadt); jl.addWidget(self.spn_jtrucks); jl.addWidget(self.btn_jclimb)
        self.lbl_jhover = QLabel("Click the junction point on the main road, then a point up the minor road.")
        self.lbl_jhover.setWordWrap(True)
        jl.addWidget(self.lbl_jhover)
        self.lst_junctions = QListWidget()
        jl.addWidget(self.lst_junctions, 1)
        from qgis.gui import QgsCheckableComboBox
        self.cmb_jobst = QgsCheckableComboBox()
        self.cmb_jobst.setDefaultText("Obstruction layers")
        self.cmb_jobst.setToolTip("Layers with buildings, trees, fences, walls, kiosks ... to check against the splays")
        self.btn_jobst = QPushButton("Check splays")
        self.btn_jobst.setToolTip("Find features of the ticked layers inside the visibility splays; they are listed "
                                  "here and in the report's furniture checks")
        jo = QHBoxLayout(); jo.addWidget(self.cmb_jobst, 1); jo.addWidget(self.btn_jobst)
        jl.addLayout(jo)
        self.grp_jprops = QGroupBox("Properties of the selected item")
        gp = QVBoxLayout(self.grp_jprops)
        self.tbl_jprops = QTableWidget(0, 4)
        self.tbl_jprops.setHorizontalHeaderLabels(["Parameter", "Value", "Default", "Reason"])
        self.tbl_jprops.setToolTip("Change a value and press Apply: the item is rebuilt from its template. A value "
                                   "away from its default (the RDM drawing or clause) is listed in the furniture "
                                   "checks as a departure, with the reason you give")
        self.tbl_jprops.verticalHeader().setVisible(False)
        self.tbl_jprops.horizontalHeader().setStretchLastSection(True)
        for col, cw in ((0, 120), (1, 60), (2, 60)):
            self.tbl_jprops.setColumnWidth(col, cw)
        gp.addWidget(self.tbl_jprops)
        self.btn_jprops = QPushButton("Apply properties")
        gp.addWidget(self.btn_jprops)
        jl.addWidget(self.grp_jprops)
        jb = QHBoxLayout()
        self.btn_jscale = QPushButton("Apply scale to selected")
        self.btn_jdel = QPushButton("Remove selected junction")
        jb.addWidget(self.btn_jscale); jb.addWidget(self.btn_jdel)
        jl.addLayout(jb)
        pages["Junctions + bays"] = jw
        # one tab per job: signs placed and listed together, every export with the inventory
        sp = QWidget(); spl = QVBoxLayout(sp); spl.setContentsMargins(0, 0, 0, 0)
        spl.addWidget(pages["Place"])
        lbl_placed = QLabel("<b>Placed signs</b>")
        spl.addWidget(lbl_placed)
        spl.addWidget(pages["Signs"], 1)
        il.insertWidget(il.indexOf(self.btn_rb), self.btn_tfl)
        for name, page in (("Section", pages["Section"]), ("Signs", sp), ("Auto", pages["Auto"]),
                           ("Linear", pages["Linear"]), ("Calming", pages["Calming"]),
                           ("Speed limits", pages["Speed limits"]), ("Junctions + bays", pages["Junctions + bays"]),
                           ("Outputs", pages["Inventory"])):
            tabs.addTab(page, name)
        self.tabs = tabs
        self._scroll_tabs(tabs)
        self.tabs.setCurrentIndex(1)
        lay.setContentsMargins(4, 4, 4, 4)
        self.setWidget(w)

        from .maptool import PlaceRunTool
        self.run_tool = PlaceRunTool(iface.mapCanvas(), lambda: self.store, self.run_settings)
        self.run_tool.hover.connect(self._run_hover)
        self.run_tool.placed.connect(self._run_placed)
        self.run_tool.failed.connect(lambda t: self.iface.messageBar().pushMessage("Road Furniture Designer", t, MSG_WARNING, 5))
        self.jn_tool = PlaceJunctionTool(iface.mapCanvas(), lambda: self.store, self.junction_settings)
        self.jn_tool.hover.connect(self.lbl_jhover.setText)
        self.jn_tool.placed.connect(lambda t: (self.lbl_jhover.setText(t), self.refresh()))
        iface.mapCanvas().mapToolSet.connect(
            lambda new, old: self.btn_jplace.setChecked(False) if old is self.jn_tool and new is not self.jn_tool else None)
        self.jn_tool.failed.connect(lambda t: self.iface.messageBar().pushMessage("Road Furniture Designer", t, MSG_WARNING, 5))
        self.run_tool.deactivated.connect(lambda: (self.btn_ldraw.setChecked(False), self.btn_fplace.setChecked(False)))
        self.tool = PlaceSignTool(iface.mapCanvas(), lambda: self.store, self.settings)
        self.tool.hover.connect(self.lbl_hover.setText)
        self.tool.placed.connect(lambda t: self.lbl_last.setText("Placed: " + t))
        self.tool.failed.connect(lambda t: self.iface.messageBar().pushMessage("Road Furniture Designer", t, MSG_WARNING, 4))
        self.tool.deactivated.connect(lambda: self.btn_place.setChecked(False))

        self.btn_new.clicked.connect(self.new_project)
        self.btn_line.clicked.connect(self.new_from_line)
        self.btn_open.clicked.connect(self.open_project)
        self.search.textChanged.connect(self._filter)
        self.palette.currentItemChanged.connect(self._sign_selected)
        self.btn_place.toggled.connect(self._toggle_place)
        self.btn_inv.clicked.connect(self.export_inventory)
        self.btn_c3d.clicked.connect(self.export_civil3d)
        self.btn_rb.clicked.connect(self.import_readback)
        self.btn_recalc.clicked.connect(lambda: self.store and self.store.recompute_all())
        self.btn_renum.clicked.connect(self.renumber)
        self.btn_propose.clicked.connect(self.run_auto)
        self.btn_crit.clicked.connect(self.add_criteria_file)
        self.btn_report.clicked.connect(self.export_report)
        self.btn_accept.clicked.connect(self.accept_all_proposals)
        self.btn_reject.clicked.connect(self.remove_all_proposals)
        self.lst_findings.itemDoubleClicked.connect(self._zoom_finding)
        self.btn_legend.clicked.connect(self.edit_legend)
        self.cmb_cat.currentIndexChanged.connect(lambda _: self._filter(self.search.text()))
        self.tbl_signs.cellDoubleClicked.connect(self._zoom_to)
        self.tbl_lines.cellDoubleClicked.connect(self._zoom_line)
        self.btn_ladd.clicked.connect(self.add_line_run)
        self.btn_ldel.clicked.connect(self.delete_line_runs)
        self.btn_laccept.clicked.connect(lambda: self.store and self.store.lines.accept_proposals())
        self.cmb_lside.currentIndexChanged.connect(self._line_side_changed)
        self.btn_lreject.clicked.connect(lambda: self.store and self.store.lines.remove_proposals())
        self.btn_mprop.clicked.connect(self.propose_markings)
        self.btn_bprop.clicked.connect(self.propose_barriers)
        self.btn_ldraw.toggled.connect(lambda on: self._toggle_run_tool(on, "run"))
        self.btn_fplace.toggled.connect(lambda on: self._toggle_run_tool(on, "feature"))
        self.btn_fadd.clicked.connect(self.add_feature_at)
        self.btn_fdel.clicked.connect(self.remove_feature)
        self.lst_features.itemDoubleClicked.connect(self._zoom_feature)
        self.btn_jplace.toggled.connect(self._toggle_junction_tool)
        from .maptool import MovePieceTool
        self.mv_tool = MovePieceTool(iface.mapCanvas(), lambda: self.store)
        self.mv_tool.hover.connect(self.lbl_jhover.setText)
        self.mv_tool.placed.connect(lambda t: (self.lbl_jhover.setText(t), self.refresh()))
        self.mv_tool.failed.connect(lambda t: self.iface.messageBar().pushMessage("Road Furniture Designer", t,
                                                                                 MSG_WARNING, 5))
        self.mv_tool.deactivated.connect(lambda: self.btn_jmove.setChecked(False))
        self.btn_jmove.toggled.connect(self._toggle_move_tool)
        self.sh_tool = ReshapeJunctionTool(iface.mapCanvas(), lambda: self.store)
        self.sh_tool.hover.connect(self.lbl_jhover.setText)
        self.sh_tool.placed.connect(self._reshaped)
        self.sh_tool.failed.connect(
            lambda m: iface.messageBar().pushMessage("Road Furniture Designer", m, MSG_WARNING, 6))
        self.sh_tool.picked.connect(self._select_junction)
        self.sh_tool.deactivated.connect(lambda: self.btn_jshape.setChecked(False))
        self.btn_jshape.toggled.connect(self._toggle_shape_tool)
        self.jn_tool.shaped.connect(self._shape_placed)
        self.sh_tool.ask.connect(self._ask_value)
        self.sh_tool.added.connect(lambda: self.btn_fadd.setChecked(False))
        self.btn_fadd.toggled.connect(self._toggle_adding)
        self.cmb_felem.currentIndexChanged.connect(self._element_changed)
        self.cmb_farrow.currentIndexChanged.connect(self._element_changed)
        self.cmb_fdrive.currentIndexChanged.connect(self._drive_changed)
        self.btn_fsave.clicked.connect(self.save_shape)
        self.btn_fload.toggled.connect(self._toggle_saved_shape)
        self.lst_junctions.currentItemChanged.connect(lambda *_: self._show_free())
        self._element_changed()
        self.btn_jswap.clicked.connect(self.swap_junction)
        self.btn_jfit.clicked.connect(self.fit_junction)
        self.btn_jclimb.clicked.connect(self.propose_climbing_lanes)
        self.btn_jobst.clicked.connect(self.check_splays)
        self.tabs.currentChanged.connect(
            lambda i: self.tabs.tabText(i) == "Junctions + bays" and self._fill_obstruction_layers())
        self.tabs.currentChanged.connect(self._leave_tab)
        self.cmb_jrole.currentIndexChanged.connect(self._junction_role_changed)
        self._junction_role_changed()
        self.cmb_jtype.currentIndexChanged.connect(self._fill_junction_pieces)
        self.btn_jdel.clicked.connect(self.remove_junction)
        self.btn_jscale.clicked.connect(self.rescale_junction)
        self.btn_jprops.clicked.connect(self.apply_junction_properties)
        self.lst_junctions.currentItemChanged.connect(lambda *_: self._fill_junction_properties())
        self.btn_undo.clicked.connect(self.undo)
        self.btn_redo.clicked.connect(self.redo)
        self.lst_junctions.itemDoubleClicked.connect(self._zoom_junction)
        self._fill_junction_types()
        self.btn_zadd.clicked.connect(self.add_speed_zone)
        self.btn_tstd.clicked.connect(self._ts_use_standard)
        self.btn_tadd.clicked.connect(self._ts_add_row)
        self.btn_tdel.clicked.connect(lambda: self.tbl_ts.removeRow(self.tbl_ts.currentRow())
                                      if self.tbl_ts.currentRow() >= 0 else None)
        self.btn_tapply.clicked.connect(self.apply_typical_section)
        self.btn_toff.clicked.connect(self.switch_off_typical_section)
        self.btn_tsave.clicked.connect(self.save_typical_section)
        self.btn_tload.clicked.connect(self.load_typical_section)
        self.btn_tfl.clicked.connect(self.export_feature_lines)
        self.btn_review.clicked.connect(self.run_review)
        self.lst_review.itemDoubleClicked.connect(self._zoom_finding)
        self.btn_zsuggest.clicked.connect(self.suggest_speed_zones)
        self.btn_zdel.clicked.connect(self.remove_speed_zone)
        self.chk_lfix.toggled.connect(self.spn_loff.setEnabled)
        self.spn_loff.setEnabled(False)
        self._set_enabled(False)

    @staticmethod
    def _scroll_tabs(tabs):
        """Each tab scrolls inside the dock, so the dock never needs more height than the screen gives it.

        Without this the dock's minimum height is the tallest tab's (the Auto tab is over 900 px), the
        bottom buttons fall off a 1080p screen and Qt may squeeze the dock out when a neighbouring
        panel is resized."""
        for i in range(tabs.count()):
            page, label = tabs.widget(i), tabs.tabText(i)
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.Shape.NoFrame)
            sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            tabs.removeTab(i)
            sa.setWidget(page)
            tabs.insertTab(i, sa, label)
        for lw in tabs.findChildren(QListWidget) + tabs.findChildren(QTableWidget):
            lw.setMinimumHeight(90)             # lists keep a usable height when the tab scrolls
        RsdDock._narrow(tabs)
        tabs.setUsesScrollButtons(True)
        tabs.setCurrentIndex(0)

    # captions too long for a narrow dock: short text on the widget, the full one as its tooltip
    SHORT = {
        "Keep inside the corridor (RDM 0.6–3.0 m beyond the edge)": "Keep inside the corridor (RDM 2.4)",
        "Add to an existing post (click on it)": "Add to an existing post",
        "Curves: bend / sharp-turn warnings, series + distance plate, chevrons": "Curves: warnings, plates, chevrons",
        "Steep grades: W30 descent > 5 %, W31 ascent > 10 % (RDM 4.6.4)": "Steep grades: W30 / W31",
        "No overtaking where crest sight distance < passing sight distance": "No overtaking where sight < PSD",
        "Reduced PSD for no-overtaking (RDM 1.3 Table 3.20)": "Reduced PSD (RDM 1.3 Table 3.20)",
        "Combined line prohibits traffic against chainage": "CLS: against chainage",
        "Also where the warrant leaves it to judgement": "Also where left to judgement",
        "No-overtaking section (closer stud interval)": "Closer studs (no overtaking)",
        "Fixed offset (else taken from the click)": "Fixed offset",
        "Guide lines (edges, kerb returns, Rc arcs)": "Guide lines",
        "Road furniture report (PDF + PNG sheets + Excel)…": "Road furniture report…",
        "Export to Civil 3D (DXF)…": "Export to Civil 3D (DXF)…",
        "Remove selected feature (with its signs and markings)": "Remove selected feature",
        "Remove selected zone (with its signs)": "Remove selected zone",
        "Draw on map (start, end; one click for crossings and humps)": "Draw on map",
        "Propose markings and studs (RDM 6.1)": "Propose markings (RDM 6.1)",
        "Propose barriers (RDM 1.3 Fig 12.4)": "Propose barriers (RDM 1.3)",
    }

    @staticmethod
    def _narrow(root):
        """Let every tab shrink to about 360 px wide: combos, captions, form rows and labels."""
        from qgis.PyQt.QtWidgets import QAbstractButton

        for cb in root.findChildren(QComboBox):
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(12)
            cb.setMinimumWidth(120)             # Qt keeps the old minimum size hint after a policy change
            cb.currentTextChanged.connect(cb.setToolTip)
            cb.setToolTip(cb.currentText())
        for b in root.findChildren(QAbstractButton):
            full = b.text()
            if full in RsdDock.SHORT:
                b.setText(RsdDock.SHORT[full])
                b.setToolTip(full + (("\n" + b.toolTip()) if b.toolTip() else ""))
        for gb in root.findChildren(QGroupBox):    # a group box is never narrower than its title
            full = gb.title()
            if full in RsdDock.SHORT:
                gb.setTitle(RsdDock.SHORT[full])
                gb.setToolTip(full)
        for lab in root.findChildren(QLabel):
            lab.setWordWrap(True)               # hover read-outs and results arrive later, often long
        for fl in root.findChildren(QFormLayout):
            fl.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        from qgis.PyQt.QtWidgets import QBoxLayout, QLayout

        def refresh():                          # drop minimum sizes cached before the changes
            for lay in root.findChildren(QLayout):
                lay.invalidate()
            for w in root.findChildren(QWidget):
                w.updateGeometry()
        refresh()
        for row in root.findChildren(QHBoxLayout):
            if row.minimumSize().width() > RsdDock.ROW_MAX:
                row.setDirection(QBoxLayout.Direction.TopToBottom)    # side-by-side buttons stack when too wide
        refresh()

    ROW_MAX = 340

    def page(self, label):
        """The content widget of a tab (inside its scroll area)."""
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i) == label:
                return self.tabs.widget(i).widget()
        return None

    # ------------------------------------------------------------------ state
    def accept_all_proposals(self):
        if not self.store:
            return
        with _busy():
            self.store.accept_proposals()
            self.store.lines.accept_proposals()

    def remove_all_proposals(self):
        if not self.store:
            return
        with _busy():
            self.store.remove_proposals()
            self.store.lines.remove_proposals()

    def _set_enabled(self, on):
        for wdg in (self.btn_place, self.palette, self.btn_inv, self.btn_c3d, self.btn_rb, self.btn_recalc,
                    self.btn_renum, self.btn_legend, self.btn_propose, self.btn_accept, self.btn_reject,
                    self.btn_report, self.btn_tapply, self.btn_tstd, self.btn_tadd, self.btn_tdel, self.btn_tsave,
                    self.btn_tload, self.btn_tfl, self.btn_review):
            wdg.setEnabled(on)
        if not on:
            self.btn_toff.setEnabled(False)

    def settings(self):
        it = self.palette.currentItem()
        facing = ["Auto", "Forward", "Backward"][self.cmb_facing.currentIndex()]
        size = self.cmb_size.currentData() or self.cmb_size.currentText() or None
        sd = self.store.cat.signs.get(it.data(Qt.ItemDataRole.UserRole)) if (it and self.store) else None
        legend = self.txt_legend.toPlainText().strip() if (sd and sd.legend) else ""
        return {"code": it.data(Qt.ItemDataRole.UserRole) if it else None, "size": size,
                "legend": legend, "road_class": self.cmb_class.currentData() if legend else "",
                "mirror": self.chk_mirror.isChecked() and self.chk_mirror.isEnabled(),
                "facing": facing, "skew": self.spn_skew.value(),
                "lock_offset": self.spn_offset.value() if self.chk_lock.isChecked() else None,
                "edge_ref": self.cmb_ref.currentData(),
                "restrict": self.chk_restrict.isChecked() and self.chk_restrict.isEnabled(),
                "attach": self.chk_attach.isChecked()}

    def _fill_project_info(self):
        """Project summary and the edge-reference choices: again whenever the edges change."""
        store, al = self.store, self.store.al
        sp = ", ".join(f"{v:.0f} km/h from {format_station(al.display_station(s), 0)}" for s, v in al.speeds) \
            or "<span style='color:#c0392b'>none in LandXML (80 km/h assumed; check the Civil 3D design criteria)</span>"
        self.lbl_project.setText(
            f"<b>{os.path.basename(store.gpkg)}</b><br>Alignment {al.name}: "
            f"{al.sta_start:.0f}–{al.sta_end:.0f} m<br>Design speed: {sp}"
            + (f"<br>Road edges: {', '.join(al.edges.codes())}"
               + (" <span style='color:#b9770e'>(typical section, assumed)</span>"
                  if store.edge_source == "typical section" else "") if al.edges
               else "<br>Road edges: <span style='color:#c0392b'>none in LandXML (set a typical section on the Section tab)</span>")
            + (f"<br>Vertical profile: {len(al.profile.curves)} curves" if al.profile
               else "<br>Vertical profile: <span style='color:#c0392b'>none in LandXML (no grade or sight checks)</span>")
            + (f"<br>Superelevation: {len(al.superelevation)} curves" if getattr(al, "superelevation", None)
               else "<br>Superelevation: <span style='color:#c0392b'>none in LandXML (4 % assumed)</span>")
            + f"<br>Catalogue {store.cat.version}")
        self._fill_palette()
        self.cmb_ref.clear()
        self.cmb_ref.addItem("Centreline", None)
        if al.edges:
            for c in al.edges.codes():
                self.cmb_ref.addItem(f"{c} (road edge)", c)
            ref = store.default_edge_ref()
            if ref:
                self.cmb_ref.setCurrentIndex(self.cmb_ref.findData(ref))
                self.spn_offset.setValue(1.0)

    # ------------------------------------------------------------------ Section tab
    @staticmethod
    def _ts_side_text(side):
        return ", ".join(f"{c} {w:g}" for c, w in side)

    @staticmethod
    def _ts_parse_side(text):
        out = []
        for part in (text or "").replace(";", ",").split(","):
            bits = part.split()
            if not bits:
                continue
            if len(bits) < 2:
                raise ValueError(f"'{part.strip()}': give a code and a width, e.g. ETW 3.5")
            out.append((" ".join(bits[:-1]), float(bits[-1])))
        return out

    def _ts_set_row(self, r, rng):
        vals = ["" if rng.start is None else f"{self.store.al.display_station(rng.start):.0f}" if self.store
                else f"{rng.start:.0f}",
                "" if rng.end is None else f"{self.store.al.display_station(rng.end):.0f}" if self.store
                else f"{rng.end:.0f}",
                self._ts_side_text(rng.left), self._ts_side_text(rng.right)]
        for c, v in enumerate(vals):
            self.tbl_ts.setItem(r, c, QTableWidgetItem(v))

    def _ts_add_row(self):
        from .rfd.typical_section import STANDARD, SectionRange
        side = STANDARD[self.cmb_tstd.currentData()]["side"]
        r = self.tbl_ts.rowCount()
        self.tbl_ts.insertRow(r)
        self._ts_set_row(r, SectionRange(list(side), list(side)))

    def _ts_use_standard(self):
        self.tbl_ts.setRowCount(0)
        self._ts_add_row()

    def _fill_typical_section(self):
        from .rfd.typical_section import TypicalSection
        st = self.store
        src = st.edge_source
        has_corridor = bool(getattr(st.al, "corridor_edges", None))
        self.lbl_tsource.setText(
            "Road edges from the <b>corridor</b> in the LandXML." if src == "corridor" else
            "Road edges from the <b>typical section</b> (assumed until a corridor comes back from Civil 3D)."
            if src == "typical section" else
            "<span style='color:#c0392b'>The LandXML has no corridor: set a typical section and apply it.</span>")
        ts = st.typical or TypicalSection()
        self.tbl_ts.setRowCount(0)
        for rng in ts.ranges:
            r = self.tbl_ts.rowCount(); self.tbl_ts.insertRow(r); self._ts_set_row(r, rng)
        if not ts.ranges and not has_corridor:
            self._ts_use_standard()
        for sp, v in ((self.spn_ttrans, ts.transition), (self.spn_tcross, ts.crossfall),
                      (self.spn_tverge, ts.verge_fall), (self.spn_tfill, ts.fill_batter),
                      (self.spn_tcut, ts.cut_batter)):
            sp.setValue(v)
        self.chk_tover.setChecked(ts.use_over_corridor)
        self.cmb_tothers.setCurrentIndex(max(0, self.cmb_tothers.findData(ts.others)))
        self.chk_tover.setEnabled(has_corridor)
        self.btn_toff.setEnabled(st.typical is not None)

    def typical_section(self):
        """The section as set on the tab (ValueError with the row on a bad entry)."""
        from .rfd.typical_section import SectionRange, TypicalSection
        ranges = []
        for r in range(self.tbl_ts.rowCount()):
            cell = [(self.tbl_ts.item(r, c).text().strip() if self.tbl_ts.item(r, c) else "") for c in range(4)]
            try:
                a = self.store.al.internal_station(float(cell[0])) if cell[0] else None
                b = self.store.al.internal_station(float(cell[1])) if cell[1] else None
                ranges.append(SectionRange(self._ts_parse_side(cell[2]), self._ts_parse_side(cell[3]), a, b,
                                           f"range {r + 1}"))
            except ValueError as e:
                raise ValueError(f"Row {r + 1}: {e}") from None
        ts = TypicalSection(ranges, self.spn_ttrans.value(), self.spn_tcross.value(), self.spn_tverge.value(),
                            self.spn_tfill.value(), self.spn_tcut.value(), self.chk_tover.isChecked())
        ts.others = self.cmb_tothers.currentData() or ""
        return ts

    def apply_typical_section(self):
        if not self.store:
            return
        try:
            ts = self.typical_section()
        except ValueError as e:
            self.iface.messageBar().pushMessage("Road Furniture Designer", str(e), MSG_WARNING, 8)
            return
        problems = ts.check(self.store.al)
        if problems and any("no section range" in p or "overlap" in p for p in problems):
            self.iface.messageBar().pushMessage("Road Furniture Designer", "; ".join(problems), MSG_WARNING, 10)
            return
        applied, problems = self.store.set_typical_section(ts)
        self._after_edges_changed()
        from .rfd.typical_section import compare
        diff = compare(self.store.al, ts)
        if applied:
            msg = "Road edges rebuilt from the typical section"
            msg += (": " + "; ".join(problems)) if problems else "."
            if diff:
                msg += " Against the corridor: " + "; ".join(diff)
        else:
            msg = ("Typical section saved; the corridor in the LandXML is used. Tick 'Use it even where the "
                   "LandXML has a corridor' to use the section instead.")
            if diff:
                msg += " Corridor against the section: " + "; ".join(diff)
        self.iface.messageBar().pushMessage("Road Furniture Designer", msg,
                                            MSG_WARNING if problems else MSG_SUCCESS, 10)

    SECTION_FILTER = "RFD typical section (*.rfdsection.json *.json)"

    def save_typical_section(self):
        import json
        try:
            ts = self.typical_section()
        except ValueError as e:
            self.iface.messageBar().pushMessage("Road Furniture Designer", str(e), MSG_WARNING, 8)
            return
        p, _ = QFileDialog.getSaveFileName(self, "Save typical section", "section.rfdsection.json",
                                           self.SECTION_FILTER)
        if not p:
            return
        d = ts.to_dict()
        for r in d["ranges"]:                       # chainages as shown, so the file reads like the tab
            for k in ("start", "end"):
                if r[k] is not None and self.store:
                    r[k] = round(self.store.al.display_station(r[k]), 3)
        d["schema"] = "rfd-typical-section/1"
        with open(p, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
        self.iface.messageBar().pushMessage("Road Furniture Designer", f"Section saved to {p}", MSG_INFO, 5)

    def load_typical_section(self):
        import json
        from .rfd.typical_section import TypicalSection
        p, _ = QFileDialog.getOpenFileName(self, "Load typical section", "", self.SECTION_FILTER)
        if not p:
            return
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            if "ranges" not in d:
                raise ValueError("not a typical section file")
            ts = TypicalSection.from_dict(d)
        except (OSError, ValueError, TypeError, KeyError) as e:
            self.iface.messageBar().pushMessage("Road Furniture Designer", f"Could not read {p}: {e}",
                                                MSG_WARNING, 8)
            return
        al = self.store.al if self.store else None
        for rng in ts.ranges:                        # back to internal stations of this alignment
            for k in ("start", "end"):
                v = getattr(rng, k)
                if v is not None and al is not None:
                    setattr(rng, k, al.internal_station(float(v)))
        self.tbl_ts.setRowCount(0)
        for rng in ts.ranges:
            r = self.tbl_ts.rowCount(); self.tbl_ts.insertRow(r); self._ts_set_row(r, rng)
        for sp, v in ((self.spn_ttrans, ts.transition), (self.spn_tcross, ts.crossfall),
                      (self.spn_tverge, ts.verge_fall), (self.spn_tfill, ts.fill_batter),
                      (self.spn_tcut, ts.cut_batter)):
            sp.setValue(v)
        self.iface.messageBar().pushMessage("Road Furniture Designer",
                                            "Section loaded: check the chainages, then Apply section.", MSG_INFO, 6)

    def export_feature_lines(self):
        if not self.store:
            return
        base = os.path.splitext(self.store.gpkg)[0]
        p, _ = QFileDialog.getSaveFileName(self, "Feature lines for Civil 3D", base + "_feature_lines.xml",
                                           "LandXML (*.xml)")
        if not p:
            return
        try:
            with _busy():
                n, notes = self.store.export_feature_lines(p)
        except ValueError as e:
            QMessageBox.warning(self, "Road Furniture Designer", str(e))
            return
        self.iface.messageBar().pushMessage(
            "Road Furniture Designer", f"{n} feature line(s) → {p}. In Civil 3D: Insert → LandXML; they go to "
            f"site RFD." + (" " + " ".join(notes) if notes else ""), MSG_WARNING if notes else MSG_SUCCESS, 12)

    def switch_off_typical_section(self):
        if not self.store:
            return
        self.store.set_typical_section(None)
        self._after_edges_changed()
        self.iface.messageBar().pushMessage(
            "Road Furniture Designer", "Typical section switched off" +
            (": the corridor's edges are used." if self.store.al.edges else ": no road edges now."), MSG_INFO, 6)

    def _after_edges_changed(self):
        self.chk_restrict.setEnabled(bool(self.store.al.edges))
        self._fill_project_info()
        self._fill_typical_section()
        self._fill_linear_controls()
        self.refresh()

    def set_store(self, store):
        self.store = store
        store.add_to_project()
        store.changed.connect(self.refresh)
        self._fill_linear_controls()
        self._fill_ground_choices()
        self._fill_junction_majors()
        self._fill_obstruction_layers()
        self._show_free()                               # the project's own traffic side
        crit = store.meta.get("criteria")
        if crit:
            i = self.cmb_crit.findData(crit)
            if i >= 0:
                self.cmb_crit.setCurrentIndex(i)
            else:
                self.iface.messageBar().pushMessage(
                    "Road Furniture Designer", f"This project uses criteria '{crit}', which is not available here; "
                    f"add its file on the Auto tab.", MSG_WARNING, 8)
        store.message.connect(lambda t, lin: self.iface.messageBar().pushMessage("Road Furniture Designer", t,
                                                                            MSG_LEVELS.get(lin, MSG_INFO), 5))
        self._fill_project_info()
        self._fill_typical_section()
        al = store.al
        if store.typical is not None and store.edge_source == "corridor":
            from .rfd.typical_section import compare
            diff = compare(al, store.typical)
            self.iface.messageBar().pushMessage(
                "Road Furniture Designer", "The LandXML now has a corridor: its edges are used instead of the "
                "typical section" + (". Differences: " + "; ".join(diff) if diff else ", and they match it."),
                MSG_WARNING if diff else MSG_INFO, 12)
        self.spn_from.setValue(al.sta_start); self.spn_to.setValue(al.sta_end)
        self.chk_restrict.setEnabled(bool(al.edges))
        self.chk_restrict.setChecked(bool(al.edges))
        self._set_enabled(True)
        QgsProject.instance().writeEntry("RoadFurnitureDesigner", "gpkg", store.gpkg)
        self.refresh()

    def _fill_palette(self):
        self.palette.clear()
        cats = self.store.cat.categories()
        self.cmb_cat.blockSignals(True)
        self.cmb_cat.clear(); self.cmb_cat.addItem("All categories"); self.cmb_cat.addItems(cats)
        self.cmb_cat.blockSignals(False)
        import re
        def key(c):
            return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", c)]
        for sd in sorted(self.store.cat.signs.values(), key=lambda s: (cats.index(s.category), key(s.code))):
            it = QListWidgetItem(QIcon(sd.svg()), f"{sd.code}\n{sd.name}")
            it.setData(Qt.ItemDataRole.UserRole, sd.code)
            it.setData(Qt.ItemDataRole.UserRole + 1, sd.category)
            it.setToolTip(f"{sd.code}: {sd.name}\n{sd.category}  ·  RDM 6.2 Fig. {sd.figure} (p. {sd.page})"
                          + (f"\n{sd.note}" if sd.note else ""))
            self.palette.addItem(it)
        if self.palette.count():
            self.palette.setCurrentRow(0)

    def _filter(self, text):
        t = text.lower()
        cat = self.cmb_cat.currentText() if self.cmb_cat.currentIndex() > 0 else None
        for i in range(self.palette.count()):
            it = self.palette.item(i)
            hit = t in it.text().lower().replace("\n", " ")
            it.setHidden(not hit or (cat is not None and it.data(Qt.ItemDataRole.UserRole + 1) != cat))

    def _sign_selected(self, cur, _prev=None):
        self.cmb_size.clear()
        if cur is None or self.store is None:
            return
        sd = self.store.cat.signs[cur.data(Qt.ItemDataRole.UserRole)]
        if sd.size_rule and self.store.al.speeds or sd.size_rule == "expressway":
            self.cmb_size.addItem("Auto (RDM, by design speed)", "Auto")
        for z in sd.sizes:
            self.cmb_size.addItem(z, z)
        if self.cmb_size.findData("Auto") < 0:
            self.cmb_size.setCurrentIndex(max(0, self.cmb_size.findData(sd.default_size)))
        self.chk_mirror.setEnabled(sd.mirror)
        if not sd.mirror:
            self.chk_mirror.setChecked(False)
        self.grp_legend.setEnabled(bool(sd.legend))
        self.grp_legend.setTitle("Legend" + {"directional": " (destinations)", "plate": " (plate text)",
                                             "label": " (optional text)"}.get(sd.legend or "", " (not used)"))
        self.cmb_class.setEnabled(sd.legend == "directional")

    def _toggle_place(self, on):
        canvas = self.iface.mapCanvas()
        if on:
            canvas.setMapTool(self.tool)
        elif canvas.mapTool() is self.tool:
            canvas.unsetMapTool(self.tool)

    def refresh(self):
        if self.store is None:
            return
        self._update_undo()
        rows, sl = self.store.summary()
        self.tbl.setRowCount(len(rows))
        for r, (grp, item, desc, size, n) in enumerate(rows):
            label = desc if grp == "Sign face" else f"{grp}: {desc}"
            for c, v in enumerate([label, size, str(n)]):
                cell = QTableWidgetItem(v)
                cell.setToolTip(f"{item}\n{desc}")
                if c == 2:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.tbl.setItem(r, c, cell)
        self._refresh_lines()
        self._refresh_features()
        self._refresh_zones()
        self._refresh_junctions()
        faces = sorted(self.store.signs.getFeatures(), key=lambda f: (f["station_int"] or 0, f["side"] or "", f.id()))
        self.tbl_signs.setRowCount(len(faces))
        for r, f in enumerate(faces):
            leg = legend_summary(f["legend"]) if f["legend"] else ""
            ec = f["edge_clear"]
            clr = f"{ec:+.2f} {f['edge_ref'] or ''}".strip() if isinstance(ec, (int, float)) else ""
            for c, v in enumerate([f["post_ref"], f["chainage"], f["side"], clr,
                                   f"{f['sign_code']} {f['description']}", f["size"], leg]):
                cell = QTableWidgetItem("" if v is None else str(v))
                cell.setData(Qt.ItemDataRole.UserRole, f.id())
                self.tbl_signs.setItem(r, c, cell)
        nprop = len(self.store.proposals())
        self.lbl_totals.setText(f"<b>{len(sl.faces)}</b> sign faces on <b>{len(sl.installations)}</b> posts"
                                + (f" (<b>{nprop}</b> proposed, not yet accepted; exports include accepted "
                                   f"and manual signs only)" if nprop else ""))
        self.lst_issues.clear()
        for i in sorted(sl.issues, key=lambda i: (i.level != "error", i.row)):
            f = self.store.signs.getFeature(i.row)
            tag = f"{f['post_ref']} {f['sign_code']}" if f.isValid() else f"#{i.row}"
            self.lst_issues.addItem(f"{i.level.upper()}  {tag}: {i.message}")
        if not sl.issues:
            self.lst_issues.addItem("No issues.")

    # ------------------------------------------------------------------ linear furniture
    def _fill_linear_controls(self):
        lc = self.store.lines.cat
        self.cmb_litem.clear()
        for c in lc.categories():
            for it in lc.by_category(c):
                self.cmb_litem.addItem(f"{it.code}  {it.name}", it.code)
        self.cmb_lref.clear()
        self.cmb_lref.addItem("Centreline", None)
        for code in (self.store.al.edges.codes() if self.store.al.edges else []):
            self.cmb_lref.addItem(code, code)
        al = self.store.al
        for sp in (self.spn_lfrom, self.spn_lto, self.spn_fsta, self.spn_zfrom, self.spn_zto):
            sp.setRange(al.sta_start, al.sta_end)
        self.spn_zfrom.setValue(al.sta_start); self.spn_zto.setValue(al.sta_end)
        self.spn_lfrom.setValue(al.sta_start); self.spn_lto.setValue(al.sta_end)
        self._line_side_changed()

    def _line_side_changed(self, *_):
        centre = self.cmb_lside.currentData() == "C"
        self.cmb_lref.setEnabled(not centre)
        if centre:
            self.cmb_lref.setCurrentIndex(0)

    def add_line_run(self):
        from .rfd.linear import Run
        if self.store is None:
            return
        side = self.cmb_lside.currentData()
        if side == "click":
            self.iface.messageBar().pushMessage("Road Furniture Designer",
                                                "Choose Centre, Left or Right to add a run by chainage", MSG_WARNING, 5)
            return
        try:
            self.store.lines.add_run(Run(self.cmb_litem.currentData(), self.spn_lfrom.value(), self.spn_lto.value(),
                                         side=side, offset=self.spn_loff.value(),
                                         edge_ref=self.cmb_lref.currentData() if side != "C" else None,
                                         no_overtaking=self.chk_lnoot.isChecked(), flip=self.chk_lflip.isChecked()))
        except ValueError as e:
            self.iface.messageBar().pushMessage("Road Furniture Designer", str(e), MSG_WARNING, 6)
        self.store.lines.layer.triggerRepaint()

    def marking_config(self):
        """Markings take their no-overtaking zones from the Auto tab settings, so they match the signs."""
        from .rfd.markings import MarkingConfig
        return MarkingConfig.from_auto(self.auto_config(), road_class=self.cmb_mclass.currentData(),
                                       studs=self.cmb_mstuds.currentData(),
                                       carriageway=self.spn_mwidth.value() or None)

    def _fill_ground_choices(self):
        from .rfd import terrain as T
        self.cmb_bground.clear()
        self.cmb_bground.addItem("Automatic (by name: OGL, EG, existing...)", None)
        names = list(self.store.al.sections.surface_names()) if getattr(self.store.al, "sections", None) else []
        try:
            names += [n for n in T.surface_names(self.store.landxml_path) if n not in names]
        except OSError:
            pass
        for n in names:
            self.cmb_bground.addItem(n, n)

    def barrier_config(self):
        from .rfd.barriers import BarrierConfig
        a = self.auto_config()
        return BarrierConfig(criteria=a.criteria, include_judgement=self.chk_bjudge.isChecked(),
                             aadt=self.spn_baadt.value() or None, ground_surface=self.cmb_bground.currentData(),
                             landxml=self.store.landxml_path, start=a.start, end=a.end)

    def propose_barriers(self):
        if self.store is None:
            return
        with _busy():
            n, findings, skipped = self.store.lines.auto_propose_barriers(self.barrier_config())
        bars = [f for f in findings if f.kind == "barrier"]
        jud = [f for f in findings if f.kind == "barrier_judgement"]
        notes = [f.text for f in findings if f.kind == "barrier_note"] + skipped
        msg = (f"{len(bars)} barrier runs proposed, {sum(f.end - f.start for f in bars):.0f} m"
               + (f"; {len(jud)} fill sections left to judgement" if jud else "") + ".")
        if notes:
            msg += " " + "; ".join(notes)
        self.iface.messageBar().pushMessage("Road Furniture Designer", msg, MSG_INFO, 12)

    def propose_markings(self):
        if self.store is None:
            return
        with _busy():
            n, findings, skipped = self.store.lines.auto_propose_markings(self.marking_config())
            self.store.trim_for_overlays()
        cls = [f for f in findings if f.kind == "marking_cls"]
        notes = [f.text for f in findings if f.kind == "marking_note"] + skipped
        msg = (f"{n} marking and stud runs proposed; continuous centre line over "
               f"{sum(f.end - f.start for f in cls):.0f} m in {len(cls)} sections.")
        if notes:
            msg += " Note: " + "; ".join(notes)
        self.iface.messageBar().pushMessage("Road Furniture Designer", msg, MSG_WARNING if notes else MSG_INFO, 10)

    # ------------------------------------------------------------------ map tool for runs and features
    def run_settings(self):
        mode = getattr(self, "_run_mode", "run")
        return {"mode": mode, "code": self.cmb_litem.currentData(), "side": self.cmb_lside.currentData(),
                "edge_ref": self.cmb_lref.currentData(),
                "lock_offset": self.spn_loff.value() if self.chk_lfix.isChecked() else None,
                "no_overtaking": self.chk_lnoot.isChecked(), "flip": self.chk_lflip.isChecked(),
                "kind": self.cmb_fkind.currentData(), "feature_cfg": self.feature_config(),
                "span": self.chk_fspan.isChecked() and self.cmb_fkind.currentData() == "crossing",
                "auto_cfg": self.auto_config()}

    def feature_config(self):
        from .rfd.features import FeatureConfig
        return FeatureConfig(criteria=self.cmb_crit.currentData(), desired_speed=self.spn_fspeed.value(),
                             crossing_width=self.spn_fwidth.value(), bar_markings=self.cmb_fdir.currentData() != "none",
                             signs=self.chk_fsigns.isChecked(), road_class=self.cmb_mclass.currentData(),
                             carriageway=self.spn_mwidth.value() or None, directions=self.cmb_fdir.currentData() if self.cmb_fdir.currentData() != "none" else "both",
                             refuge=self.spn_frefuge.value())

    def _toggle_run_tool(self, on, mode):
        canvas = self.iface.mapCanvas()
        if on:
            if self.store is None:
                (self.btn_ldraw if mode == "run" else self.btn_fplace).setChecked(False)
                return
            other = self.btn_fplace if mode == "run" else self.btn_ldraw
            other.blockSignals(True); other.setChecked(False); other.blockSignals(False)
            self.btn_place.setChecked(False)
            self._run_mode = mode
            self.run_tool.cancel()
            self.run_tool.setCursor(Qt.CursorShape.CrossCursor if mode == "run" else Qt.CursorShape.PointingHandCursor)
            canvas.setMapTool(self.run_tool)
        elif canvas.mapTool() is self.run_tool and getattr(self, "_run_mode", None) == mode:
            canvas.unsetMapTool(self.run_tool)

    # map tools that belong to one tab: leaving the tab switches them off, so a click on the map never
    # places what another tab was set to (a hump from the Calming tab while the Linear tab shows a zebra)
    TOOL_TABS = (("btn_ldraw", "Linear"), ("btn_fplace", "Calming"), ("btn_jplace", "Junctions + bays"),
                 ("btn_jmove", "Junctions + bays"), ("btn_jshape", "Junctions + bays"))

    def _leave_tab(self, i):
        here = self.tabs.tabText(i)
        for name, tab in self.TOOL_TABS:
            b = getattr(self, name, None)
            if b is not None and b.isChecked() and here != tab:
                b.setChecked(False)

    def _run_prefix(self):
        """Hover and message prefix naming what a click places, so the active mode is always visible."""
        if getattr(self, "_run_mode", "run") == "feature":
            return f"Calming - {self.cmb_fkind.currentText()}: "
        return f"Linear - {self.cmb_litem.currentData() or ''}: "

    def _run_hover(self, text):
        (self.lbl_lhover if getattr(self, "_run_mode", "run") == "run" else self.lbl_fhover).setText(
            self._run_prefix() + text)

    def _run_placed(self, text):
        self._run_hover(text)
        self.refresh()

    def add_feature_at(self):
        if self.store is None:
            return
        try:
            d = self.store.add_feature(self.cmb_fkind.currentData(), self.spn_fsta.value(), self.feature_config(),
                                       self.auto_config())
        except ValueError as e:
            self.iface.messageBar().pushMessage("Road Furniture Designer", str(e), MSG_WARNING, 6)
            return
        from .maptool import bars_text
        notes = [f.text for f in d.findings]
        self.lbl_fhover.setText((d.summary or "") + f", {bars_text(d, self.feature_config())}"
                                + (" - " + "; ".join(notes) if notes else ""))
        self.refresh()

    def _refresh_features(self):
        from .rfd.alignment import format_station
        self.lst_features.clear()
        feats = sorted(self.store.features().items(), key=lambda kv: kv[1]["station"] or 0)
        for gid, g in feats:
            main = next((c for c in g["codes"] if c not in ("BAR-SET", "BM04")), (g["codes"] or ["signs"])[0])
            it = QListWidgetItem(f"{format_station(self.store.al.display_station(g['station'] or 0), 0)}  {main}  "
                                 f"({g['runs']} items, {g['signs']} signs)")
            it.setData(Qt.ItemDataRole.UserRole, gid)
            self.lst_features.addItem(it)

    # ------------------------------------------------------------------ junction templates
    def _fill_junction_types(self):
        from .rfd.junctions import load_templates
        self._jt = load_templates()
        self.cmb_jtype.clear()
        for k, t in self._jt["types"].items():
            self.cmb_jtype.addItem(f"{k}  {t['name']}", k)
        self._fill_junction_pieces()

    def _fill_junction_pieces(self, *_):
        k = self.cmb_jtype.currentData()
        self.cmb_jpiece.clear()
        if not k:
            return
        bus = k in J_BAY_KITS
        acc = k == "ACCESS"
        rbt = k == "RBT"
        self._show_free()
        if k == "FREE":
            for lab, w in self._rbt_rows + self._access_rows:
                lab.setVisible(False); w.setVisible(False)
            for w in (self.cmb_jrole, self.cmb_jmajor, self.chk_jboth, self.chk_jguides, self.spn_jscale):
                w.setEnabled(False)
            for w in (self.chk_jsplays, self.spn_jspeed):
                w.setEnabled(True)
            for w in (self.btn_jclimb, self.spn_jaadt, self.spn_jtrucks):
                w.setVisible(False)
            self.cmb_jpiece.addItem("Arms you click, then the elements you add", "")
            self.lbl_jhover.setText("Click the centre on our road, then the direction of each other arm; right-click or "
                                    "Enter to place. Its handles then set the widths, lengths and corners.")
            return
        for lab, w in self._rbt_rows:
            lab.setVisible(rbt); w.setVisible(rbt)
        for w in (self.cmb_jrole, self.chk_jguides, self.spn_jscale, self.chk_jsplays, self.spn_jspeed):
            w.setEnabled(not bus)
        for w in (self.cmb_jrole, self.cmb_jmajor, self.chk_jguides, self.spn_jscale):
            w.setEnabled(w.isEnabled() and not acc and not rbt)
        self.chk_jboth.setEnabled(False)
        for w in (self.chk_jsplays, self.spn_jspeed):
            w.setEnabled(w.isEnabled() and not rbt)
        if rbt:
            self.cmb_jpiece.addItem("Roundabout with its islands, markings and signs", "")
            self.lbl_jhover.setText("Click the centre on our road: its arms and those of other alignments crossing the "
                                    "circle are found. Click any other arm's direction, then right-click or press "
                                    "Enter to place (RDM 1.3 Chapter 10).")
            return
        for lab, w in self._access_rows:
            lab.setVisible(acc); w.setVisible(acc)
        if acc:
            self.cmb_jpiece.addItem("Private access with its stop splays", "")
            self.lbl_jhover.setText("Click the access point on our road, then a point up the access. Figure 9.33: "
                                    "returns from the shoulder edge, paved to the boundary with a 3 m taper, a pipe "
                                    "across the mouth; stop splays (RDM 1.3 9.11.16).")
            return
        self.cmb_jmajor.setEnabled(not bus and self.cmb_jrole.currentData() == "minor")
        self.chk_jboth.setEnabled(self.cmb_jmajor.isEnabled())
        prof = k in ("CLIMB", "DESC", "BCA", "RAMP")
        self.btn_jclimb.setVisible(prof); self.spn_jaadt.setVisible(k in ("CLIMB", "DESC"))
        self.spn_jtrucks.setVisible(k == "BCA")
        self.btn_jclimb.setText({"CLIMB": "Propose climbing lanes from the profile",
                                 "DESC": "Propose descending lanes from the profile",
                                 "BCA": "Propose brake check areas from the profile",
                                 "RAMP": "Propose escape ramps from the profile"}.get(k, "Propose from the profile"))
        if k == "DESC":
            self.cmb_jpiece.addItem("Descending lane with its tapers, lines and sign", "")
            self.lbl_jhover.setText("Propose from the profile (RDM 1.3 6.6.4: where the opposite upgrade warrants a "
                                    "climbing lane and is over 1000 m), or click where the full-width lane starts on "
                                    "the downhill traffic's side, then where it ends. 100 m tapers; I12 is proposed.")
            return
        if k == "BCA":
            self.cmb_jpiece.addItem("Brake check area with its tapers, line and signs", "")
            self.lbl_jhover.setText("Propose from the profile (top of long, steep descents; RDM 1.3 12.5), or click "
                                    "where the bay starts on the downhill traffic's side, then where it ends. 60 m "
                                    "tapers (indicative); I14, I15 and W30 are proposed.")
            return
        if k == "RAMP":
            self.cmb_jpiece.addItem("Truck escape ramp (horizontal layout) with its signs", "")
            self.lbl_jhover.setText("Propose from the profile (RDM 1.3 12.7: on a tangent, after a 130 m drop, before "
                                    "a curve a runaway truck cannot take, a town or the road's end; bed length from "
                                    "Equation 12.1), or click the departure point on the downhill traffic's side, "
                                    "then a point as far along as the ramp runs. E1, I33, I32 and P14 are proposed.")
            return
        if k == "CLIMB":
            self.cmb_jpiece.addItem("Climbing lane with its tapers, lines and signs", "")
            self.lbl_jhover.setText("Propose from the profile (RDM 1.3 Table 6.6), or click where the full-width "
                                    "lane starts on the uphill traffic's side, then where it ends. 100 m tapers are "
                                    "added; WSCM-I1 / I2 signs are proposed.")
            return
        if k == "TRUCK":
            self.cmb_jpiece.addItem("Truck parking bay with its tapers, line and signs", "")
            self.lbl_jhover.setText("Click where the bay (full width) starts on the side of the road it serves, then "
                                    "where it ends (70 m takes four to five trucks). The 15 m and 10 m tapers "
                                    "(RDM/1/3/3/03) are added in the direction of travel; I15 and I14 are proposed.")
            return
        if bus:
            self.cmb_jpiece.addItem("Bus bay with its tapers, platform and sign", "")
            self.lbl_jhover.setText("Click where the bay starts on the side of the road it serves, then where it "
                                    "ends. Tapers (RDM/1/3/3/01) are added before and after it in the direction "
                                    "of travel; the Bus Stop sign is proposed.")
            return
        self._junction_role_changed()
        if k == "SIG":
            self.chk_jboth.setEnabled(False)            # the kit has all four arms already
            self.lbl_jhover.setText("Click the junction centre on our road, then a point up the crossing road: four "
                                    "arms with kerb returns, crossings, stop lines and arrows (RDM 6.1 Figure 7.12); "
                                    "W46 Traffic Signals Ahead is proposed on our approaches.")
        self.cmb_jpiece.addItem(f"Whole type {k} kit", "")
        for pid in [it["piece"] for it in self._jt["kits"][k]]:
            if self.cmb_jpiece.findData(pid) < 0:
                self.cmb_jpiece.addItem(self._jt["pieces"][pid]["name"], pid)
        rem = self._jt["types"][k].get("remark")
        self.cmb_jtype.setToolTip(rem or self._jt["types"][k]["drawing"])

    def junction_settings(self):
        return {"drive": self.cmb_fdrive.currentData(), "shape": self._saved_shape,
                "kit": self.cmb_jtype.currentData(), "piece": self.cmb_jpiece.currentData() or "",
                "scale": self.spn_jscale.value(), "guides": self.chk_jguides.isChecked(),
                "role": self.cmb_jrole.currentData() or "main",
                "major": "" if str(self.cmb_jmajor.currentData() or "").startswith("layer:")
                else self.cmb_jmajor.currentData() or "",
                "lines_layer": str(self.cmb_jmajor.currentData() or "")[6:]
                if str(self.cmb_jmajor.currentData() or "").startswith("layer:") else "",
                "both": self.chk_jboth.isEnabled() and self.chk_jboth.isChecked(),
                "splays": self.chk_jsplays.isChecked(),
                "rbt": {"island": self.spn_rbisland.value(), "icd": self.spn_rbicd.value() or None,
                        "entry_r": self.spn_rbentry.value(), "exit_r": self.spn_rbexit.value(),
                        "criteria": self.cmb_crit.currentData()},
                "access": {"width": self.spn_awidth.value(), "radius": self.spn_aradius.value(),
                           "length": self.spn_alength.value(), "road_class": self.cmb_mclass.currentData() or None},
                "splay": {"speed": self.spn_jspeed.value() or None, "criteria": self.cmb_crit.currentData()}}

    def _fill_junction_majors(self):
        self.cmb_jmajor.clear()
        self.cmb_jmajor.addItem("Click its direction", "")
        for a in (self.store.junctions.others() if self.store else []):
            self.cmb_jmajor.addItem(f"Alignment {a.name}", a.name)
        for lyr in self._road_line_layers():
            self.cmb_jmajor.addItem(f"Road layer {lyr.name()} (click its direction)", f"layer:{lyr.id()}")
        self._junction_role_changed()

    def _road_line_layers(self):
        """Line layers of the project other than the plugin's own, to snap the clicked main road to."""
        from qgis.core import Qgis, QgsProject, QgsVectorLayer
        import os
        gpkg = os.path.normcase(os.path.abspath(self.store.gpkg)) if self.store else None

        def own(lyr):
            src = lyr.source().split("|")[0]
            return bool(gpkg) and os.path.normcase(os.path.abspath(src)) == gpkg if src else False
        out = []
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsVectorLayer) and lyr.geometryType() == Qgis.GeometryType.Line \
                    and not own(lyr):
                out.append(lyr)
        return sorted(out, key=lambda lin: lin.name().lower())

    def _junction_role_changed(self, *_):
        minor = self.cmb_jrole.currentData() == "minor"
        self.cmb_jmajor.setEnabled(minor)
        self.chk_jboth.setEnabled(minor and self.cmb_jtype.currentData() not in J_BAY_KITS + ("ACCESS", "RBT", "FREE"))
        self.lbl_jhover.setText(
            "Click our road where it meets the main road, then a point along the main road. When the main road "
            "is an alignment, move the mouse to the side of the leg you want (the preview follows) and click; "
            "tick 'Both legs' where our road crosses it. Give Way markings and an R2 sign go on our approach."
            if minor else "Click the junction point on the main road, then a point up the minor road (it follows "
                          "another alignment of the LandXML when the mouse is near one).")

    def _toggle_junction_tool(self, on):
        canvas = self.iface.mapCanvas()
        if on:
            if self.store is None:
                self.btn_jplace.setChecked(False)
                return
            self.btn_place.setChecked(False)
            self.btn_ldraw.setChecked(False); self.btn_fplace.setChecked(False)
            self.jn_tool.cancel()
            canvas.setMapTool(self.jn_tool)
        elif canvas.mapTool() is self.jn_tool:
            canvas.unsetMapTool(self.jn_tool)

    def _toggle_move_tool(self, on):
        canvas = self.iface.mapCanvas()
        if on:
            if self.store is None:
                self.btn_jmove.setChecked(False)
                return
            self.btn_jplace.setChecked(False)
            self.mv_tool.cancel()
            canvas.setMapTool(self.mv_tool)
        elif canvas.mapTool() is self.mv_tool:
            canvas.unsetMapTool(self.mv_tool)

    def _refresh_junctions(self):
        t = getattr(self, "sh_tool", None)
        if t is not None and t.edit is not None and t.key is None:      # undone, removed or changed elsewhere
            t.select(t.edit.pl.junction_id)
        cur = self.lst_junctions.currentItem()
        keep = cur.data(Qt.ItemDataRole.UserRole) if cur else None
        self.lst_junctions.clear()
        for j in self.store.junctions.junctions():
            paint = sum(v[1] for v in j["paint"].values())
            where = ("joins " + (j["main_ref"][4:] if j["main_ref"].startswith("alg:") else "main road")
                     if j.get("role") == "minor" else ("left" if j["side"] == "L" else "right"))
            if j.get("rbt"):
                r = j["rbt"]
                it = QListWidgetItem(f"{j['ch']}  roundabout ICD {r['quantities']['icd']:g} m, island {r['island']:g} m, "
                                     f"{r['n_arms']} arms  (kerb {j['kerb_m']:.0f} m)")
                it.setData(Qt.ItemDataRole.UserRole, j["id"]); it.setData(Qt.ItemDataRole.UserRole + 1, j["sta"])
                self.lst_junctions.addItem(it)
                if j["id"] == keep:
                    self.lst_junctions.setCurrentItem(it)
                continue
            if j.get("access"):
                a = j["access"]
                it = QListWidgetItem(f"{j['ch']}  access {a['width']:g} m  {'left' if j['side'] == 'L' else 'right'}  "
                                     f"{j['crossing_deg']:.0f} deg  (area {a['quantities'].get('area_m2', 0):.0f} m2)"
                                     + (f"  - {len(j['sight']['obstructions'])} obstruction(s) in the splays"
                                        if j.get("sight") and j["sight"].get("obstructions") else ""))
                it.setData(Qt.ItemDataRole.UserRole, j["id"]); it.setData(Qt.ItemDataRole.UserRole + 1, j["sta"])
                self.lst_junctions.addItem(it)
                if j["id"] == keep:
                    self.lst_junctions.setCurrentItem(it)
                continue
            if j.get("bay"):
                b = j["bay"]
                kerb = f", kerb {j['kerb_m']:.0f} m" if j["kerb_m"] else ""
                it = QListWidgetItem(f"{j['ch']}  {b.get('kind', 'bus bay')} {abs(b['stations'][2] - b['stations'][1]):.0f} m  {where}  "
                                     f"(widening {j['widen_m2']:.0f} m2{kerb})")
                it.setData(Qt.ItemDataRole.UserRole, j["id"]); it.setData(Qt.ItemDataRole.UserRole + 1, j["sta"])
                self.lst_junctions.addItem(it)
                if j["id"] == keep:
                    self.lst_junctions.setCurrentItem(it)
                continue
            obst = len((j.get("sight") or {}).get("obstructions") or [])
            it = QListWidgetItem(f"{j['ch']}  {'own shape' if j['kit'] == 'FREE' else 'type ' + j['kit']}  {where}  "
                                 f"{j['crossing_deg']:.0f} deg  x{j['scale']:g}  "
                                 f"(kerb {j['kerb_m']:.0f} m, islands {j['island_m2']:.0f} m2, paint {paint:.1f} m2)"
                                 + (f"  - {obst} obstruction(s) in the splays" if obst else ""))
            it.setData(Qt.ItemDataRole.UserRole, j["id"])
            it.setData(Qt.ItemDataRole.UserRole + 1, j["sta"])
            self.lst_junctions.addItem(it)
            if j["id"] == keep:
                self.lst_junctions.setCurrentItem(it)

    def _fill_obstruction_layers(self):
        """Vector layers of the project, other than RFD's own, as obstruction candidates; ticks are kept."""
        from qgis.core import QgsVectorLayer
        keep = set(self.cmb_jobst.checkedItemsData())
        saved = set(((self.store.meta.get("sight_layers") if self.store else "") or "").split(","))
        self.cmb_jobst.clear()
        gpkg = os.path.normcase(os.path.abspath(self.store.gpkg)) if self.store else None
        for lyr in QgsProject.instance().mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer):
                continue
            src = os.path.normcase(os.path.abspath(lyr.source().split("|")[0])) if lyr.source() else ""
            if gpkg and src == gpkg:
                continue                                   # RFD's own layers
            self.cmb_jobst.addItemWithCheckState(lyr.name(), Qt.CheckState.Checked if lyr.id() in (keep | saved) else Qt.CheckState.Unchecked,
                                                 lyr.id())

    def check_splays(self):
        if self.store is None:
            return
        ids = [i for i in self.cmb_jobst.checkedItemsData() if i]
        n, total = self.store.check_sight(ids)
        if not ids:
            self.lbl_jhover.setText("Tick one or more obstruction layers (buildings, trees, fences ...) first.")
        else:
            self.lbl_jhover.setText(f"{total} obstruction(s) inside the visibility splays of {n} junction(s)"
                                    if total else "No obstructions inside the visibility splays.")
        self.refresh()

    def propose_climbing_lanes(self):
        if self.store is None:
            return
        k = self.cmb_jtype.currentData()
        if k in ("DESC", "BCA", "RAMP"):
            with _busy():
                n, notes = self.store.propose_descents(aadt=self.spn_jaadt.value() or None,
                                                       trucks=self.spn_jtrucks.value() or None,
                                                       lanes=k == "DESC", checks=k == "BCA", ramps=k == "RAMP")
            what = {"DESC": "descending lane(s)", "BCA": "brake check area(s)", "RAMP": "escape ramp(s)"}[k]
            self.lbl_jhover.setText(f"{n} {what} proposed" + (": " + "; ".join(notes) if notes else
                                    " - no descent on the profile calls for one"))
            self.refresh()
            return
        n, notes = self.store.propose_climbing_lanes(self.spn_jaadt.value() or None)
        self.lbl_jhover.setText(f"{n} climbing lane(s) proposed" + (": " + "; ".join(notes) if notes else
                                " - no up-grade is longer than its RDM 1.3 Table 6.6 limit (or no profile)"))
        self.refresh()

    def remove_junction(self):
        it = self.lst_junctions.currentItem()
        if self.store and it:
            self.store.remove_junction(it.data(Qt.ItemDataRole.UserRole))
            self.refresh()

    def rescale_junction(self):
        it = self.lst_junctions.currentItem()
        if self.store and it:
            self.store.set_junction_scale(it.data(Qt.ItemDataRole.UserRole), self.spn_jscale.value())
            self.refresh()

    # ------------------------------------------------------------------ properties panel, undo / redo
    def _selected_junction(self):
        it = self.lst_junctions.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if self.store and it else None

    def _select_junction(self, junction_id):
        for i in range(self.lst_junctions.count()):
            if self.lst_junctions.item(i).data(Qt.ItemDataRole.UserRole) == junction_id:
                self.lst_junctions.setCurrentRow(i)

    def _toggle_shape_tool(self, on):
        canvas = self.iface.mapCanvas()
        if on:
            if self.store is None:
                self.btn_jshape.setChecked(False)
                return
            self.btn_jplace.setChecked(False); self.btn_jmove.setChecked(False)
            canvas.setMapTool(self.sh_tool)
            jid = self._selected_junction()
            shown = bool(jid) and self.sh_tool.select(jid)
            self.lbl_jhover.setText("Drag a handle" if shown else "Click a junction to show its handles")
        elif canvas.mapTool() is self.sh_tool:
            canvas.unsetMapTool(self.sh_tool)

    def _reshaped(self, text):
        self.refresh()
        self.lbl_jhover.setText(text)

    def _after_junction_change(self, junction_id, text, level=MSG_INFO):
        self.refresh()
        self._select_junction(junction_id)
        if self.btn_jshape.isChecked():
            self.sh_tool.select(junction_id)
        self.iface.messageBar().pushMessage("Road Furniture Designer", text, level, 8)

    # ---- junctions of the user's own shape
    def _show_free(self):
        """The panel is there for a junction of the user's own shape, selected or about to be placed."""
        jid = self._selected_junction()
        mine = bool(jid) and any(f["junction_id"] == jid and f["kit"] == "FREE"
                                 for f in self.store.junctions.layer.getFeatures())
        self.grp_free.setVisible(mine or self.cmb_jtype.currentData() == "FREE")
        for b in (self.btn_fadd, self.btn_fsave):
            b.setEnabled(mine)
        side = (self.store.junctions.edit_of(jid).shape.P.get("drive") if mine else
                self.store.meta.get("drive") if self.store else "L")
        self.cmb_fdrive.blockSignals(True)
        self.cmb_fdrive.setCurrentIndex(1 if side == "R" else 0)
        self.cmb_fdrive.blockSignals(False)

    def _shape_placed(self, junction_id):
        self.btn_fload.setChecked(False)
        self.refresh()
        self._select_junction(junction_id)
        self.btn_jplace.setChecked(False)
        self.btn_jshape.setChecked(True)
        self.sh_tool.select(junction_id)

    def _element_changed(self, *_):
        self.cmb_farrow.setVisible(self.cmb_felem.currentData() == "arrow")
        if self.btn_fadd.isChecked():
            self._toggle_adding(True)

    def _toggle_adding(self, on):
        if not on:
            if self.sh_tool.adding:
                self.sh_tool.stop_adding()
            return
        jid = self._selected_junction()
        self.btn_jshape.setChecked(True)
        if self.sh_tool.edit is None or self.sh_tool.edit.pl.junction_id != jid:
            self.sh_tool.select(jid)
        if self.sh_tool.edit is None or self.sh_tool.edit.kit != "FREE":
            self.btn_fadd.setChecked(False)
            return
        kind = self.cmb_felem.currentData()
        self.sh_tool.start_adding(kind, {"kind": self.cmb_farrow.currentData()} if kind == "arrow" else None)
        self.iface.mapCanvas().setFocus()

    def _drive_changed(self, *_):
        if self.store is None:
            return
        side = self.cmb_fdrive.currentData()
        self.store.set_meta(drive=side)                 # kept with the project, never carried to another one
        if side == "R":
            self.iface.messageBar().pushMessage(
                "Road Furniture Designer", "Only junctions of your own shape change to traffic on the right. Signs, "
                "standard junctions and roundabouts still follow the RDM, for traffic on the left.", MSG_WARNING, 12)
        jid = self._selected_junction()
        e = self.store.junctions.edit_of(jid) if jid else None
        if e is not None and e.kit == "FREE":
            self.store.edit_junction(e.with_shape(dict(e.shape.P, drive=self.cmb_fdrive.currentData())), e)
            self.refresh()
            if self.btn_jshape.isChecked():
                self.sh_tool.select(jid)

    def _ask_value(self, key, label, value):
        v, ok = QInputDialog.getDouble(self, "Own shape", label + "\nValue (m):", value, 0.0, 1000.0, 2)
        if ok:
            self.sh_tool.type_value(key, v)

    SHAPE_FILTER = "Junction shape (*.junction.json)"

    def save_shape(self):
        import json
        from .rfd.free_junction import to_file
        e = self.store.junctions.edit_of(self._selected_junction()) if self._selected_junction() else None
        if e is None or e.kit != "FREE":
            return
        p, _ = QFileDialog.getSaveFileName(self, "Save the junction's shape", "my_junction.junction.json",
                                           self.SHAPE_FILTER)
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(to_file(e.shape, os.path.basename(p).split(".")[0]), fh, indent=1)
        except OSError as ex:
            self._write_failed(ex)

    def _toggle_saved_shape(self, on):
        if not on:
            self._saved_shape = None
            return
        import json
        from .rfd.free_junction import from_file
        p, _ = QFileDialog.getOpenFileName(self, "Use a saved shape", "", self.SHAPE_FILTER)
        try:
            if p:
                with open(p, encoding="utf-8") as fh:
                    d = json.load(fh)
                from_file(d, 0.0)
                self._saved_shape = d
        except (OSError, ValueError) as ex:
            self.iface.messageBar().pushMessage("Road Furniture Designer", str(ex), MSG_WARNING, 8)
        if self._saved_shape is None:
            self.btn_fload.setChecked(False)
            return
        self.cmb_jtype.setCurrentIndex(self.cmb_jtype.findData("FREE"))
        self.btn_jplace.setChecked(True)

    def swap_junction(self):
        jid, kit = self._selected_junction(), self.cmb_jtype.currentData()
        if not jid:
            self.iface.messageBar().pushMessage("Road Furniture Designer", "Select a junction in the list",
                                                MSG_WARNING, 6)
            return
        was = self.store.junctions.edit_of(jid)
        right = was is not None and was.kit == "FREE" and was.shape.P.get("drive") == "R" and kit != "FREE"
        try:
            with _busy():
                _n, finds, _s = self.store.swap_junction(jid, kit, self.junction_settings()["splay"])
        except ValueError as ex:
            self.iface.messageBar().pushMessage("Road Furniture Designer", str(ex), MSG_WARNING, 8)
            return
        self._after_junction_change(jid, f"Changed to type {kit}"
                                    + ("; it is drawn and signed for traffic on the left, as the RDM" if right else "")
                                    + "".join(f"; {t}" for lvl, t in finds if lvl != "info"),
                                    MSG_WARNING if right else MSG_INFO)

    def fit_junction(self):
        jid = self._selected_junction()
        layers = self._road_line_layers()
        if not jid or not layers:
            self.iface.messageBar().pushMessage(
                "Road Furniture Designer", "Select a junction in the list" if layers else
                "Add the existing kerbs as a line layer first", MSG_WARNING, 6)
            return
        names = [lyr.name() for lyr in layers]
        name, ok = QInputDialog.getItem(self, "Fit to a plan", "Line layer with the kerbs:", names, 0, False)
        if ok:
            self.fit_junction_to(jid, layers[names.index(name)])

    def fit_junction_to(self, jid, layer):
        """Fit the junction's kerb returns to a line layer."""
        from .roadline import layer_lines
        e = self.store.junctions.edit_of(jid)
        if e is None:
            self.iface.messageBar().pushMessage("Road Furniture Designer", "Bays and lanes cannot be fitted",
                                                MSG_WARNING, 6)
            return
        lines = [p for _n, p in layer_lines(layer, self.store.junctions.layer.crs(), around=(*e.F.p0, 80.0))]
        with _busy():
            found = self.store.fit_junction(jid, lines)
        if not found:
            self._after_junction_change(jid, "No kerb line close enough to fit; a corner with an island keeps its "
                                             "turning roadway", MSG_WARNING)
            return
        side = {"left_turn": "left-turn corner", "other": "other corner"}
        side.update((c, f"corner {i}") for i, c in enumerate([k for k in found if k not in side], 1))
        self._after_junction_change(jid, "Kerb returns fitted: " + "; ".join(
            f"{side[c]} {'R' if e.kit == 'FREE' else 'R2'} {r:.1f} m, {miss:.2f} m from the line on average" for c, (r, miss) in found.items()))

    def _fill_junction_properties(self):
        self.tbl_jprops.setRowCount(0)
        it = self.lst_junctions.currentItem()
        if not (self.store and it and it.data(Qt.ItemDataRole.UserRole)):
            self.grp_jprops.setTitle("Properties of the selected item")
            return
        rows = self.store.junctions.properties(it.data(Qt.ItemDataRole.UserRole))
        self._jprops = rows
        self.grp_jprops.setTitle(f"Properties: {it.text().split('  ')[0]}")
        pieces = {r["puuid"] for r in rows}
        for r in rows:
            i = self.tbl_jprops.rowCount()
            self.tbl_jprops.insertRow(i)
            name = r["key"] if len(pieces) == 1 else f"{r['piece_name'].split(' (')[0]}: {r['key']}"
            cells = [QTableWidgetItem(name), QTableWidgetItem(f"{r['value']:g}" if isinstance(r["value"], (int, float))
                                                              else str(r["value"])),
                     QTableWidgetItem(f"{r['default']:g}" if isinstance(r["default"], (int, float))
                                      else str(r["default"])), QTableWidgetItem(r["reason"] or "")]
            cells[0].setToolTip(r["piece_name"])
            for c in (0, 2):
                cells[c].setFlags(cells[c].flags() & ~Qt.ItemFlag.ItemIsEditable)
            if cells[1].text() != cells[2].text():
                from qgis.PyQt.QtGui import QColor
                cells[1].setForeground(QColor("#b9770e"))
            for c, cell in enumerate(cells):
                self.tbl_jprops.setItem(i, c, cell)

    def apply_junction_properties(self):
        it = self.lst_junctions.currentItem()
        if not (self.store and it and getattr(self, "_jprops", None)):
            return
        changes = {}
        for i, r in enumerate(self._jprops):
            txt = (self.tbl_jprops.item(i, 1).text() if self.tbl_jprops.item(i, 1) else "").strip()
            why = (self.tbl_jprops.item(i, 3).text() if self.tbl_jprops.item(i, 3) else "").strip()
            if isinstance(r["default"], (int, float)):
                try:
                    val = float(txt)
                except ValueError:
                    self.iface.messageBar().pushMessage("Road Furniture Designer", f"{r['key']}: '{txt}' is not a "
                                                        f"number", MSG_WARNING, 6)
                    return
            else:
                val = txt
            if val != r["value"] or why != (r["reason"] or ""):
                changes[(r["puuid"], r["key"])] = (val, why)
        if not changes:
            return
        try:
            with _busy():
                n = self.store.set_junction_properties(it.data(Qt.ItemDataRole.UserRole), changes)
        except ValueError as e:
            self.iface.messageBar().pushMessage("Road Furniture Designer", str(e), MSG_WARNING, 8)
            return
        self.iface.messageBar().pushMessage("Road Furniture Designer", f"{n} piece(s) rebuilt with the new "
                                            f"properties", MSG_INFO, 5)
        self.refresh()

    def _update_undo(self):
        st = self.store
        for b, can, which in ((self.btn_undo, st and st.can_undo(), "_undo"), (self.btn_redo, st and st.can_redo(), "_redo")):
            b.setEnabled(bool(can))
            b.setToolTip((f"{b.text()}: " + getattr(st, which)[-1][0]) if can else b.text())

    def undo(self):
        if self.store:
            with _busy():
                label = self.store.undo()
            if label:
                self.iface.messageBar().pushMessage("Road Furniture Designer", f"Undone: {label}", MSG_INFO, 4)
            self.refresh()

    def redo(self):
        if self.store:
            with _busy():
                label = self.store.redo()
            if label:
                self.iface.messageBar().pushMessage("Road Furniture Designer", f"Redone: {label}", MSG_INFO, 4)
            self.refresh()

    def _zoom_junction(self, item):
        from qgis.core import QgsCoordinateTransform, QgsPointXY, QgsRectangle
        x, y, _ = self.store.al.point_at(item.data(Qt.ItemDataRole.UserRole + 1))
        canvas = self.iface.mapCanvas()
        xf = QgsCoordinateTransform(self.store.signs.crs(), canvas.mapSettings().destinationCrs(), QgsProject.instance())
        p = xf.transform(QgsPointXY(x, y))
        canvas.setExtent(QgsRectangle(p.x() - 60, p.y() - 60, p.x() + 60, p.y() + 60))
        canvas.refresh()

    # ------------------------------------------------------------------ speed limit zones
    def add_speed_zone(self):
        if self.store is None:
            return
        try:
            d = self.store.add_speed_zone(self.cmb_zlimit.currentData(), self.spn_zfrom.value(), self.spn_zto.value(),
                                          self.auto_config(), repeat=self.spn_zrep.value() or None)
        except ValueError as e:
            self.iface.messageBar().pushMessage("Road Furniture Designer", str(e), MSG_WARNING, 6)
            return
        notes = [f.text for f in d.findings]
        self.lbl_zinfo.setText(d.summary + (" - " + "; ".join(notes) if notes else ""))
        self.refresh()

    def suggest_speed_zones(self):
        if self.store is None:
            return
        from .rfd.speedzones import zones_from_design_speed
        zones = zones_from_design_speed(self.store.al)
        if not zones:
            self.lbl_zinfo.setText("No 50 km/h design speed sections in the LandXML.")
            return
        notes = []
        with _busy():
            for z in zones:
                d = self.store.add_speed_zone(z.limit, z.start, z.end, self.auto_config(),
                                              repeat=self.spn_zrep.value() or None)
                notes += [f.text for f in d.findings]
        self.lbl_zinfo.setText(f"{len(zones)} zone(s) proposed from the design speed. The posted limit is the "
                               f"designer's decision: review before accepting." + (" " + "; ".join(notes) if notes else ""))
        self.refresh()

    def _refresh_zones(self):
        from .rfd.alignment import format_station
        self.lst_zones.clear()
        for z in self.store.speed_zones():
            def ch(s):
                return format_station(self.store.al.display_station(s), 0)
            it = QListWidgetItem(f"{ch(z['start'])} – {ch(z['end'])}  {z['limit'] or '?'} km/h  "
                                 f"({len(z['signs'])} signs, {z['status']})")
            it.setData(Qt.ItemDataRole.UserRole, z["id"])
            self.lst_zones.addItem(it)

    def remove_speed_zone(self):
        it = self.lst_zones.currentItem()
        if it is not None and self.store is not None:
            self.store.remove_speed_zone(it.data(Qt.ItemDataRole.UserRole))
            self.refresh()

    def remove_feature(self):
        it = self.lst_features.currentItem()
        if it is not None:
            self.store.remove_feature(it.data(Qt.ItemDataRole.UserRole))
            self.store.lines.layer.triggerRepaint(); self.store.signs.triggerRepaint()

    def _zoom_feature(self, item):
        gid = item.data(Qt.ItemDataRole.UserRole)
        ids = [f.id() for f in self.store.lines.layer.getFeatures() if f["rule"] == f"feature:{gid}"]
        if ids:
            from qgis.core import QgsCoordinateTransform
            lyr = self.store.lines.layer
            bb = None
            for f in lyr.getFeatures(ids):
                b = f.geometry().boundingBox()
                bb = b if bb is None else (bb.combineExtentWith(b) or bb)
            xf = QgsCoordinateTransform(lyr.crs(), self.iface.mapCanvas().mapSettings().destinationCrs(),
                                        QgsProject.instance())
            bb = xf.transformBoundingBox(bb); bb.grow(30)
            self.iface.mapCanvas().setExtent(bb); self.iface.mapCanvas().refresh()

    def delete_line_runs(self):
        rows = sorted({i.row() for i in self.tbl_lines.selectedIndexes()})
        ids = [self.tbl_lines.item(r, 0).data(Qt.ItemDataRole.UserRole) for r in rows]
        if ids:
            self.store.lines._set_status_or_delete(ids)

    def _refresh_lines(self):
        feats = sorted(self.store.lines.layer.getFeatures(), key=lambda f: (f["item_code"] or "", f["sta_from"] or 0))
        self.tbl_lines.setRowCount(len(feats))
        for r, f in enumerate(feats):
            q = f["quantity"]
            for c, v in enumerate([f"{f['item_code']} {f['description'] or ''}", f["ch_from"], f["ch_to"],
                                   (f["side"] or "") + (f" {f['edge_ref']}" if f["edge_ref"] else ""),
                                   f"{q:g} {f['unit'] or ''}" if isinstance(q, (int, float)) else "",
                                   f["status"]]):
                cell = QTableWidgetItem("" if v is None else str(v))
                cell.setData(Qt.ItemDataRole.UserRole, f.id())
                self.tbl_lines.setItem(r, c, cell)

    def _zoom_line(self, row, _col):
        fid = self.tbl_lines.item(row, 0).data(Qt.ItemDataRole.UserRole)
        lyr = self.store.lines.layer
        f = lyr.getFeature(fid)
        if not f.isValid() or f.geometry().isEmpty():
            return
        from qgis.core import QgsCoordinateTransform
        xf = QgsCoordinateTransform(lyr.crs(), self.iface.mapCanvas().mapSettings().destinationCrs(),
                                    QgsProject.instance())
        bb = xf.transformBoundingBox(f.geometry().boundingBox())
        bb.grow(20)
        self.iface.mapCanvas().setExtent(bb)
        lyr.selectByIds([fid])
        self.iface.mapCanvas().refresh()

    def _zoom_to(self, row, _col):
        fid = self.tbl_signs.item(row, 0).data(Qt.ItemDataRole.UserRole)
        f = self.store.signs.getFeature(fid)
        if not f.isValid():
            return
        from qgis.core import QgsCoordinateTransform, QgsRectangle
        xf = QgsCoordinateTransform(self.store.signs.crs(), self.iface.mapCanvas().mapSettings().destinationCrs(),
                                    QgsProject.instance())
        p = xf.transform(f.geometry().asPoint())
        self.iface.mapCanvas().setExtent(QgsRectangle(p.x() - 40, p.y() - 40, p.x() + 40, p.y() + 40))
        self.store.signs.selectByIds([fid])
        self.iface.mapCanvas().refresh()

    def edit_legend(self):
        rows = self.tbl_signs.selectionModel().selectedRows()
        if not rows:
            QMessageBox.information(self, "Road Furniture Designer", "Select a sign in the list first.")
            return
        fid = self.tbl_signs.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole)
        f = self.store.signs.getFeature(fid)
        text, ok = QInputDialog.getMultiLineText(
            self, f"Legend: {f['post_ref']} {f['sign_code']}",
            "One line per destination (< left, ^ ahead, > right; route and km optional):", f["legend"] or "")
        if ok:
            self.store.set_fields(fid, {"legend": text.strip() or None})

    CRIT_DIRS_KEY = "RoadFurnitureDesigner/criteria_dirs"

    def _load_criteria_list(self, select=None):
        from qgis.core import QgsSettings
        from .rfd import criteria as C
        dirs = QgsSettings().value(self.CRIT_DIRS_KEY, []) or []
        if isinstance(dirs, str):
            dirs = [dirs]
        for d in dirs:
            C.add_search_dir(d)
        cur = select or self.cmb_crit.currentData()
        self.cmb_crit.clear()
        for cid, cname in C.list_criteria():
            self.cmb_crit.addItem(cname, cid)
        i = self.cmb_crit.findData(cur) if cur else -1
        if i >= 0:
            self.cmb_crit.setCurrentIndex(i)

    def add_criteria_file(self):
        import json
        from qgis.core import QgsSettings
        from .rfd import criteria as C
        p, _ = QFileDialog.getOpenFileName(self, "Add design criteria file", "", "Criteria (*.json)")
        if not p:
            return
        try:
            c = C.Criteria.load(p)
        except (ValueError, OSError, json.JSONDecodeError) as e:
            self.iface.messageBar().pushMessage("Road Furniture Designer", f"Not a valid criteria file: {e}",
                                                MSG_WARNING, 8)
            return
        d = os.path.dirname(os.path.abspath(p))
        s = QgsSettings()
        dirs = s.value(self.CRIT_DIRS_KEY, []) or []
        if isinstance(dirs, str):
            dirs = [dirs]
        if d not in dirs:
            s.setValue(self.CRIT_DIRS_KEY, dirs + [d])
        self._load_criteria_list(select=c.id)
        self.iface.messageBar().pushMessage("Road Furniture Designer",
                                            f"Criteria '{c.name}' added (folder {d} is now searched).", MSG_INFO, 5)

    def auto_config(self):
        from .rfd.autoplace import AutoConfig
        return AutoConfig(curves=self.chk_r_curves.isChecked(), grades=self.chk_r_grades.isChecked(),
                          no_overtaking=self.chk_r_overtake.isChecked(), warn_margin=self.spn_warn.value(),
                          chevron_margin=self.spn_chev.value(), sharp_margin=self.spn_sharp.value(),
                          default_e=self.spn_e.value(), clearance=self.spn_clear.value(),
                          edge_ref=self.cmb_ref.currentData(),
                          criteria=self.cmb_crit.currentData(), psd_reduced=self.chk_psd_red.isChecked(),
                          sight_offset=self.spn_msight.value(),
                          start=self.spn_from.value(), end=self.spn_to.value())

    def run_auto(self):
        if self.store.meta.get("criteria") != self.cmb_crit.currentData():
            self.store.set_meta(criteria=self.cmb_crit.currentData())
        with _busy():
            n, findings = self.store.auto_propose(self.auto_config(), restrict=self.chk_restrict.isChecked())
        self.lst_findings.clear()
        names = {"curve": "Curve", "grade_descent": "Steep descent", "grade_ascent": "Steep ascent",
                 "no_overtaking": "No overtaking", "sag_headlight": "Sag (headlights)",
                 "crest_ssd": "Crest (stopping sight)"}
        for f in sorted(findings, key=lambda f: f.start):
            it = QListWidgetItem(f"{format_station(self.store.al.display_station(f.start), 0)}–"
                                 f"{format_station(self.store.al.display_station(f.end), 0)}  "
                                 f"{names.get(f.kind, f.kind)} ({f.direction.lower()}): {f.text}")
            it.setData(Qt.ItemDataRole.UserRole, (f.start + f.end) / 2)
            self.lst_findings.addItem(it)
        self.lbl_auto.setText(f"<b>{n}</b> signs proposed from <b>{len(findings)}</b> findings. "
                              "Sag/crest sight-distance findings are for the designer (no sign proposed).")

    def run_review(self):
        """The report's furniture checks, listed by level (issues first) and chainage."""
        if not self.store:
            return
        from .report import ReportData
        with _busy():
            d = ReportData(self.store, self.auto_config(), barrier_cfg=self.barrier_config(),
                           feature_cfg=self.feature_config())
        fr = getattr(d, "fr", None)
        self.lst_review.clear()
        if fr is None:
            return
        colours = {"issue": "#c0392b", "check": "#b9770e", "info": "#5d6d7e"}
        for c in fr.checks:
            it = QListWidgetItem(f"{c.level.upper():6s} {format_station(self.store.al.display_station(c.start), 0)}  "
                                 f"{c.text}")
            it.setData(Qt.ItemDataRole.UserRole, c.start)
            from qgis.PyQt.QtGui import QColor
            it.setForeground(QColor(colours.get(c.level, "#000000")))
            self.lst_review.addItem(it)
        for note in fr.notes:
            self.lst_review.addItem(QListWidgetItem(f"NOTE   {note}"))
        n = {lv: sum(1 for c in fr.checks if c.level == lv) for lv in ("issue", "check", "info")}
        self.iface.messageBar().pushMessage("Road Furniture Designer",
                                            f"Furniture checks: {n['issue']} issue(s), {n['check']} to check, "
                                            f"{n['info']} for information", MSG_INFO, 6)

    def _zoom_finding(self, item):
        sta = item.data(Qt.ItemDataRole.UserRole)
        if sta is None:
            return
        x, y, _ = self.store.al.point_at(sta)
        from qgis.core import QgsCoordinateTransform, QgsPointXY, QgsRectangle
        xf = QgsCoordinateTransform(self.store.signs.crs(), self.iface.mapCanvas().mapSettings().destinationCrs(),
                                    QgsProject.instance())
        p = xf.transform(QgsPointXY(x, y))
        self.iface.mapCanvas().setExtent(QgsRectangle(p.x() - 250, p.y() - 250, p.x() + 250, p.y() + 250))
        self.iface.mapCanvas().refresh()

    def renumber(self):
        n = self.store.renumber_posts()
        self.iface.messageBar().pushMessage("Road Furniture Designer", f"{n} posts renumbered by chainage", MSG_INFO, 4)

    # ------------------------------------------------------------------ project actions
    def new_project(self):
        lx, _ = QFileDialog.getOpenFileName(self, "Road alignment (LandXML)", "", "LandXML (*.xml *.landxml)")
        if not lx:
            return
        try:
            names = list(dict.fromkeys(alignment_names(lx)))     # byte scan of start tags: instant
        except Exception as ex:
            QMessageBox.critical(self, "Road Furniture Designer", f"Could not read LandXML:\n{ex}")
            return
        if not names:
            QMessageBox.warning(self, "Road Furniture Designer", "No horizontal alignments in that file.")
            return
        name = names[0]
        if len(names) > 1:
            name, ok = QInputDialog.getItem(self, "Alignment", "Sign this alignment:", names, 0, False)
            if not ok:
                return
        from .rfd.alignment import landxml_crs
        lxc = landxml_crs(lx)
        crs = QgsCoordinateReferenceSystem(f"EPSG:{lxc['epsg']}") if lxc.get("epsg") else QgsProject.instance().crs()
        if lxc.get("epsg") and crs.isValid():
            pc = QgsProject.instance().crs()
            if pc.isValid() and pc.authid() != crs.authid():
                self.iface.messageBar().pushMessage(
                    "Road Furniture Designer", f"Sign layer uses the LandXML's CRS {crs.authid()} ({lxc.get('name', '')}); "
                    f"the QGIS project is {pc.authid()} and will reproject on the fly.", MSG_INFO, 8)
        if not crs.isValid() or crs.isGeographic():
            from qgis.gui import QgsProjectionSelectionDialog
            dlg = QgsProjectionSelectionDialog(self)
            dlg.setWindowTitle("CRS of the LandXML coordinates (projected, metres)")
            if not dlg.exec():
                return
            crs = dlg.crs()
        gp, _ = QFileDialog.getSaveFileName(self, "Save Road Furniture Designer project", os.path.splitext(lx)[0] + "_signs.gpkg",
                                            "GeoPackage (*.gpkg)")
        if not gp:
            return
        try:
            with _busy():
                st = SignStore.create(gp, lx, name, crs, QgsProject.instance().title())
        except Exception as ex:
            QMessageBox.critical(self, "Road Furniture Designer", str(ex))
            return
        self.set_store(st)
        self.iface.mapCanvas().setExtent(st.alignment_layer.extent().buffered(50))
        self.iface.mapCanvas().refresh()

    def new_from_line(self):
        """A project from a road line of a QGIS layer, without a LandXML."""
        from .roadline import RoadLineDialog
        layers = self._road_line_layers()
        if not layers:
            self.iface.messageBar().pushMessage("Road Furniture Designer", "Add or draw the road as a line layer first",
                                                MSG_WARNING, 8)
            return
        active = self.iface.activeLayer()
        dlg = RoadLineDialog(layers, active if active in layers else None, self)
        if not dlg.exec():
            return
        gp, _ = QFileDialog.getSaveFileName(self, "Save Road Furniture Designer project", "road_furniture.gpkg",
                                            "GeoPackage (*.gpkg)")
        if gp:
            self.create_from_line(gp if gp.lower().endswith(".gpkg") else gp + ".gpkg", *dlg.choice())

    def create_from_line(self, gpkg, layer, section, side_roads):
        """layer: the line layer (its selected lines, else the longest, are our road); section, side_roads: keys of
        the standard sections."""
        from .roadline import project_from_line
        try:
            with _busy():
                st = project_from_line(gpkg, layer, section, side_roads)
        except Exception as ex:
            QMessageBox.critical(self, "Road Furniture Designer", str(ex))
            return None
        self.set_store(st)
        self.iface.mapCanvas().setExtent(st.alignment_layer.extent().buffered(50))
        self.iface.mapCanvas().refresh()
        n = len(st.junctions.others())
        self.iface.messageBar().pushMessage(
            "Road Furniture Designer", f"Road of {st.al.length:.0f} m from the line, with {n} side road(s) to snap to. It "
            "has no profile or design speed: check the speed used for the sight triangles.", MSG_INFO, 10)
        return st

    def open_project(self):
        gp, _ = QFileDialog.getOpenFileName(self, "Open Road Furniture Designer project", "", "GeoPackage (*.gpkg)")
        if gp:
            self.open_path(gp)

    def open_path(self, gp):
        try:
            with _busy():
                st = SignStore.open(gp)
        except Exception as ex:
            QMessageBox.critical(self, "Road Furniture Designer", str(ex))
            return
        self.set_store(st)

    def _write_failed(self, ex):
        QMessageBox.warning(self, "Road Furniture Designer",
                            f"Could not write the file:\n{ex}\n\nIf it is open in Excel or CAD, close it and "
                            "try again, or choose another folder.")

    def _report_signatories(self):
        """Prepared / checked / approved by for the title blocks; kept with the project."""
        from qgis.PyQt.QtWidgets import QDialog, QDialogButtonBox
        dlg = QDialog(self)
        dlg.setWindowTitle("Title block")
        form = QFormLayout(dlg)
        edits = {}
        for key, label in (("prepared_by", "Prepared by"), ("checked_by", "Checked by"), ("approved_by", "Approved by")):
            e = QLineEdit(self.store.meta.get(key, "") or "")
            e.setPlaceholderText("Name or initials")
            form.addRow(label, e)
            edits[key] = e
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(dlg.accept); bb.rejected.connect(dlg.reject)
        form.addRow(bb)
        if not dlg.exec():
            return False
        self.store.set_meta(**{k: e.text().strip() for k, e in edits.items()})
        return True

    def export_report(self):
        base = os.path.splitext(self.store.gpkg)[0]
        p, _ = QFileDialog.getSaveFileName(self, "Road furniture report", base + "_Road_Furniture_Report.pdf",
                                           "PDF (*.pdf)")
        if not p:
            return
        from .report import ReportData, write_pdf, write_pngs, write_xlsx
        from .plansheet import auto_scale
        auto = auto_scale(self.store.al)
        opts = [f"Auto (1:{auto})", "1:500", "1:1000", "1:1250", "1:2000", "1:2500", "1:5000", "No plan sheets"]
        sc, ok = QInputDialog.getItem(self, "Road furniture report", "Plan layout sheets (A3) at scale:", opts, 0, False)
        if not ok:
            return
        plan_scale = auto if sc.startswith("Auto") else (None if sc.startswith("No") else float(sc.split(":")[1]))
        if not self._report_signatories():
            return
        proj = self.store.meta.get("project")
        stem = os.path.splitext(p)[0]
        with _busy():
            d = ReportData(self.store, self.auto_config(), title="Road Furniture" + (f" – {proj}" if proj else ""),
                           plan_scale=plan_scale, barrier_cfg=self.barrier_config(), feature_cfg=self.feature_config())
            n = write_pdf(p, d, sheet_len=1000.0)
            pngs = write_pngs(stem + "_sheets", d, sheet_len=1000.0)
        try:
            write_xlsx(stem + ".xlsx", d)
        except OSError as ex:
            return self._write_failed(ex)
        self.iface.messageBar().pushMessage(
            "Road Furniture Designer", f"Report: {n} PDF pages, {len(pngs)} PNG sheets and an Excel workbook → "
            f"{os.path.dirname(p)}", MSG_SUCCESS, 8)

    def export_inventory(self):
        base = os.path.splitext(self.store.gpkg)[0]
        p, _ = QFileDialog.getSaveFileName(self, "Export inventory", base + "_Inventory.xlsx", "Excel (*.xlsx)")
        if not p:
            return
        try:
            sl = self.store.export_inventory(p)
        except OSError as ex:
            return self._write_failed(ex)
        self.iface.messageBar().pushMessage(
            "Road Furniture Designer", f"Inventory: {len(sl.faces)} faces, {len(sl.installations)} posts → {p}",
            MSG_SUCCESS, 6)

    def export_civil3d(self):
        base = os.path.splitext(self.store.gpkg)[0]
        dxf, _ = QFileDialog.getSaveFileName(self, "DXF for Civil 3D", base + "_placement.dxf", "DXF (*.dxf)")
        if not dxf:
            return
        if not dxf.lower().endswith(".dxf"):
            dxf += ".dxf"
        p = os.path.splitext(dxf)[0] + ".json"         # the placement package beside it (for the parked Dynamo route)
        scales = ["1:500", "1:1000", "1:1250", "1:2000", "1:2500", "1:5000"]
        sc, ok = QInputDialog.getItem(self, "Plan scale", "Drawing scale for sign symbols and text "
                                      "(symbols print ~10 mm, 25 m at 1:2500):", scales, 4, False)
        if not ok:
            return
        plan_scale = float(sc.split(":")[1])
        try:
            with _busy():
                sl = self.store.export_civil3d(p, dxf, plan_scale=plan_scale)
        except OSError as ex:
            return self._write_failed(ex)
        except ValueError as ex:
            QMessageBox.warning(self, "Road Furniture Designer", str(ex))
            return
        self.iface.messageBar().pushMessage(
            "Road Furniture Designer", f"{len(sl.faces)} signs at {sc} → {dxf}. In Civil 3D open it, COPYBASE "
            f"at 0,0 and PASTEORIG into the project drawing.", MSG_SUCCESS, 10)

    def import_readback(self):
        p, _ = QFileDialog.getOpenFileName(self, "Civil 3D read-back", "", "JSON (*.json)")
        if not p:
            return
        moved, notes = self.store.import_readback(p)
        msg = f"{moved} sign(s) updated from the drawing."
        if notes:
            msg += "\n\n" + "\n".join(notes[:30])
        QMessageBox.information(self, "Road Furniture Designer", msg)

    def closeEvent(self, e):
        if self.iface.mapCanvas().mapTool() is self.tool:
            self.iface.mapCanvas().unsetMapTool(self.tool)
        super().closeEvent(e)
