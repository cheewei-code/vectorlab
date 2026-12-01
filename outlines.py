"""Measure an image's colour regions as text, so a model can copy exact geometry.

Vision models read an illustration's meaning well but place coordinates
loosely. VectorLab therefore traces the outline of every flat colour region
and lists the points in source pixels; the model decides the structure and
copies the geometry.
"""
import cv2
import numpy as np
from PIL import Image

MAX_COLORS = 6
SAME_COLOR = 24         # Largest channel difference between shades treated as one colour.
MIN_SHARE = 0.005      # Colours covering less of the opaque area are merged into the nearest one.
MIN_AREA = 20           # Outlines enclosing fewer pixels are dropped as noise.
POINT_BUDGET = 2500     # Simplification grows until the listing fits this many points.
TOLERANCES = (1.0, 1.5, 2.0, 3.0, 4.0)


def hex_color(rgb):
    return "#" + "".join(f"{int(round(value)):02x}" for value in rgb)


def measure(image):
    """Return {"colors": [...], "outlines": [...], "transparent": bool} for an RGBA image.

    Each colour is {"hex", "share"} of the opaque area. Each outline is
    {"id", "color", "hole_of", "bbox": (x0, y0, x1, y1), "points": [(x, y), ...]}.
    """
    rgba = np.asarray(image.convert("RGBA"))
    opaque = rgba[:, :, 3] >= 128
    count = int(opaque.sum())
    if not count:
        return {"colors": [], "outlines": [], "transparent": True}
    pixels = rgba[:, :, :3][opaque].astype(np.float32)

    # Median cut finds the main colours; rare ones (often antialiasing between
    # two colours) are folded into the nearest remaining colour.
    sample = Image.fromarray(pixels[None, :, :].astype(np.uint8), "RGB")
    palette = np.array(sample.quantize(MAX_COLORS, Image.Quantize.MEDIANCUT).getpalette()[:MAX_COLORS * 3],
                       np.float32).reshape(-1, 3)
    # Texture and grain split one flat colour into near-identical shades; treat
    # shades closer than SAME_COLOR as one colour.
    merged = []
    for color in palette:
        if all(np.abs(color - other).max() > SAME_COLOR for other in merged):
            merged.append(color)
    palette = np.array(merged, np.float32)
    while True:
        nearest = np.argmin(((pixels[:, None, :] - palette[None, :, :]) ** 2).sum(-1), axis=1)
        shares = np.bincount(nearest, minlength=len(palette)) / count
        keep = shares >= MIN_SHARE
        if keep.all() or keep.sum() == 0:
            break
        palette = palette[keep]
    # Each colour is the median of the pixels it claims, which ignores antialiasing.
    colors = [np.median(pixels[nearest == index], axis=0) for index in range(len(palette))]
    order = np.argsort(-shares)

    labels = np.full(opaque.shape, -1, np.int16)
    labels[opaque] = nearest
    found = []
    for index in order:
        mask = (labels == index).astype(np.uint8) * 255
        contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        for position, contour in enumerate(contours):
            if cv2.contourArea(contour) < MIN_AREA:
                continue
            found.append((hex_color(colors[index]), contour, position, hierarchy[0][position][3]))

    for tolerance in TOLERANCES:
        simplified = [cv2.approxPolyDP(contour, tolerance, True) for _, contour, _, _ in found]
        if sum(len(poly) for poly in simplified) <= POINT_BUDGET:
            break
    outlines = []
    ids = {}
    for (color, contour, position, parent), poly in zip(found, simplified):
        key = (color, position)
        ids[key] = f"o{len(outlines) + 1}"
        x, y, w, h = cv2.boundingRect(contour)
        outlines.append({"id": ids[key], "color": color, "parent": (color, parent) if parent >= 0 else None,
                         "bbox": (x, y, x + w, y + h), "points": [tuple(int(v) for v in p[0]) for p in poly]})
    for outline in outlines:
        outline["hole_of"] = ids.get(outline.pop("parent"))
    return {
        "colors": [{"hex": hex_color(colors[index]), "share": float(shares[index])} for index in order],
        "outlines": outlines,
        "transparent": bool((rgba[:, :, 3] < 128).mean() >= 0.01),
        "tolerance": tolerance,
    }


def describe(measured, box=None):
    """Format measurements for a prompt; with `box` (x0, y0, x1, y1), only outlines touching it."""
    lines = ["Colours, by share of the opaque area: "
             + ", ".join(f"{color['hex']} {color['share'] * 100:.0f}%" for color in measured["colors"]) + "."]
    if measured["transparent"]:
        lines.append("Pixels outside every outline are transparent.")
    shown = [outline for outline in measured["outlines"]
             if box is None or not (outline["bbox"][2] < box[0] or outline["bbox"][0] > box[2]
                                    or outline["bbox"][3] < box[1] or outline["bbox"][1] > box[3])]
    if box is not None:
        lines.append(f"Only outlines touching x {box[0]} to {box[2]}, y {box[1]} to {box[3]} are listed.")
    lines.append(f"Outlines are closed polygons, accurate to about {measured['tolerance']:g} pixels:")
    for outline in shown:
        x0, y0, x1, y1 = outline["bbox"]
        kind = f"hole in {outline['hole_of']}" if outline["hole_of"] else "region"
        points = " ".join(f"{x},{y}" for x, y in outline["points"])
        lines.append(f"{outline['id']} {outline['color']} {kind}, bbox {x0},{y0} to {x1},{y1}: {points}")
    return "\n".join(lines)
