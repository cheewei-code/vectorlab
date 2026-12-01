"""Measure an image's colour regions and build exact, smooth scenes from them.

Vision models read an illustration's meaning well but place coordinates
loosely, and they cannot fit curves numerically. VectorLab therefore traces
every flat colour region itself, fits smooth Bezier curves (or circles,
ellipses, and rounded rectangles where they fit), and asks the model only to
name the parts. `assemble` then builds the scene from the measured geometry.
"""
import json
import math

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from vectorlab import primitive

MAX_COLORS = 16         # Most colours a drawing is traced with; flat illustrations usually need far fewer.
SAME_COLOR = 24         # Largest channel difference between shades treated as one colour.
MIN_PEAK = 0.0005       # A colour must fill this share of the opaque area with near-identical pixels.
MIN_SHARE = 0.0005      # Colours covering less of the opaque area are merged into the nearest one.
CLEAR_COLOR = 12        # A pixel this close to a palette colour clearly is that colour.
NEARBY = 2              # Source pixels from a clear pixel within which its colour may appear.
FLAT_RESIDUAL = 0.05    # Above this share of off-palette pixels away from edges, the image is not flat.
BAND_CORE = 0.25        # A blend colour is an antialiasing band when erosion keeps less than this share.
MIN_AREA = 20           # Regions and holes enclosing fewer source pixels are dropped as noise.
POINT_BUDGET = 2500     # The polygons in the prompt are simplified until they fit this many points.
TOLERANCES = (1.5, 2.0, 3.0, 4.0, 6.0)
MARK_SIDE = 1024        # Longest side of the image with region ids drawn on it.
MARK_COLOR = (200, 0, 110)
UPSCALED_PIXELS = 16_000_000  # Tracing runs at up to 4x, within this many pixels.
SPACING = 0.5           # Source pixels between resampled contour points.
FIT_ERROR = 0.5         # Largest distance, in source pixels, between a fitted curve and the edge.
PRIMITIVE_TOLERANCE = 0.75
SMOOTHING = 1.0         # Gaussian sigma, in source pixels, that removes pixel stair-steps.
CORNER_ANGLE = 50       # Degrees of turning, within 4 pixels, that make a corner.
MIN_LINE = 10           # Shortest straight stretch, in source pixels, written as a line.
LINE_TOLERANCE = 0.6    # Largest distance, in source pixels, from a straight stretch to its line.
LINE_BEND = 3           # Largest change of direction, in degrees, along a straight stretch.


def hex_color(rgb):
    return "#" + "".join(f"{int(round(value)):02x}" for value in rgb)


def fmt(value):
    return f"{value:.1f}".rstrip("0").rstrip(".") if abs(value) >= 0.05 else "0"


# ---------- Colours and regions ----------

def palette(pixels, count, opaque=None):
    """The main colours of `pixels` (N x 3 float32): grain and antialiasing fold into the colour they belong to.

    `opaque` is the image's opaque mask, whose True pixels are `pixels` in
    row order; with it, thin antialiasing bands between two colours are
    recognised and dropped even when they are common enough to pass MIN_SHARE.
    """
    colors = peaks(pixels, count)
    while True:
        nearest = np.argmin(((pixels[:, None, :] - colors[None, :, :]) ** 2).sum(-1), axis=1)
        shares = np.bincount(nearest, minlength=len(colors)) / count
        keep = shares >= MIN_SHARE
        if keep.all() and opaque is not None:
            keep &= ~antialiasing_bands(colors, nearest, opaque)
        if keep.all() or not keep.any():
            break
        colors = colors[keep]
    # The median of the pixels each colour claims ignores antialiasing.
    colors = np.array([np.median(pixels[nearest == index], axis=0) for index in range(len(colors))], np.float32)
    return colors, shares


def peaks(pixels, count):
    """Candidate colours: the most common colours, each at least SAME_COLOR from the others.

    Pixels are binned at 8 levels per channel, so grain and JPEG noise fall in
    one bin. A flat area is a tall peak; antialiasing and gradients spread
    thinly over many bins. Small but solid details (a dot, an eye) still form
    a clear peak, which median-cut would merge into a larger neighbour.
    """
    bins = pixels.astype(np.int32) // 8
    keys = (bins[:, 0] << 10) | (bins[:, 1] << 5) | bins[:, 2]
    _, inverse, counts = np.unique(keys, return_inverse=True, return_counts=True)
    chosen = []
    for key in np.argsort(-counts):
        if counts[key] < max(MIN_PEAK * count, 1) or len(chosen) >= MAX_COLORS:
            break
        color = pixels[inverse == key].mean(axis=0)
        if all(np.abs(color - other).max() > SAME_COLOR for other in chosen):
            chosen.append(color)
    return np.array(chosen, np.float32)


