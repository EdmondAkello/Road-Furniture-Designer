"""A road from linework: polylines traced on a plan, a survey or imagery become alignments.

The lines are written as a small LandXML next to the project, so everything that reads alignments (snapping,
junctions, reports, DXF) works as with a design file. Each bend of a polyline is rounded with an arc that stays
within ROUND of the line: a curve digitised every 10 m or so comes back as arcs of about its true radius.
There is no profile and no design speed in linework; the edges come from a typical section.
"""
from __future__ import annotations

import math
from typing import List, Sequence, Tuple

Pt = Tuple[float, float]
ROUND = 0.25                        # m: how far the rounding may leave a vertex
MIN_LENGTH = 20.0                   # m: a shorter main road cannot hold a junction


def clean(pts: Sequence[Sequence[float]]) -> List[Pt]:
    """The points without repeats (closer than 5 cm) and without breaks back on themselves."""
    out: List[Pt] = []
    for p in pts:
        q = (float(p[0]), float(p[1]))
        if not (math.isfinite(q[0]) and math.isfinite(q[1])):
            raise ValueError("The line has a point without coordinates")
        if not out or math.hypot(q[0] - out[-1][0], q[1] - out[-1][1]) > 0.05:
            out.append(q)
    return out


def length(pts: Sequence[Pt]) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def elements(pts: Sequence[Pt], tol: float = ROUND) -> List[tuple]:
    """("line", start, end) and ("arc", start, centre, end, radius, ccw), tangent to each other."""
    pts = clean(pts)
    if len(pts) < 2:
        raise ValueError("The line needs at least two points")
    out, at = [], pts[0]
    for a, b, c in zip(pts, pts[1:], pts[2:]):
        l1, l2 = math.hypot(b[0] - a[0], b[1] - a[1]), math.hypot(c[0] - b[0], c[1] - b[1])
        u, v = ((b[0] - a[0]) / l1, (b[1] - a[1]) / l1), ((c[0] - b[0]) / l2, (c[1] - b[1]) / l2)
        turn = math.atan2(u[0] * v[1] - u[1] * v[0], u[0] * v[0] + u[1] * v[1])
        if abs(turn) < 1e-4:
            continue                                     # straight on: one line through the point
        if abs(turn) > math.radians(150):
            raise ValueError(f"The line turns back on itself at {b[0]:.1f}, {b[1]:.1f}")
        # tangent length: half the shorter side, or less where the arc would leave the corner by more than tol
        t = min(l1 / 2, l2 / 2, tol / math.tan(abs(turn) / 4))
        s, e = (b[0] - t * u[0], b[1] - t * u[1]), (b[0] + t * v[0], b[1] + t * v[1])
        r, sg = t / math.tan(abs(turn) / 2), 1 if turn > 0 else -1
        if math.hypot(s[0] - at[0], s[1] - at[1]) > 1e-6:
            out.append(("line", at, s))
        out.append(("arc", s, (s[0] - sg * r * u[1], s[1] + sg * r * u[0]), e, r, turn > 0))
        at = e
    if math.hypot(pts[-1][0] - at[0], pts[-1][1] - at[1]) > 1e-6:
        out.append(("line", at, pts[-1]))
    return out


def landxml(roads: Sequence[Tuple[str, Sequence[Pt]]], epsg: str = "", crs_name: str = "") -> str:
    """LandXML 1.2 text with one alignment per (name, points)."""
    from .feature_lines import quoteattr

    def pt(tag, p):
        return f"<{tag}>{p[1]:.4f} {p[0]:.4f}</{tag}>"               # northing easting
    seen, body = set(), []
    for name, pts in roads:
        base, k = str(name).strip() or "Road", 2
        name = base
        while name in seen:
            name, k = f"{base} ({k})", k + 1
        seen.add(name)
        geom, total = [], 0.0
        for el in elements(pts):
            if el[0] == "line":
                n = math.hypot(el[2][0] - el[1][0], el[2][1] - el[1][1])
                geom.append(f'<Line length="{n:.6f}">{pt("Start", el[1])}{pt("End", el[2])}</Line>')
            else:
                _, s, c, e, r, ccw = el
                a = math.atan2(e[1] - c[1], e[0] - c[0]) - math.atan2(s[1] - c[1], s[0] - c[0])
                n = r * ((a if ccw else -a) % (2 * math.pi))
                geom.append(f'<Curve rot="{"ccw" if ccw else "cw"}" crvType="arc" radius="{r:.6f}" length="{n:.6f}">'
                            f'{pt("Start", s)}{pt("Center", c)}{pt("End", e)}</Curve>')
            total += n
        body.append(f'<Alignment name={quoteattr(name)} length="{total:.6f}" staStart="0">\n<CoordGeom>\n'
                    + "\n".join(geom) + "\n</CoordGeom>\n</Alignment>")
    system = f'<CoordinateSystem epsgCode={quoteattr(epsg)} desc={quoteattr(crs_name)}/>\n' if epsg else ""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<LandXML xmlns="http://www.landxml.org/schema/LandXML-1.2" '
            'version="1.2">\n<Units><Metric linearUnit="meter" areaUnit="squareMeter" volumeUnit="cubicMeter" '
            'temperatureUnit="celsius" pressureUnit="milliBars" angularUnit="decimal degrees" '
            'directionUnit="decimal degrees"/></Units>\n' + system
            + '<Application name="Road Furniture Designer" desc="Alignments traced from linework"/>\n'
            '<Alignments>\n' + "\n".join(body) + "\n</Alignments>\n</LandXML>\n")


def write(path, main: Tuple[str, Sequence[Pt]], others=(), epsg: str = "", crs_name: str = "") -> str:
    """Write the main road and the other roads; lines too short or broken among the others are left out.
    Returns the main road's name in the file."""
    if length(clean(main[1])) < MIN_LENGTH:
        raise ValueError(f"The road line is under {MIN_LENGTH:g} m long")
    roads = [(str(main[0]).strip() or "Road", main[1])]
    for name, pts in others:
        try:
            if length(clean(pts)) >= MIN_LENGTH:
                elements(pts)
                roads.append((name, pts))
        except ValueError:
            continue
    text = landxml(roads, epsg, crs_name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return roads[0][0]
