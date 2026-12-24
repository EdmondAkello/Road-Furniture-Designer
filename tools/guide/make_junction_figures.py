"""Figures of a road from a line and a junction of any shape, taken from the plugin itself.

    QT_QPA_PLATFORM=offscreen python tools/guide/make_junction_figures.py <output folder>      (with the QGIS Python)
"""
import os
import sys
import tempfile
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path[:0] = [os.path.join(ROOT, "qgis_plugin"), ROOT]

from qgis.core import (QgsApplication, QgsFeature, QgsGeometry, QgsLineSymbol, QgsPointXY, QgsProject,  # noqa: E402
                       QgsRectangle, QgsSingleSymbolRenderer, QgsVectorLayer)
from qgis.gui import QgsMapCanvas  # noqa: E402
from qgis.PyQt.QtCore import Qt  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow  # noqa: E402

E0, N0 = 257000.0, 9857000.0


def main(out):
    from road_furniture_designer.dock import RsdDock
    os.makedirs(out, exist_ok=True)
    lyr = QgsVectorLayer("LineString?crs=EPSG:21037&field=name:string", "Roads", "memory")
    fs = []
    for name, pts in (("Main road", [(0, -10), (200, 0), (300, 3), (400, 0), (600, -20)]),
                      ("Side road", [(300, 3), (330, 200)])):
        f = QgsFeature(lyr.fields())
        f.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(E0 + x, N0 + y) for x, y in pts]))
        f["name"] = name
        fs.append(f)
    lyr.dataProvider().addFeatures(fs)
    lyr.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple({"color": "150,150,150", "width": "0.3"})))
    QgsProject.instance().addMapLayer(lyr)
    win, iface, canvas = QMainWindow(), mock.MagicMock(), QgsMapCanvas()
    win.setCentralWidget(canvas)
    win.resize(1500, 950)
    iface.mapCanvas.return_value, iface.mainWindow.return_value = canvas, win
    d = RsdDock(iface, win)
    win.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, d)
    win.show()
    st = d.create_from_line(os.path.join(tempfile.mkdtemp(), "demonstration.gpkg"), lyr, "R5", "R7")
    canvas.setDestinationCrs(lyr.crs())
    d.tabs.setCurrentIndex([d.tabs.tabText(i) for i in range(d.tabs.count())].index("Junctions + bays"))

    def shot(name, box, scroll=0):
        canvas.setLayers([x for x in QgsProject.instance().mapLayers().values()][::-1])
        canvas.setExtent(QgsRectangle(E0 + box[0], N0 + box[1], E0 + box[2], N0 + box[3]))
        d.tabs.currentWidget().verticalScrollBar().setValue(scroll)
        for _ in range(3):
            QgsApplication.processEvents()
            canvas.refresh()
            canvas.waitWhileRendering()
        d.sh_tool.select(d._selected_junction())
        QgsApplication.processEvents()
        win.grab().save(os.path.join(out, name + ".png"))

    def pick(kit):
        d.cmb_jtype.setCurrentIndex(d.cmb_jtype.findData(kit))

    pick("C")
    d.jn_tool.click(QgsPointXY(E0 + 300, N0 + 3))
    jid = d.jn_tool.click(QgsPointXY(E0 + 306, N0 + 40))
    d.refresh()
    d._select_junction(jid)
    d.btn_jshape.setChecked(True)
    shot("fig_junction_handles", (250, -18, 350, 62))
    st.remove_junction(jid)
    d.refresh()
    pick("FREE")
    d.jn_tool.click(QgsPointXY(E0 + 300, N0 + 3))
    for x, y in ((255, -45), (395, -45)):
        d.jn_tool.click(QgsPointXY(E0 + x, N0 + y))
    d.jn_tool.place_free()
    t = d.sh_tool

    def at(i, u, v=0.0):
        return QgsPointXY(*t.edit.shape.world(t.edit.shape.arms[i], u, v))

    def add(what, p, **options):
        t.start_adding(what, options)
        t.add_at(p)
    side = [i for i, a in enumerate(t.edit.shape.arms) if a["src"] != "ours"]
    ours = next(i for i, a in enumerate(t.edit.shape.arms) if a["src"] == "ours")
    add("turn_lane", at(ours, 28))
    for i in side:
        add("splitter", at(i, 17))
        add("give_way", at(i, 15))
        add("crossing", at(i, 20))
        add("centre_line", at(i, 31))
    add("arrow", at(ours, 30, -5), kind="right")
    add("arrow", at(ours, 30, -1.75), kind="straight")
    shot("fig_junction_own_shape", (245, -55, 375, 62), 330)


if __name__ == "__main__":
    app = QgsApplication([], True)
    app.initQgis()
    main(sys.argv[1])
    sys.stdout.flush()
    os._exit(0)                                  # QGIS does not always leave cleanly without a display