def antialiasing_bands(colors, nearest, opaque):
    """Flag colours that are only the soft edge between two other colours.

    Such a colour lies on the blend between two other colours, and its pixels
    form strips one or two pixels wide: one step of erosion removes nearly all
    of them. Strongly antialiased artwork can make these bands common enough
    to look like a colour, which would trace as a thin outline around shapes.
    """
    labels = np.full(opaque.shape, -1, np.int16)
    labels[opaque] = nearest
    flags = np.zeros(len(colors), bool)
    if len(colors) < 3:
        return flags
    for index, color in enumerate(colors):
        blended = False
        for first in range(len(colors)):
            for second in range(first + 1, len(colors)):
                if index in (first, second):
                    continue
                a, b = colors[first], colors[second]
                span = a - b
                t = float(np.clip((color - b) @ span / max(span @ span, 1e-6), 0, 1))
                if 0.1 < t < 0.9 and np.abs(color - (b + t * span)).max() <= SAME_COLOR:
                    blended = True
        if not blended:
            continue
        mask = (labels == index).astype(np.uint8)
        total = int(mask.sum())
        core = int(cv2.erode(mask, np.ones((3, 3), np.uint8)).sum())
        flags[index] = total > 0 and core < BAND_CORE * total
    return flags


def off_palette(pixels, colors, opaque):
    """Share of opaque pixels, away from colour edges, that no palette colour matches.

    Edge pixels are skipped because antialiasing blends two colours there in
    any flat drawing. What remains off the palette is shading, gradient, or
    photographic texture.
    """
    distance = ((pixels[:, None, :] - colors[None, :, :]) ** 2).sum(-1)
    nearest = np.argmin(distance, axis=1)
    labels = np.full(opaque.shape, 255, np.uint8)
    labels[opaque] = nearest
    kernel = np.ones((3, 3), np.uint8)
    interior = (cv2.dilate(labels, kernel) == cv2.erode(labels, kernel))[opaque]
    if not interior.any():
        return 0.0
    far = np.sqrt(distance[np.arange(len(pixels)), nearest]) > SAME_COLOR
    return float((far & interior).sum() / interior.sum())


def clear_colors(rgb, colors):
    """Each pixel's nearest colour, and whether the pixel clearly is that colour.

    A pixel is clear when it is within CLEAR_COLOR of its colour, or when it is
    not better explained as a blend of two other colours. The second case
    keeps thin antialiased lines, which never reach their full colour but are
    no blend of anything else.
    """
    pixels = rgb.reshape(-1, 3).astype(np.float32)
    distance = np.sqrt(((pixels[:, None, :] - colors[None, :, :]) ** 2).sum(-1))
    nearest = distance.argmin(-1)
    own = distance[np.arange(len(pixels)), nearest]
    clear = own <= CLEAR_COLOR
    unclear = np.flatnonzero(~clear)
    blend = np.full(len(unclear), np.inf, np.float32)
    values, owners = pixels[unclear], nearest[unclear]
    with np.errstate(all="ignore"):  # NumPy on macOS can warn spuriously inside matmul.
        for first in range(len(colors)):
            for second in range(first + 1, len(colors)):
                a, b = colors[first], colors[second]
                span = b - a
                t = np.clip((values - a) @ span / max(float(span @ span), 1e-6), 0, 1)
                gap = np.linalg.norm(values - (a + t[:, None] * span), axis=1)
                others = (owners != first) & (owners != second)
                blend[others] = np.minimum(blend[others], gap[others])
    clear[unclear] = blend > own[unclear]
    height, width = rgb.shape[:2]
    return nearest.reshape(height, width), clear.reshape(height, width)


def upscaled_labels(rgba, colors):
    """Label every pixel of a bicubic upscale with its nearest colour (-1 transparent).

    Upscaling turns antialiased edge pixels into a sub-pixel position for the
    boundary between two colours, so traced edges are accurate to a fraction
    of a source pixel.
    """
    height, width = rgba.shape[:2]
    factor = max(1, min(4, int(math.sqrt(UPSCALED_PIXELS / (width * height)))))
    rgb = rgba[:, :, :3].copy()
    alpha = rgba[:, :, 3]
    transparent = alpha < 128
    if transparent.any() and (~transparent).any():
        # Give transparent pixels the colour of the nearest opaque pixel, so
        # interpolation near the silhouette does not blend in black.
        _, nearest = cv2.distanceTransformWithLabels(transparent.astype(np.uint8), cv2.DIST_L2, 3,
                                                     labelType=cv2.DIST_LABEL_PIXEL)
        opaque = np.argwhere(~transparent)
        source = opaque[np.clip(nearest - 1, 0, len(opaque) - 1)]
        rgb = rgb[source[:, :, 0], source[:, :, 1]]
    # Where each colour may appear: within NEARBY source pixels of a pixel that
    # clearly is that colour. The blend at the edge between two colours can
    # sit close to a third colour (red into cream passes near pink); without
    # this, the blend would trace as a thin ring of that third colour.
    nearest_source, solid = clear_colors(rgb, colors)
    solid &= ~transparent
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * NEARBY + 1, 2 * NEARBY + 1))
    size = (width * factor, height * factor)
    rgb = cv2.resize(rgb, size, interpolation=cv2.INTER_CUBIC).astype(np.int32)
    alpha = cv2.resize(alpha, size, interpolation=cv2.INTER_CUBIC)
    best = np.full(rgb.shape[:2], np.iinfo(np.int32).max, np.int32)
    labels = np.zeros(rgb.shape[:2], np.int16)
    allowed_any = np.zeros(rgb.shape[:2], bool)
    for index, color in enumerate(colors.astype(np.int32)):
        nearby = cv2.dilate((solid & (nearest_source == index)).astype(np.uint8), kernel)
        allowed = cv2.resize(nearby, size, interpolation=cv2.INTER_NEAREST) > 0
        allowed_any |= allowed
        distance = ((rgb - color) ** 2).sum(-1)
        closer = allowed & (distance < best)
        best[closer] = distance[closer]
        labels[closer] = index
    # Pixels with no clear colour nearby (rare: noise, tiny specks) take the nearest one.
    for index, color in enumerate(colors.astype(np.int32)):
        distance = ((rgb - color) ** 2).sum(-1)
        closer = ~allowed_any & (distance < best)
        best[closer] = distance[closer]
        labels[closer] = index
    labels[alpha < 128] = -1
    return labels, factor


# ---------- Curve fitting ----------

def resample(points, spacing):
    """Resample a closed polyline to points `spacing` apart."""
    closed = np.vstack([points, points[:1]])
    steps = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    distance = np.concatenate([[0], np.cumsum(steps)])
    count = max(8, int(distance[-1] / spacing))
    at = np.linspace(0, distance[-1], count, endpoint=False)
    return np.column_stack([np.interp(at, distance, closed[:, 0]), np.interp(at, distance, closed[:, 1])])


def smooth(points, sigma, closed):
    """Gaussian smoothing along the curve; open runs keep their end points."""
    radius = int(3 * sigma) + 1
    if len(points) <= radius + 2:
        return points
    kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
    kernel /= kernel.sum()
    if closed:
        padded = np.vstack([points[-radius:], points, points[:radius]])
    else:
        padded = np.vstack([2 * points[0] - points[radius:0:-1], points, 2 * points[-1] - points[-2:-radius - 2:-1]])
    result = np.column_stack([np.convolve(padded[:, axis], kernel, mode="valid") for axis in (0, 1)])
    return result


def turning(points, step):
    """Turning angle at each point of a closed curve, using chords `step` points long."""
    before = points - np.roll(points, step, axis=0)
    after = np.roll(points, -step, axis=0) - points
    cross = before[:, 0] * after[:, 1] - before[:, 1] * after[:, 0]
    dot = (before * after).sum(axis=1)
    return np.abs(np.arctan2(cross, dot))


def corners(points):
    """Indices of sharp corners, including slightly antialiased ones.

    A corner turns by the same angle whether measured over 4 or 8 pixels
    either side, because the edges beyond it are straight. A tight curve such
    as a fingertip keeps turning, so its 8-pixel angle is much larger.
    """
    near, far = max(2, int(4 / SPACING)), max(3, int(8 / SPACING))
    if len(points) < 2 * far + 2:
        return []
    angle_near, angle_far = turning(points, near), turning(points, far)
    candidate = (angle_near > math.radians(CORNER_ANGLE)) & (angle_far < 1.35 * angle_near)
    found = []
    for index in np.flatnonzero(candidate):
        window = np.arange(index - near, index + near + 1) % len(points)
        if angle_near[index] >= angle_near[window].max() and all(
                min(abs(index - other), len(points) - abs(index - other)) > near for other in found):
            found.append(int(index))
    return sorted(found)


def straight_spans(run):
    """(start, end) index pairs of straight stretches in an open run of points.

    Flat stretches at least MIN_LINE pixels long are checked against their
    chord and split where they bend, so they can be written as exact lines.
    """
    step = max(2, int(3 / SPACING))
    count = len(run)
    if count < 2 * step + 2:
        return []
    before = run[np.clip(np.arange(count) - step, 0, count - 1)]
    after = run[np.clip(np.arange(count) + step, 0, count - 1)]
    incoming, outgoing = run - before, after - run
    cross = incoming[:, 0] * outgoing[:, 1] - incoming[:, 1] * outgoing[:, 0]
    dot = (incoming * outgoing).sum(axis=1)
    flat = np.abs(np.arctan2(cross, dot)) < math.radians(LINE_BEND)
    flat[0] = flat[-1] = True  # Run ends are corners; the angle there is one-sided.
    minimum = int(MIN_LINE / SPACING)
    spans = []

    def check(begin, finish):
        if finish - begin < minimum:
            return
        chord = run[finish] - run[begin]
        length = np.linalg.norm(chord)
        normal = np.array([-chord[1], chord[0]]) / max(length, 1e-9)
        with np.errstate(all="ignore"):  # NumPy on macOS can warn spuriously inside matmul.
            deviation = np.abs((run[begin:finish + 1] - run[begin]) @ normal)
        # A gentle arc stays close to its chord, but its direction keeps
        # changing; a line's first and last thirds point the same way.
        third = max(1, (finish - begin) // 3)
        head, tail = run[begin + third] - run[begin], run[finish] - run[finish - third]
        bend = abs(math.atan2(head[0] * tail[1] - head[1] * tail[0], head @ tail))
        if deviation.max() <= LINE_TOLERANCE and bend <= math.radians(LINE_BEND):
            spans.append((begin, finish))
            return
        split = begin + int(np.argmax(deviation))
        check(begin, split)
        check(split, finish)

    index = 0
    while index < count:
        if not flat[index]:
            index += 1
            continue
        stop = index
        while stop + 1 < count and flat[stop + 1]:
            stop += 1
        check(index, stop)
        index = stop + 1
    return sorted(spans)


def bezier(control, t):
    mt = 1 - t
    return ((mt ** 3)[:, None] * control[0] + (3 * mt * mt * t)[:, None] * control[1]
            + (3 * mt * t * t)[:, None] * control[2] + (t ** 3)[:, None] * control[3])


def fit_bezier(points, start, end, parameters):
    """Least-squares cubic with fixed end points and tangent directions (Schneider)."""
    first, last = points[0], points[-1]
    t = parameters
    b1, b2 = 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t ** 2
    a1, a2 = start[None, :] * b1[:, None], end[None, :] * b2[:, None]
    c = np.array([[(a1 * a1).sum(), (a1 * a2).sum()], [(a1 * a2).sum(), (a2 * a2).sum()]])
    base = bezier(np.array([first, first, last, last]), t)
    x = np.array([((points - base) * a1).sum(), ((points - base) * a2).sum()])
    length = np.linalg.norm(last - first)
    try:
        alpha = np.linalg.solve(c, x)
    except np.linalg.LinAlgError:
        alpha = np.array([length / 3, length / 3])
    if alpha.min() < 1e-6 * length or not np.isfinite(alpha).all():
        alpha = np.array([length / 3, length / 3])
    return np.array([first, first + start * alpha[0], last + end * alpha[1], last])


def reparameterize(points, control, parameters):
    """One Newton step moving each parameter to the curve point nearest its sample."""
    t = parameters
    mt = 1 - t
    d1 = (3 * mt[:, None] ** 2 * (control[1] - control[0]) + 6 * (mt * t)[:, None] * (control[2] - control[1])
          + 3 * t[:, None] ** 2 * (control[3] - control[2]))
    d2 = 6 * mt[:, None] * (control[2] - 2 * control[1] + control[0]) + 6 * t[:, None] * (
        control[3] - 2 * control[2] + control[1])
    difference = bezier(control, t) - points
    numerator = (difference * d1).sum(axis=1)
    denominator = (d1 * d1).sum(axis=1) + (difference * d2).sum(axis=1)
    step = np.divide(numerator, denominator, out=np.zeros_like(numerator), where=np.abs(denominator) > 1e-9)
    return np.clip(t - step, 0, 1)


def unit(vector):
    length = np.linalg.norm(vector)
    return vector / length if length > 1e-9 else np.array([1.0, 0.0])


def fit_run(points, start, end, depth=0):
    """Fit an open run of points with cubic Beziers within FIT_ERROR; returns control point arrays."""
    if len(points) < 3:
        length = np.linalg.norm(points[-1] - points[0])
        return [np.array([points[0], points[0] + start * length / 3, points[-1] + end * length / 3, points[-1]])]
    steps = np.linalg.norm(np.diff(points, axis=0), axis=1)
    parameters = np.concatenate([[0], np.cumsum(steps)]) / max(steps.sum(), 1e-9)
    for _ in range(6):
        control = fit_bezier(points, start, end, parameters)
        errors = np.linalg.norm(bezier(control, parameters) - points, axis=1)
        if errors.max() <= FIT_ERROR:
            return [control]
        parameters = reparameterize(points, control, parameters)
    split = int(np.argmax(errors[1:-1])) + 1 if depth < 40 else len(points) // 2
    split = min(max(split, 1), len(points) - 2)
    middle = unit(points[split - 1] - points[split + 1])
    return fit_run(points[:split + 1], start, middle, depth + 1) + fit_run(points[split:], -middle, end, depth + 1)


def fit_closed(points):
    """Smooth closed path data through a traced contour.

    Sharp corners stay sharp, straight stretches become exact lines, and the
    curves between them are cubic Beziers that leave the lines tangentially.
    """
    points = resample(points, SPACING)
    found = corners(smooth(points, 0.5 / SPACING, True))
    smoothed = smooth(points, SMOOTHING / SPACING, True)
    tangent_step = max(2, int(2 / SPACING))
    if not found:
        # A smooth loop: break it in two with matching tangents.
        breaks, sharp = [0, len(points) // 2], False
    else:
        breaks, sharp = found, True
    pieces = []  # ("L", end point) or ("C", control points)
    for number, begin in enumerate(breaks):
        finish = breaks[(number + 1) % len(breaks)]
        indices = np.arange(begin, finish + (len(points) if finish <= begin else 0) + 1) % len(points)
        run = smoothed[indices] if not sharp else smooth(points[indices], SMOOTHING / SPACING, False)
        if sharp:
            start = unit(run[min(tangent_step, len(run) - 1)] - run[0])
            end = unit(run[max(len(run) - 1 - tangent_step, 0)] - run[-1])
        else:
            start = unit(smoothed[(begin + tangent_step) % len(points)] - smoothed[begin - tangent_step])
            end = -unit(smoothed[(finish + tangent_step) % len(points)] - smoothed[finish - tangent_step])
        cursor, tangent = 0, start
        for line_start, line_end in straight_spans(run):
            direction = unit(run[line_end] - run[line_start])
            if line_start > cursor:
                if line_start - cursor < 3:
                    pieces.append(("L", run[line_start]))
                else:
                    pieces.extend(("C", control) for control in fit_run(run[cursor:line_start + 1], tangent, -direction))
            pieces.append(("L", run[line_end]))
            cursor, tangent = line_end, direction
        if cursor < len(run) - 1:
            if len(run) - 1 - cursor < 3:
                pieces.append(("L", run[-1]))
            else:
                pieces.extend(("C", control) for control in fit_run(run[cursor:], tangent, end))
    first = smoothed[breaks[0]] if not sharp else smooth(points[[breaks[0]]], 1, False)[0]
    commands = [f"M{fmt(first[0])} {fmt(first[1])}"]
    for kind, value in pieces:
        if kind == "L":
            commands.append(f"L{fmt(value[0])} {fmt(value[1])}")
            continue
        chord = value[3] - value[0]
        length = np.linalg.norm(chord)
        normal = np.array([-chord[1], chord[0]]) / max(length, 1e-9)
        if length > 0 and max(abs((value[1] - value[0]) @ normal), abs((value[2] - value[0]) @ normal)) < 0.25:
            commands.append(f"L{fmt(value[3][0])} {fmt(value[3][1])}")
        else:
            commands.append("C" + " ".join(f"{fmt(x)} {fmt(y)}" for x, y in value[1:]))
    return " ".join(commands) + "Z"


def shape_of(contour):
    """A circle, ellipse, or rounded rectangle when one fits the contour, else None."""
    with np.errstate(all="ignore"):  # NumPy on macOS can warn spuriously inside matmul.
        found = primitive(contour.astype(np.float32).reshape(-1, 1, 2), PRIMITIVE_TOLERANCE)
    if not found:
        return None
    tag, attributes = found
    values = {key: float(value) for key, value in attributes.items() if key != "transform"}
    rotate = None
    if "transform" in attributes:
        angle, x, y = (float(value) for value in attributes["transform"][7:-1].split())
        turn = angle % 180
        if abs(turn - 90) <= 0.5:
            # A quarter turn: swap the axes instead of rotating.
            if tag == "rect":
                cx, cy = values["x"] + values["width"] / 2, values["y"] + values["height"] / 2
                values.update(x=cx - values["height"] / 2, y=cy - values["width"] / 2,
                              width=values["height"], height=values["width"])
            elif tag == "ellipse":
                values.update(rx=values["ry"], ry=values["rx"])
        elif 0.5 < turn < 179.5:
            rotate = [round(angle, 2), round(x, 1), round(y, 1)]
    geometry = {"type": tag, **{key: round(value, 1) for key, value in values.items()}}
    if tag == "rect":
        geometry["ry"] = geometry["rx"]
    return geometry, rotate


# ---------- Measurement ----------

def measure(image):
    """Trace the colour regions of an RGBA image.

    Returns {"colors", "outlines", "transparent", "tolerance", "size",
    "residual", "flat", "alpha"}; "flat" is False for shading, gradients, and
    photos, which a few flat colours cannot represent. Each
    outline is {"id", "color", "hole_of", "bbox", "area", "points" (a coarse
    polygon for prompts), "contour" (source pixels)}.
    """
    rgba = np.asarray(image.convert("RGBA"))
    height, width = rgba.shape[:2]
    opaque = rgba[:, :, 3] >= 128
    count = int(opaque.sum())
    result = {"colors": [], "outlines": [], "transparent": True, "tolerance": TOLERANCES[0],
              "size": (width, height), "residual": 0.0, "flat": True}
    if not count:
        return result
    pixels = rgba[:, :, :3][opaque].astype(np.float32)
    colors, shares = palette(pixels, count, opaque)
    residual = off_palette(pixels, colors, opaque)
    labels, factor = upscaled_labels(rgba, colors)
    order = np.argsort(-shares)

    found = []
    for index in order:
        mask = (labels == index).astype(np.uint8) * 255
        contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        for position, contour in enumerate(contours):
            # Upscaled pixel centres back to source pixels.
            points = (contour.reshape(-1, 2).astype(np.float64) + 0.5) / factor
            area = cv2.contourArea(points.astype(np.float32))
            if area < MIN_AREA:
                continue
            found.append({"color": hex_color(colors[index]), "key": (int(index), position),
                          "parent": (int(index), int(hierarchy[0][position][3])) if hierarchy[0][position][3] >= 0
                          else None, "contour": points, "area": float(area)})
    for tolerance in TOLERANCES:
        polygons = [cv2.approxPolyDP(item["contour"].astype(np.float32).reshape(-1, 1, 2), tolerance, True)
                    for item in found]
        if sum(len(polygon) for polygon in polygons) <= POINT_BUDGET:
            break
    ids = {item["key"]: f"o{number}" for number, item in enumerate(found, 1)}
    for item, polygon in zip(found, polygons):
        x0, y0 = item["contour"].min(axis=0)
        x1, y1 = item["contour"].max(axis=0)
        result["outlines"].append({
            "id": ids[item["key"]], "color": item["color"], "hole_of": ids.get(item["parent"]),
            "bbox": (int(x0), int(y0), int(math.ceil(x1)), int(math.ceil(y1))), "area": item["area"],
            "points": [(int(round(x)), int(round(y))) for x, y in polygon.reshape(-1, 2)],
            "contour": item["contour"],
        })
    result.update(
        colors=[{"hex": hex_color(colors[index]), "share": float(shares[index])} for index in order],
        transparent=bool((rgba[:, :, 3] < 128).mean() >= 0.01), tolerance=tolerance,
        residual=residual, flat=residual <= FLAT_RESIDUAL)
    result["alpha"] = rgba[:, :, 3]
    return result


def region_masks(measured):
    """Yield (region, mask) for every region: its fill without its holes, in source pixels."""
    width, height = measured["size"]
    holes = {}
    for outline in measured["outlines"]:
        if outline["hole_of"]:
            holes.setdefault(outline["hole_of"], []).append(outline)
    for region in measured["outlines"]:
        if region["hole_of"]:
            continue
        mask = np.zeros((height, width), np.uint8)
        cv2.fillPoly(mask, [np.round(region["contour"]).astype(np.int32)], 1)
        for hole in holes.get(region["id"], []):
            cv2.fillPoly(mask, [np.round(hole["contour"]).astype(np.int32)], 0)
        yield region, mask, len(holes.get(region["id"], []))


def label_points(mask, spread):
    """Points deep inside a region where its id can be drawn.

    Usually one point. A region with many holes is connected line work running
    through several objects, so its id is drawn at up to four places far apart,
    showing that one id covers them all.
    """
    distance = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    points = []
    for _ in range(4 if spread else 1):
        y, x = np.unravel_index(int(np.argmax(distance)), distance.shape)
        if distance[y, x] < 2 or (points and distance[y, x] < 3):
            break
        points.append((int(x), int(y)))
        radius = int(max(mask.shape) * 0.22)
        cv2.circle(distance, (int(x), int(y)), radius, 0, -1)
    return points


def mark_image(image, measured):
    """The illustration over white with each region's id drawn inside it, for the labelling prompt.

    Listing polygons as numbers costs many tokens; a vision model reads ids
    placed on the picture directly (set-of-mark prompting).
    """
    width, height = measured["size"]
    scale = min(1.0, MARK_SIDE / max(width, height))
    marked = Image.alpha_composite(Image.new("RGBA", image.size, "white"), image.convert("RGBA")).convert("RGB")
    if scale < 1:
        marked = marked.resize((round(width * scale), round(height * scale)), Image.LANCZOS)
    draw = ImageDraw.Draw(marked)
    font = ImageFont.load_default(size=max(12, round(15 * marked.width / MARK_SIDE)))
    for region, mask, holes in region_masks(measured):
        for x, y in label_points(mask, holes >= 3):
            x, y = x * scale, y * scale
            half = draw.textlength(region["id"], font=font) / 2
            draw.rectangle((x - half - 3, y - 9, x + half + 3, y + 9), fill=(255, 255, 255), outline=MARK_COLOR)
            draw.text((x - half, y - 8), region["id"], fill=MARK_COLOR, font=font)
    return marked


def label_listing(measured):
    """Short text for the labelling prompt: each region's id, colour, box, size, and holes."""
    regions = [outline for outline in measured["outlines"] if not outline["hole_of"]]
    holes = {}
    for outline in measured["outlines"]:
        if outline["hole_of"]:
            holes[outline["hole_of"]] = holes.get(outline["hole_of"], 0) + 1
    if not regions:
        return "No regions."
    x0 = min(region["bbox"][0] for region in regions)
    y0 = min(region["bbox"][1] for region in regions)
    x1 = max(region["bbox"][2] for region in regions)
    y1 = max(region["bbox"][3] for region in regions)
    drawing = max(1, (x1 - x0) * (y1 - y0))
    lines = ["Colours, by share of the opaque area: "
             + ", ".join(f"{color['hex']} {color['share'] * 100:.0f}%" for color in measured["colors"]) + "."]
    if measured["transparent"]:
        lines.append("Pixels outside every region are transparent.")
    for region in regions:
        bx0, by0, bx1, by1 = region["bbox"]
        notes = []
        if holes.get(region["id"]):
            notes.append(f"{holes[region['id']]} holes")
        if (bx1 - bx0) * (by1 - by0) >= 0.4 * drawing and holes.get(region["id"], 0) >= 3:
            notes.append("spans most of the drawing: connected lines of several objects")
        lines.append(f"{region['id']} {region['color']} region, bbox {bx0},{by0} to {bx1},{by1}, "
                     f"area {round(region['area'])}" + "".join(f"; {note}" for note in notes))
    return "\n".join(lines)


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


# ---------- Building a scene from named parts ----------

def clean_id(value, used, fallback):
    text = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "-_") else "-" for ch in str(value or ""))
    text = text.strip("-_")[:56]
    if not text or not text[0].isalpha():
        text = fallback
    candidate, number = text, 2
    while candidate in used:
        candidate, number = f"{text}-{number}", number + 1
    used.add(candidate)
    return candidate


def read_plan(plan, measured):
    """Map each region outline to a part name from the model's plan; returns (parts, notes).

    Holes are not parts; they follow their region. Regions the plan leaves out
    go to a part named "other". Unknown and repeated outline ids are ignored.
    """
    regions = [outline["id"] for outline in measured["outlines"] if not outline["hole_of"]]
    known = set(regions)
    entries = plan.get("parts") if isinstance(plan, dict) else None
    if not isinstance(entries, list):
        raise ValueError("The reply has no parts list.")
    used, owner, parts = set(), {}, []
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not isinstance(entry.get("outlines"), list):
            continue
        members = [value for value in entry["outlines"]
                   if isinstance(value, str) and value in known and value not in owner]
        if not members:
            continue
        name = clean_id(entry.get("id"), used, f"part-{number}")
        for value in members:
            owner[value] = name
        parts.append(name)
    if not owner:
        raise ValueError("The reply named none of the traced outlines.")
    notes = []
    missing = [value for value in regions if value not in owner]
    if missing:
        name = clean_id("other", used, "other")
        for value in missing:
            owner[value] = name
        parts.append(name)
        notes.append(f"{len(missing)} traced {'region was' if len(missing) == 1 else 'regions were'} "
                     f"not named, so {'it is' if len(missing) == 1 else 'they are'} in the part \"other\".")
    return parts, owner, notes


def transparent_inside(contour, alpha):
    """Whether a hole contains transparent pixels, so it must stay a hole."""
    height, width = alpha.shape
    mask = np.zeros((height, width), np.uint8)
    cv2.fillPoly(mask, [np.round(contour).astype(np.int32)], 1)
    return int(((alpha < 128) & (mask > 0)).sum()) >= MIN_AREA


SHAPE_NAMES = {"circle": "circle", "ellipse": "ellipse", "rect": "rect", "path": "shape"}


def automatic_plan(measured):
    """Name parts without a model: one part per colour, called fill-<hex>.

    Used when no AI connection is chosen. Colour is the one grouping code can
    be sure of; telling a hand from a tablet is what the AI connections add.
    """
    parts = {}
    for outline in measured["outlines"]:
        if not outline["hole_of"]:
            parts.setdefault(outline["color"], []).append(outline["id"])
    return {"parts": [{"id": "fill-" + color.lstrip("#"), "outlines": members} for color, members in parts.items()]}


def assemble(measured, plan, title=None, automatic=False):
    """Build a scene from the measured regions, grouped into the plan's named parts.

    With `automatic` (a plan from automatic_plan), shapes inside a part are
    named by their type (circle-1, shape-2), and a colour split into several
    groups by paint order is expected rather than worth a note.

    Regions are painted largest first, each without the holes that other
    regions fill, so neighbours overlap instead of leaving hairline seams.
    Holes that show the transparent background stay holes. Part groups are
    ordered so a region is always painted before the regions inside it.
    """
    width, height = measured["size"]
    parts, owner, notes = read_plan(plan, measured)
    outlines = {outline["id"]: outline for outline in measured["outlines"]}
    holes = {}
    for outline in measured["outlines"]:
        if outline["hole_of"]:
            holes.setdefault(outline["hole_of"], []).append(outline)
    regions = [outline for outline in measured["outlines"] if not outline["hole_of"]]

    nodes = {}
    covered = {}  # region id -> holes painted over by later regions
    for region in regions:
        kept = [hole for hole in holes.get(region["id"], []) if transparent_inside(hole["contour"], measured["alpha"])]
        covered[region["id"]] = [hole for hole in holes.get(region["id"], []) if hole not in kept]
        shape = None if kept else shape_of(region["contour"])
        style = {"fill": region["color"]}
        if shape:
            geometry, rotate = shape
            node = {"style": style, "geometry": geometry}
            if rotate:
                node["rotate"] = rotate
        else:
            data = " ".join([fit_closed(region["contour"]), *(fit_closed(hole["contour"]) for hole in kept)])
            if kept:
                style["fill-rule"] = "evenodd"
            node = {"style": style, "geometry": {"type": "path", "d": data}}
        nodes[region["id"]] = node

    # Region B must follow region A when B lies inside a hole A paints over.
    after = {region["id"]: set() for region in regions}
    for region in regions:
        for hole in covered[region["id"]]:
            x0, y0, x1, y1 = hole["bbox"]
            polygon = hole["contour"].astype(np.float32).reshape(-1, 1, 2)
            for other in regions:
                bx0, by0, bx1, by1 = other["bbox"]
                if other is region or bx0 < x0 - 1 or by0 < y0 - 1 or bx1 > x1 + 1 or by1 > y1 + 1:
                    continue
                inside = cv2.pointPolygonTest(polygon, tuple(float(v) for v in other["contour"].mean(axis=0)), False)
                if inside >= 0:
                    after[region["id"]].add(other["id"])

    def topological(items, edges, priority):
        """Kahn's algorithm, preferring higher priority; None if there is a cycle."""
        incoming = {item: 0 for item in items}
        for item in items:
            for target in edges[item]:
                incoming[target] += 1
        ready = sorted((item for item in items if not incoming[item]), key=priority)
        ordered = []
        while ready:
            item = ready.pop(0)
            ordered.append(item)
            for target in edges[item]:
                incoming[target] -= 1
                if not incoming[target]:
                    ready.append(target)
            ready.sort(key=priority)
        return ordered if len(ordered) == len(items) else None

    area = {region["id"]: region["area"] for region in regions}
    part_edges = {part: set() for part in parts}
    for source, targets in after.items():
        for target in targets:
            if owner[source] != owner[target]:
                part_edges[owner[source]].add(owner[target])
    largest = {part: max(area[key] for key in owner if owner[key] == part) for part in parts}
    part_order = topological(parts, part_edges, lambda part: -largest[part])
    if part_order:
        sequence = [(part, sorted((key for key in owner if owner[key] == part), key=lambda key: -area[key]))
                    for part in part_order]
        # Within a part, containment still decides the order.
        sequence = [(part, topological(members, {key: after[key] & set(members) for key in members},
                                       lambda key: -area[key])) for part, members in sequence]
    else:
        # Parts nest inside each other both ways; split them into consecutive runs.
        ordered = topological([region["id"] for region in regions], after, lambda key: -area[key])
        sequence = []
        for key in ordered:
            if sequence and sequence[-1][0] == owner[key]:
                sequence[-1][1].append(key)
            else:
                sequence.append((owner[key], [key]))
        if not automatic:
            notes.append("Some parts overlap each other in both directions, so they are split into several groups.")

    used = set()
    counts = {}
    layers = []

    def child_name(name, number, node):
        if not automatic:
            return clean_id(f"{name}-{number}", used, "shape")
        kind = SHAPE_NAMES[node["geometry"]["type"]]
        counts[kind] = counts.get(kind, 0) + 1
        return clean_id(f"{kind}-{counts[kind]}", used, "shape")

    for part, members in sequence:
        name = clean_id(part, used, "part")
        if len(members) == 1:
            layers.append({"id": name, **nodes[members[0]]})
            continue
        children = [{"id": child_name(name, number, nodes[key]), **nodes[key]}
                    for number, key in enumerate(members, 1)]
        layers.append({"id": name, "children": children})
    scene = {"version": 1, "width": width, "height": height, "layers": layers}
    if isinstance(title, str) and title.strip():
        scene["title"] = title.strip()[:200]
    return scene, notes


def plan_text(plan):
    return json.dumps(plan, separators=(",", ":"))
