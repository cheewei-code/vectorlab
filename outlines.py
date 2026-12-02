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

# Geometry 2 (opt-in per connection with "geometry": 2).
SOLID_RANGE = 3         # Largest channel spread within a 3x3 patch that still counts as one solid colour.
SOLID_JOIN = 4          # Solid colours this close (per channel) are one colour: encoder noise, not design.
MIN_PATCH = 100         # Solid pixels of one colour connected in a patch this large are design, not grain.
COHERENT = 0.5          # Share of a colour's solid pixels that must lie in such patches.
MIN_LINE_PIXELS = 12    # Fewest off-palette pixels that can be a line drawn inside a colour.
LINE_SURROUND = 0.85    # Share of such a line's neighbours that must be one colour.
MAX_LINE_WIDTH = 3.0    # Widest such a line can be on average (area / length), in source pixels.
SOLID_SHARE = 0.5       # Below this share of solid opaque pixels the image is not flat; use the histogram palette.
MIN_SOLID = 100         # Fewest solid source pixels that make a colour.
MIN_SOLID_SHARE = 0.00002  # ...or this share of the opaque area, whichever is larger.
MAX_SOLID_COLORS = 32
MAX_BAR = 6.0           # Thickest region, in source pixels, drawn as a stroked line.
BAR_RATIO = 4           # A bar is at least this many times longer than thick.
BAR_TAPER = 0.5         # Most a bar's sides may converge over its length, in source pixels.
OUTLINE_SHARE = 0.97    # Share of a band around a shape that must be its outline colour or hidden.
PILL = 0.8              # Corner radii this share of the short half side or more are tried as fully round.
UNDERLAP = 1.5          # Source pixels each region extends under the regions painted after it.
SECTOR_CORNER = 3.0     # A slice's computed corners must lie this close to the traced ones.
SECTOR_SNAP = 3.0       # Slices whose centres are this close belong to one chart.
SECTOR_RADIUS = 2.5     # Radii of one chart this close are one radius.
SECTOR_LINE = 1.5       # Cuts of one chart this close (and within a degree) are one line.

# Tidy lines (geometry 2 with tidy on): near-straight edges become exact lines.
TIDY_MIN_LINE = 12      # Shortest straight stretch tested, in source pixels.
TIDY_LONG = 30          # Straight stretches this long are lines even between two curves.
TIDY_RMS = 0.3          # Largest RMS distance from the line: tracing noise, not shape.
TIDY_DEVIATION = 1.0    # Largest single distance from the line.
TIDY_SAGITTA = 0.25     # Largest bow of a fitted parabola: a curve bows, noise does not.
TIDY_PARALLEL = 1.5     # Lines of one region within this many degrees are made parallel.
TIDY_AXIS = 1.0         # Directions within this many degrees of horizontal or vertical are snapped.
TIDY_SNAP_DEVIATION = 1.25  # A snapped line must stay this close to its traced points.
TIDY_JOIN = 3.0         # Lines whose ends are this close meet at their exact intersection.
TIDY_TURN = 1.5         # Most a straight stretch may turn end to end, in degrees: more is a gentle arc.
TIDY_FILLET = 20        # Curves this short between two unjoined lines are one rounded corner.
TIDY_STRAIGHT = 2.0     # Degrees within which a fitted curve piece is written as a line.
TIDY_SMOOTHING = 2.0    # Gaussian sigma, in source pixels, for curves between lines.
TIDY_FIT_ERROR = 0.75   # Largest distance from a curve between lines to its smoothed points.
TIDY_END = 0.35         # A line end whose points stray this far from the line is curving away; it is trimmed.
ROUND_FIT = 0.75        # A rounded corner becomes an exact circular arc when one fits within this...
ROUND_MARKED = 1.5      # ...or within this in a part the model says has designed round corners.
ROUND_SHARE = 1.3       # Radii of one marked outline within this ratio of each other share one radius.
HIDDEN_MIN_POINTS = 40  # Fewest visible outline points that can show a partly covered shape.
HIDDEN_MIN_VISIBLE = 0.25  # Least share of a partly covered outline that must be visible.
HIDDEN_SLACK = 4        # Source pixels a whole shape may miss, or add where nothing hides it.
HIDDEN_TOLERANCE = 2.0  # Fit tolerance for a region covered nearly all round, such as a fill under its outline.
HIDDEN_SIZE = 1.5       # Largest whole shape, as a multiple of its region's longest side.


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


def solid_palette(rgba, opaque, count):
    """Geometry 2: every colour that fills a solid patch, however small or close to another.

    A pixel is solid when its 3x3 neighbourhood is opaque and one colour
    within SOLID_RANGE. Antialiasing and blends never form such patches, so
    small flat details (a neck shadow, 0.03% of the picture) and light colours
    a few levels apart (two greys of a shelf) become their own colours instead
    of folding into a neighbour. Returns None for noisy or shaded images, where
    few pixels are solid; the histogram palette handles those.
    """
    rgb = rgba[:, :, :3]
    kernel = np.ones((3, 3), np.uint8)
    spread = np.zeros(opaque.shape, np.int16)
    for channel in range(3):
        values = np.ascontiguousarray(rgb[:, :, channel])
        spread = np.maximum(spread, cv2.dilate(values, kernel).astype(np.int16) - cv2.erode(values, kernel))
    full = rgba[:, :, 3] >= 250
    solid = full & (cv2.erode(full.astype(np.uint8), kernel) > 0) & (spread <= SOLID_RANGE)
    if solid.sum() < SOLID_SHARE * count:
        return None
    pixels = rgb[solid].astype(np.int32)
    keys = (pixels[:, 0] << 16) | (pixels[:, 1] << 8) | pixels[:, 2]
    values, counts = np.unique(keys, return_counts=True)
    exact = np.stack([(values >> 16) & 255, (values >> 8) & 255, values & 255], 1).astype(np.float32)
    minimum = max(MIN_SOLID, MIN_SOLID_SHARE * count)
    taken = np.zeros(len(values), bool)
    cluster = np.full(len(values), -1, np.int32)
    candidates = []
    for index in np.argsort(-counts):
        if counts[index] < minimum / 4 or len(candidates) >= 4 * MAX_SOLID_COLORS:
            break
        if taken[index]:
            continue
        near = ~taken & (np.abs(exact - exact[index]).max(1) <= SOLID_JOIN)
        taken |= near
        cluster[near] = len(candidates)
        weights = counts[near].astype(np.float64)
        candidates.append((weights.sum(), (exact[near] * weights[:, None]).sum(0) / weights.sum()))
    # A design colour fills coherent patches; grain and shading only form scattered specks.
    member = np.full(opaque.shape, -1, np.int32)
    member[solid] = cluster[np.searchsorted(values, keys)]
    chosen = []
    for number, (total, color) in enumerate(candidates):
        if total < minimum:
            continue
        found, _, stats, _ = cv2.connectedComponentsWithStats((member == number).astype(np.uint8), connectivity=8)
        areas = stats[1:, cv2.CC_STAT_AREA]
        coherent = areas[areas >= MIN_PATCH].sum()
        if coherent >= minimum and coherent >= COHERENT * total:
            chosen.append((total, color))
        if len(chosen) >= MAX_SOLID_COLORS:
            break
    if not chosen:
        return None
    return np.array([color for _, color in sorted(chosen, key=lambda item: -item[0])], np.float32)


def palette_v2(rgba, pixels, count, opaque):
    """Geometry 2 palette: solid colours, plus histogram colours only thin features use.

    Thin lines can be a colour that never forms a solid patch (a slanted
    three-pixel chair leg); the histogram palette still finds those, and any
    of its colours that is clearly none of the solid colours (over
    CLEAR_COLOR away) is added unless it is an antialiasing band.
    """
    solid = solid_palette(rgba, opaque, count)
    if solid is None:
        return palette(pixels, count, opaque)
    extra = [color for color in palette(pixels, count, opaque)[0]
             if np.abs(solid - color).max(1).min() > CLEAR_COLOR]
    colors = np.concatenate([solid, np.array(extra, np.float32).reshape(-1, 3)])
    nearest = nearest_color(pixels, colors)
    if extra:
        bands = antialiasing_bands(colors, nearest, opaque)
        bands[:len(solid)] = False
        colors = colors[~bands]
        nearest = nearest_color(pixels, colors)
    shares = np.bincount(nearest, minlength=len(colors)) / count
    return colors, shares


def interior_lines(rgba, colors):
    """Geometry 2: thin lines drawn inside one colour, as [(colour, source mask)].

    A crease drawn across a hand is a line a pixel wide, so it never forms a
    solid patch and its antialiased pixels match no palette colour; without
    this it folds into the hand and disappears. Such a line is a thin, long
    group of off-palette pixels almost entirely surrounded by one colour.
    Off-palette pixels along the edge between two colours are blends: they
    touch both colours, so they fail the surround test.
    """
    rgb = rgba[:, :, :3].astype(np.float32)
    opaque = rgba[:, :, 3] >= 250
    distance = np.full(opaque.shape, np.inf, np.float32)
    nearest = np.zeros(opaque.shape, np.int16)
    for index, color in enumerate(colors):
        gap = np.abs(rgb - color).max(-1)
        closer = gap < distance
        distance[closer], nearest[closer] = gap[closer], index
    candidate = (opaque & (distance > SAME_COLOR)).astype(np.uint8)
    found, components, stats, _ = cv2.connectedComponentsWithStats(candidate, connectivity=8)
    ring_kernel = np.ones((3, 3), np.uint8)
    lines = []
    for number in range(1, found):
        x, y, w, h, area = stats[number]
        if area < MIN_LINE_PIXELS:
            continue
        x0, y0, x1, y1 = max(0, x - 2), max(0, y - 2), x + w + 2, y + h + 2
        own = (components[y0:y1, x0:x1] == number).astype(np.uint8)
        ring = (cv2.dilate(own, ring_kernel) > 0) & (own == 0)
        around = np.where(opaque[y0:y1, x0:x1], nearest[y0:y1, x0:x1], -1)[ring]
        values, counts = np.unique(around, return_counts=True)
        surround = values[np.argmax(counts)]
        if surround < 0 or counts.max() < LINE_SURROUND * counts.sum():
            continue
        (_, _), (side_a, side_b), _ = cv2.minAreaRect(np.argwhere(own)[:, ::-1].astype(np.float32))
        if max(side_a, side_b) < MIN_LINE or area / max(side_a, side_b) > MAX_LINE_WIDTH:
            continue
        # Where the line runs into the edge of its colour it blends with the
        # next colour; those pixels belong to that edge, not to the line.
        other = (opaque[y0:y1, x0:x1] & (candidate[y0:y1, x0:x1] == 0)
                 & (nearest[y0:y1, x0:x1] != surround)).astype(np.uint8)
        keep = (own > 0) & (cv2.dilate(other, ring_kernel) == 0)
        if keep.sum() < MIN_LINE_PIXELS:
            continue
        color = np.median(rgb[y0:y1, x0:x1][keep], axis=0)
        mask = np.zeros(opaque.shape, bool)
        mask[y0:y1, x0:x1] = keep
        lines.append((color, mask, int(surround)))
    # Lines drawn inside one colour in similar colours are one kind of line (creases of a hand).
    for number, (color, mask, surround) in enumerate(lines):
        alike = [other for other in lines if other[2] == surround and np.abs(other[0] - color).max() <= 2 * SAME_COLOR]
        weights = np.array([other[1].sum() for other in alike], np.float64)
        lines[number] = ((np.array([other[0] for other in alike]) * weights[:, None]).sum(0) / weights.sum(), mask, surround)
    return [(color, mask) for color, mask, _ in lines]


def nearest_color(pixels, colors):
    """Index of the nearest palette colour for each pixel, in chunks to bound memory."""
    result = np.empty(len(pixels), np.int64)
    for start in range(0, len(pixels), 1_000_000):
        chunk = pixels[start:start + 1_000_000]
        result[start:start + len(chunk)] = np.argmin(((chunk[:, None, :] - colors[None, :, :]) ** 2).sum(-1), axis=1)
    return result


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


def merge_slivers(labels, colors, factor):
    """Geometry 2: give antialiasing slivers and specks to the colours around them.

    With many close colours (a grey ramp, a brown between skin and hair), the
    blend across an edge passes through a third palette colour and labels as
    a sliver of it, at most a source pixel wide. Such slivers are too small to
    trace, and dropping them leaves an empty seam that no region owns. A thin
    component whose colour lies on the blend between its two neighbours, and
    any component under MIN_AREA, is relabelled with the nearest other colour.
    Thin components that are no blend of their neighbours are real lines and stay.
    """
    core_kernel = np.ones((factor + 1, factor + 1), np.uint8)
    ring_kernel = np.ones((3, 3), np.uint8)
    merge = np.zeros(labels.shape, bool)
    for index, color in enumerate(colors):
        mask = (labels == index).astype(np.uint8)
        if not mask.any():
            continue
        found, components, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        has_core = np.zeros(found, bool)
        has_core[np.unique(components[cv2.erode(mask, core_kernel) > 0])] = True
        small = stats[:, cv2.CC_STAT_AREA] < MIN_AREA * factor * factor
        for number in np.flatnonzero(~has_core | small):
            if number == 0:
                continue
            x, y, w, h = stats[number, :4]
            x0, y0 = max(0, x - 1), max(0, y - 1)
            x1, y1 = min(labels.shape[1], x + w + 1), min(labels.shape[0], y + h + 1)
            own = components[y0:y1, x0:x1] == number
            if not small[number]:
                ring = cv2.dilate(own.astype(np.uint8), ring_kernel).astype(bool) & ~own
                around = labels[y0:y1, x0:x1][ring]
                silhouette = bool((around < 0).any())
                around = around[around >= 0]
                values, counts = np.unique(around, return_counts=True)
                if len(values) == 1 and silhouette:
                    # The antialiased rim of a colour against transparency.
                    if np.abs(color - colors[values[0]]).max() <= SAME_COLOR:
                        merge[y0:y1, x0:x1] |= own
                    continue
                if len(values) < 2:
                    continue  # A line inside one colour: real line work.
                first, second = values[np.argsort(-counts)[:2]]
                a, b = colors[first], colors[second]
                span = a - b
                t = float(np.clip((color - b) @ span / max(float(span @ span), 1e-6), 0, 1))
                if not (0.05 < t < 0.95 and np.abs(color - (b + t * span)).max() <= SAME_COLOR):
                    continue
            merge[y0:y1, x0:x1] |= own
    if merge.any():
        keep = (labels >= 0) & ~merge
        _, nearest = cv2.distanceTransformWithLabels((~keep).astype(np.uint8), cv2.DIST_L2, 3,
                                                     labelType=cv2.DIST_LABEL_PIXEL)
        source = labels[keep]  # DIST_LABEL_PIXEL numbers zero pixels in row-major order from 1.
        labels[merge] = source[nearest[merge] - 1]
    return labels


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


def fit_run(points, start, end, depth=0, tolerance=FIT_ERROR):
    """Fit an open run of points with cubic Beziers within FIT_ERROR; returns control point arrays."""
    if len(points) < 3:
        length = np.linalg.norm(points[-1] - points[0])
        return [np.array([points[0], points[0] + start * length / 3, points[-1] + end * length / 3, points[-1]])]
    steps = np.linalg.norm(np.diff(points, axis=0), axis=1)
    parameters = np.concatenate([[0], np.cumsum(steps)]) / max(steps.sum(), 1e-9)
    for _ in range(6):
        control = fit_bezier(points, start, end, parameters)
        errors = np.linalg.norm(bezier(control, parameters) - points, axis=1)
        if errors.max() <= tolerance:
            return [control]
        parameters = reparameterize(points, control, parameters)
    split = int(np.argmax(errors[1:-1])) + 1 if depth < 40 else len(points) // 2
    split = min(max(split, 1), len(points) - 2)
    middle = unit(points[split - 1] - points[split + 1])
    return (fit_run(points[:split + 1], start, middle, depth + 1, tolerance)
            + fit_run(points[split:], -middle, end, depth + 1, tolerance))


def fit_closed(points, smoothing=SMOOTHING, tolerance=FIT_ERROR):
    """Smooth closed path data through a traced contour.

    Sharp corners stay sharp, straight stretches become exact lines, and the
    curves between them are cubic Beziers that leave the lines tangentially.
    """
    points = resample(points, SPACING)
    found = corners(smooth(points, 0.5 / SPACING, True))
    smoothed = smooth(points, smoothing / SPACING, True)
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
        run = smoothed[indices] if not sharp else smooth(points[indices], smoothing / SPACING, False)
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
                    pieces.extend(("C", control) for control in fit_run(run[cursor:line_start + 1], tangent, -direction, tolerance=tolerance))
            pieces.append(("L", run[line_end]))
            cursor, tangent = line_end, direction
        if cursor < len(run) - 1:
            if len(run) - 1 - cursor < 3:
                pieces.append(("L", run[-1]))
            else:
                pieces.extend(("C", control) for control in fit_run(run[cursor:], tangent, end, tolerance=tolerance))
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


def line_fit(points):
    """(centre, direction, rms, max deviation, sagitta) of the least-squares line through points.

    The sagitta is how far a parabola fitted across the run bows away from
    the line at its middle: noise averages out of it, a real curve does not.
    Closed-form (2x2 eigenvector, 3x3 normal equations) because tidy_lines
    calls it for many windows.
    """
    centre = points.mean(axis=0)
    dx, dy = points[:, 0] - centre[0], points[:, 1] - centre[1]
    angle = 0.5 * math.atan2(2 * float((dx * dy).mean()), float((dx * dx).mean() - (dy * dy).mean()))
    direction = np.array([math.cos(angle), math.sin(angle)])
    along = dx * direction[0] + dy * direction[1]
    across = dy * direction[0] - dx * direction[1]
    rms = math.sqrt(float((across * across).mean()))
    deviation = float(np.abs(across).max())
    sagitta = 0.0
    if len(points) >= 5:
        u = along / max(float(np.abs(along).max()), 1e-6)
        u2 = u * u
        moments = np.array([[len(u), u.sum(), u2.sum()], [u.sum(), u2.sum(), (u2 * u).sum()],
                            [u2.sum(), (u2 * u).sum(), (u2 * u2).sum()]])
        try:
            sagitta = abs(float(np.linalg.solve(moments, [across.sum(), (across * u).sum(), (across * u2).sum()])[2]))
        except np.linalg.LinAlgError:
            sagitta = 0.0
    return centre, direction, rms, deviation, sagitta


def is_line(points):
    """Whether a run is a straight edge with tracing noise, not a gentle curve."""
    _, _, rms, deviation, sagitta = line_fit(points)
    return rms <= TIDY_RMS and deviation <= TIDY_DEVIATION and sagitta <= TIDY_SAGITTA


def window_lines(points, size):
    """is_line for every window points[s:s + size] at once (vectorised; same tests as line_fit)."""
    count = len(points) - size + 1
    if count <= 0:
        return np.zeros(0, bool)
    windows = np.lib.stride_tricks.sliding_window_view(points, size, axis=0).transpose(0, 2, 1)
    offset = windows - windows.mean(axis=1, keepdims=True)
    dx, dy = offset[:, :, 0], offset[:, :, 1]
    angle = 0.5 * np.arctan2(2 * (dx * dy).mean(1), (dx * dx).mean(1) - (dy * dy).mean(1))
    cos, sin = np.cos(angle)[:, None], np.sin(angle)[:, None]
    along, across = dx * cos + dy * sin, dy * cos - dx * sin
    rms = np.sqrt((across * across).mean(1))
    deviation = np.abs(across).max(1)
    u = along / np.maximum(np.abs(along).max(1, keepdims=True), 1e-6)
    u2 = u * u
    moments = np.stack([np.stack([np.full(count, float(size)), u.sum(1), u2.sum(1)], -1),
                        np.stack([u.sum(1), u2.sum(1), (u2 * u).sum(1)], -1),
                        np.stack([u2.sum(1), (u2 * u).sum(1), (u2 * u2).sum(1)], -1)], 1)
    target = np.stack([across.sum(1), (across * u).sum(1), (across * u2).sum(1)], -1)[:, :, None]
    with np.errstate(all="ignore"):
        sagitta = np.abs(np.linalg.solve(moments + np.eye(3) * 1e-9, target)[:, 2, 0])
    return (rms <= TIDY_RMS) & (deviation <= TIDY_DEVIATION) & (sagitta <= TIDY_SAGITTA)


def turn(points):
    """Degrees a run turns end to end if it is part of an arc: 8 x sagitta / length.

    The sagitta of a fitted parabola alone lets long chords of a gentle arc
    pass as lines, and a chain of such chords turns a smooth curve into a
    polygon. Total turning is what the eye sees at the joins.
    """
    *_, sagitta = line_fit(points)
    length = max(float(np.linalg.norm(points[-1] - points[0])), 1e-6)
    return math.degrees(8 * sagitta / length)


def trim_line(points, start, end, minimum):
    """(start, end) of a straight run with its curving ends removed and its turn within TIDY_TURN.

    Lines grow while they stay within TIDY_DEVIATION, so they run a little
    way into a rounded corner; joined at their intersection, that corner
    would turn sharp. Each end is trimmed while its last pixel strays more
    than TIDY_END from the line, then the run is shortened until it turns no
    more than TIDY_TURN (a chord of a gentle arc never gets that far).
    """
    tail = max(2, int(1 / SPACING))
    for _ in range(int(6 / SPACING)):
        if end - start < minimum:
            return start, end
        centre, direction, *_ = line_fit(points[start:end + 1])
        normal = np.array([-direction[1], direction[0]])
        head = float(np.abs((points[start:start + tail] - centre) @ normal).mean())
        foot = float(np.abs((points[end - tail + 1:end + 1] - centre) @ normal).mean())
        if max(head, foot) <= TIDY_END:
            break
        if head >= foot:
            start += 1
        else:
            end -= 1
    if turn(points[start:end + 1]) <= TIDY_TURN:
        return start, end
    good, bad = start, end
    while bad - good > 1:
        middle = (good + bad) // 2
        if middle - start < minimum or turn(points[start:middle + 1]) <= TIDY_TURN:
            good = middle
        else:
            bad = middle
    return start, good


def tidy_lines(points, found):
    """Straight edges of a closed contour: [{"start", "end", "centre", "direction"}], indices into points.

    Greedy: a line starts where TIDY_MIN_LINE pixels are straight and grows
    while the run stays straight. A line is kept when it is TIDY_LONG pixels
    or more, or when it ends at a corner; shorter straight pieces between two
    curves are usually chords of a gentle arc, which must stay a curve.
    """
    count = len(points)
    minimum, long = int(TIDY_MIN_LINE / SPACING), int(TIDY_LONG / SPACING)
    near = int(2 / SPACING)
    if count < minimum + 2:
        return []

    def at_corner(index):
        return any(min(abs(index - corner), count - abs(index - corner)) <= near for corner in found)

    straight = window_lines(points, minimum + 1)
    lines = []
    start = 0
    while start + minimum < count:
        if not straight[start]:
            start += 1
            continue
        good, step = start + minimum, minimum
        while good + step < count and is_line(points[start:good + step + 1]):
            good, step = good + step, step * 2
        bad = min(good + step, count)
        while bad - good > 1:
            middle = (good + bad) // 2
            if is_line(points[start:middle + 1]):
                good = middle
            else:
                bad = middle
        start, good = trim_line(points, start, good, minimum)
        if good - start >= minimum and (good - start >= long or at_corner(start) or at_corner(good)):
            centre, direction, *_ = line_fit(points[start:good + 1])
            lines.append({"start": start, "end": good, "centre": centre, "direction": direction})
            start = good + 1
        else:
            # Too short and between curves; a later start would end in the same place.
            start += max(1, (good - start) // 2)
    return lines


def snap_lines(lines, points):
    """Make near-horizontal and near-vertical lines exact, and near-parallel lines parallel.

    A snapped direction is kept only while the line still lies within
    TIDY_DEVIATION of its traced points, so snapping never moves a visible edge
    further than the tracing noise.
    """
    def angle(direction):
        return math.degrees(math.atan2(direction[1], direction[0])) % 180

    def fits(line, direction):
        run = points[line["start"]:line["end"] + 1]
        normal = np.array([-direction[1], direction[0]])
        with np.errstate(all="ignore"):
            centre = run.mean(axis=0)
            return np.abs((run - centre) @ normal).max() <= TIDY_SNAP_DEVIATION, centre

    def apply(line, degrees):
        direction = np.array([math.cos(math.radians(degrees)), math.sin(math.radians(degrees))])
        if line["direction"] @ direction < 0:
            direction = -direction
        ok, centre = fits(line, direction)
        if ok:
            line["direction"], line["centre"] = direction, centre
        return ok

    lengths = [line["end"] - line["start"] for line in lines]
    # Parallel groups first: length-weighted mean direction of lines within TIDY_PARALLEL degrees.
    order = sorted(range(len(lines)), key=lambda index: -lengths[index])
    grouped = set()
    for first in order:
        if first in grouped:
            continue
        base = angle(lines[first]["direction"])
        members = [index for index in order if index not in grouped
                   and min(abs(angle(lines[index]["direction"]) - base),
                           180 - abs(angle(lines[index]["direction"]) - base)) <= TIDY_PARALLEL]
        grouped.update(members)
        unwrapped = [base + ((angle(lines[index]["direction"]) - base + 90) % 180 - 90) for index in members]
        mean = sum(value * lengths[index] for value, index in zip(unwrapped, members)) / max(
            sum(lengths[index] for index in members), 1)
        for axis in (0, 90, 180):
            if abs(mean - axis) <= TIDY_AXIS:
                mean = axis
        for index in members:
            if len(members) > 1 or mean in (0, 90, 180):
                apply(lines[index], mean)


def fillet(run, start, end):
    """One cubic for a rounded corner between two lines, or None when one does not fit.

    start and end are the unit tangents leaving run[0] and arriving at run[-1].
    The handles are capped at the point where the two lines would meet, so
    the curve never bulges past the corner and hooks back onto a line; a
    free least-squares fit of a short corner often does.
    """
    first, last = run[0], run[-1]
    cross = start[0] * end[1] - start[1] * end[0]
    if abs(cross) < 1e-3:
        return None
    delta = last - first
    reach = (delta[0] * end[1] - delta[1] * end[0]) / cross   # first + reach * start = corner
    back = (start[0] * delta[1] - start[1] * delta[0]) / cross  # last - back * end = corner
    if reach <= 0 or back <= 0:
        return None
    steps = np.linalg.norm(np.diff(run, axis=0), axis=1)
    parameters = np.concatenate([[0], np.cumsum(steps)]) / max(steps.sum(), 1e-9)
    control = None
    for _ in range(4):
        control = fit_bezier(run, start, -end, parameters)
        first_handle = float(np.clip((control[1] - first) @ start, 0.05 * reach, reach))
        last_handle = float(np.clip((last - control[2]) @ end, 0.05 * back, back))
        control = np.array([first, first + start * first_handle, last - end * last_handle, last])
        parameters = reparameterize(run, control, parameters)
    errors = np.linalg.norm(bezier(control, parameters) - run, axis=1)
    return control if errors.max() <= 1.5 * FIT_ERROR else None


class RoundCorner:
    """The circular arcs tangent to two lines that could draw the rounded corner between them.

    The lines are fixed (point, unit direction along the outline); only the
    radius is free, so the arc always leaves one line and joins the other
    tangentially. `limits` caps how far the arc may eat into each line, so
    two arcs on one line never cross. Errors are measured against the traced
    points between the lines (`gap`, a mask of run) and any line ends the
    arc replaces, with 1 px to spare.
    """

    def __init__(self, run, gap, first, incoming, last, outgoing, limits):
        cross = incoming[0] * outgoing[1] - incoming[1] * outgoing[0]
        self.ok = abs(cross) >= math.sin(math.radians(8)) and incoming @ outgoing > -0.95
        if not self.ok:
            return
        delta = last - first
        reach = (delta[0] * outgoing[1] - delta[1] * outgoing[0]) / cross
        back = (incoming[0] * delta[1] - incoming[1] * delta[0]) / cross
        self.ok = reach > -0.5 and back > -0.5
        self.corner = first + incoming * reach
        self.incoming, self.outgoing, self.run, self.gap = incoming, outgoing, run, gap
        half = math.atan2(abs(cross), float(incoming @ outgoing)) / 2
        self.tan, self.cos = math.tan(half), math.cos(half)
        self.inward = unit(outgoing - incoming)
        self.sweep = int(cross > 0)
        self.most = min(reach + limits[0], back + limits[1])   # largest tangent length
        self.ok = self.ok and self.most > 0.5

    def errors(self, radius):
        """Largest distance from the traced points to the line-arc-line path, for each radius."""
        radius = np.atleast_1d(radius)[:, None]
        tangent = radius * self.tan
        centre = self.corner + self.inward * (radius / self.cos)[..., None]
        offset = self.run[None] - self.corner
        before, after = offset @ self.incoming, offset @ self.outgoing
        on_arc = np.abs(np.linalg.norm(self.run[None] - centre, axis=-1) - radius)
        on_in = np.abs(offset[..., 0] * self.incoming[1] - offset[..., 1] * self.incoming[0])
        on_out = np.abs(offset[..., 0] * self.outgoing[1] - offset[..., 1] * self.outgoing[0])
        distance = np.where(before <= -tangent, on_in, np.where(after >= tangent, on_out, on_arc))
        # Only the stretch the arc replaces counts; the lines' own noise beyond it is not the arc's.
        distance[((before < -tangent - 1) | (after > tangent + 1)) & ~self.gap] = 0
        return distance.max(axis=1)

    def best(self):
        """(radius, error) of the arc that fits best: a coarse scan, then a finer one around it."""
        top = self.most / self.tan
        radii = np.linspace(0.25, top, 48)
        errors = self.errors(radii)
        found = int(errors.argmin())
        fine = np.linspace(radii[max(found - 1, 0)], radii[min(found + 1, len(radii) - 1)], 25)
        errors = self.errors(fine)
        return float(fine[errors.argmin()]), float(errors.min())

    def fits(self, radius):
        return radius * self.tan <= self.most

    def ends(self, radius):
        """The arc's two tangent points: where it leaves the first line and joins the second."""
        tangent = radius * self.tan
        return self.corner - self.incoming * tangent, self.corner + self.outgoing * tangent


def round_corners(candidates, marked):
    """Radius for each candidate corner of one outline that becomes an exact arc (None to keep the curve).

    A corner the trace already follows within ROUND_FIT is an arc anywhere.
    In an outline the model marked as designed with round corners, corners
    within ROUND_MARKED are arcs too, and radii within ROUND_SHARE of each
    other become their median, the way a designer sets one corner radius.
    """
    fitted = [candidate.best() if candidate else None for candidate in candidates]
    limit = ROUND_MARKED if marked else ROUND_FIT
    radii = [found[0] if found and found[1] <= limit else None for found in fitted]
    if not marked:
        return radii
    ordered = sorted((radius, number) for number, radius in enumerate(radii) if radius is not None)
    groups = []
    for radius, number in ordered:
        if groups and radius <= groups[-1][0][0] * ROUND_SHARE:
            groups[-1].append((radius, number))
        else:
            groups.append([(radius, number)])
    for group in groups:
        shared = float(np.median([radius for radius, _ in group]))
        for _, number in group:
            if candidates[number].fits(shared) and candidates[number].errors(shared)[0] <= ROUND_MARKED:
                radii[number] = shared
    return radii


def half_arc(run, between, origin, direction, target, limit):
    """(radius, error, tangent point, sweep) of the arc leaving a line tangentially and ending at a corner.

    For a rounded corner that runs from a line into a sharp point (where a
    strip tapers, or two shapes meet), not into another line. The tangent
    point slides along the line (back by up to `limit`); the arc through it
    and `target` is then fixed. Errors count as in RoundCorner. None when no
    such arc turns under 170 degrees.
    """
    normal = np.array([-direction[1], direction[0]])
    if (target - origin) @ normal < 0:
        normal = -normal
    ahead = float((target - origin) @ direction)
    slides = np.linspace(-limit, ahead - 0.25, 64)
    if len(slides) == 0 or slides[-1] <= slides[0]:
        return None
    tangent = origin + slides[:, None] * direction
    chord = target - tangent
    height = chord @ normal
    along = chord @ direction
    good = (height > 0.25) & (2 * np.arctan2(height, along) <= math.radians(170))
    if not good.any():
        return None
    radius = (chord * chord).sum(axis=1) / (2 * np.maximum(height, 1e-9))
    centre = tangent + radius[:, None] * normal
    offset = run[None] - tangent[:, None]
    forward = offset @ direction
    distance = np.where(forward < 0, np.abs(offset @ normal),
                        np.abs(np.linalg.norm(run[None] - centre[:, None], axis=-1) - radius[:, None]))
    distance[(forward < -1) & ~between] = 0
    errors = np.where(good, distance.max(axis=1), np.inf)
    best = int(errors.argmin())
    sweep = int(direction[0] * normal[1] - direction[1] * normal[0] > 0)
    return float(radius[best]), float(errors[best]), tangent[best], sweep


def gap_cuts(indices, found):
    """Where fit_closed_tidy splits the curve between two lines: at sharp corners, unless it is short."""
    if len(indices) <= TIDY_FILLET / SPACING:
        return [0, len(indices) - 1]
    return [0, *[position for position, index in enumerate(indices[1:-1], 1) if index in found], len(indices) - 1]


def round_arcs(raw, lines, found, marked):
    """{line number: {"whole" or "first"/"last": (radius, sweep)}}: rounded corners drawn as exact arcs.

    "whole" is one arc from a line to the next (RoundCorner), for the curve
    between two unjoined lines with no sharp corner inside it, the same curve
    fit_closed_tidy would otherwise draw as one fillet. Otherwise "first" and
    "last" are arcs from a line to the sharp corner nearest it (half_arc).
    Moves the line ends to the arcs' tangent points.
    """
    with np.errstate(all="ignore"):  # NumPy on macOS can warn spuriously inside matmul.
        return _round_arcs(raw, lines, found, marked)


def _round_arcs(raw, lines, found, marked):
    count, margin = len(raw), int(4 / SPACING)
    limit = ROUND_MARKED if marked else ROUND_FIT
    candidates, halves = [], {}
    for number, line in enumerate(lines):
        following = lines[(number + 1) % len(lines)]
        candidates.append(None)
        gap = (following["start"] - line["end"]) % count
        if line is following or np.allclose(line["b"], following["a"]) or gap < 3:
            continue
        # The traced points around the corner, half way back along both lines.
        before = (line["end"] - line["start"]) // 2
        after = (following["end"] - following["start"]) // 2
        indices = np.arange(line["end"] - before, line["end"] + gap + after + 1) % count
        run = smooth(raw[indices], SMOOTHING / SPACING, False)
        between = np.zeros(len(run), bool)
        between[before:before + gap + 1] = True
        limits = (0.5 * float(np.linalg.norm(line["b"] - line["a"])),
                  0.5 * float(np.linalg.norm(following["b"] - following["a"])))
        # A corner found where a line ends is often a junction with other line work, not a bend.
        cuts = gap_cuts(indices[before:before + gap + 1], found)
        if len(cuts) == 2 or all(cut < margin or cut > gap - margin for cut in cuts[1:-1]):
            candidate = RoundCorner(run, between, line["b"], line["direction"], following["a"],
                                    following["direction"], limits)
            candidates[-1] = candidate if candidate.ok else None
        if len(cuts) > 2:
            first, last = before + cuts[1], before + cuts[-2]
            halves[number] = (
                half_arc(run[:first + 1], between[:first + 1], line["b"], line["direction"], raw[indices[first]],
                         limits[0]),
                half_arc(run[last:][::-1], between[last:][::-1], following["a"], -following["direction"],
                         raw[indices[last]], limits[1]))
    arcs = {}
    for number, radius in enumerate(round_corners(candidates, marked)):
        following = lines[(number + 1) % len(lines)]
        if radius is not None:
            candidate = candidates[number]
            lines[number]["b"], following["a"] = candidate.ends(radius)
            arcs[number] = {"whole": (radius, candidate.sweep)}
            continue
        first, last = halves.get(number, (None, None))
        if first and first[1] <= limit:
            lines[number]["b"] = first[2]
            arcs.setdefault(number, {})["first"] = (first[0], first[3])
        if last and last[1] <= limit:
            following["a"] = last[2]
            arcs.setdefault(number, {})["last"] = (last[0], 1 - last[3])
    return arcs


def fit_closed_tidy(points, rounding=None):
    """Like fit_closed, but straight edges become exact lines and meet at exact corners.

    Tracing noise of a fraction of a pixel makes a straight edge wobble when
    a curve fitter follows it within FIT_ERROR. Here straight stretches are
    found with a noise-aware test (line_fit), snapped (snap_lines), joined at
    their intersection where they meet at a corner, and only the parts between
    lines are fitted as curves. With `rounding` ("auto", or "marked" for a
    part the model says has round corners) rounded corners that fit a circle
    become exact arcs (round_arcs).
    """
    raw = resample(points, SPACING)
    if len(raw) < 16:
        return fit_closed(points, TIDY_SMOOTHING, TIDY_FIT_ERROR)
    # Start the loop at its sharpest turn, so no straight edge wraps around the start.
    shift = int(np.argmax(turning(smooth(raw, 0.5 / SPACING, True), max(2, int(2 / SPACING)))))
    raw = np.roll(raw, -shift, axis=0)
    count = len(raw)
    found = corners(smooth(raw, 0.5 / SPACING, True))
    lines = tidy_lines(raw, found)
    if not lines:
        return fit_closed(points, TIDY_SMOOTHING, TIDY_FIT_ERROR)
    snap_lines(lines, raw)

    def project(line, point):
        return line["centre"] + ((point - line["centre"]) @ line["direction"]) * line["direction"]

    for line in lines:
        # line_fit's direction has an arbitrary sign; the curves after a line
        # leave along it, so it must point the way the outline runs.
        if (raw[line["end"]] - raw[line["start"]]) @ line["direction"] < 0:
            line["direction"] = -line["direction"]
        line["a"], line["b"] = project(line, raw[line["start"]]), project(line, raw[line["end"]])
    join, near = int(TIDY_JOIN / SPACING), int(2 / SPACING)
    for number, line in enumerate(lines):
        following = lines[(number + 1) % len(lines)]
        gap = (following["start"] - line["end"]) % count
        if gap > join or line is following:
            continue
        # Only a traced corner becomes an exact point; a small rounded corner stays a curve.
        if not any((corner - line["end"] + near) % count <= gap + 2 * near for corner in found):
            continue
        d1, d2 = line["direction"], following["direction"]
        cross = d1[0] * d2[1] - d1[1] * d2[0]
        if abs(cross) < math.sin(math.radians(8)):
            continue
        delta = following["centre"] - line["centre"]
        corner = line["centre"] + d1 * ((delta[0] * d2[1] - delta[1] * d2[0]) / cross)
        if np.linalg.norm(corner - line["b"]) <= TIDY_JOIN and np.linalg.norm(corner - following["a"]) <= TIDY_JOIN:
            line["b"] = following["a"] = corner

    arcs = round_arcs(raw, lines, found, rounding == "marked") if rounding else {}
    step = max(2, int(2 / SPACING))
    commands = [f"M{fmt(lines[0]['a'][0])} {fmt(lines[0]['a'][1])}"]

    def emit_curve(control):
        chord = control[3] - control[0]
        length = np.linalg.norm(chord)
        normal = np.array([-chord[1], chord[0]]) / max(length, 1e-9)
        # Written as a line only when it is straight in direction too: a short piece
        # bending 15 degrees stays within 0.25 px of its chord, and a chain of such
        # lines shows as kinks when zoomed in.
        if length > 0 and max(abs((control[1] - control[0]) @ normal), abs((control[2] - control[0]) @ normal)) < min(
                0.25, length * math.tan(math.radians(TIDY_STRAIGHT))):
            commands.append(f"L{fmt(control[3][0])} {fmt(control[3][1])}")
        else:
            commands.append("C" + " ".join(f"{fmt(x)} {fmt(y)}" for x, y in control[1:]))

    for number, line in enumerate(lines):
        commands.append(f"L{fmt(line['b'][0])} {fmt(line['b'][1])}")
        following = lines[(number + 1) % len(lines)]
        arc = arcs.get(number, {})
        if "whole" in arc:
            radius, sweep = arc["whole"]
            commands.append(f"A{fmt(radius)} {fmt(radius)} 0 0 {sweep} {fmt(following['a'][0])} {fmt(following['a'][1])}")
            continue
        if np.allclose(line["b"], following["a"]):
            continue
        indices = np.arange(line["end"], following["start"] + (count if following["start"] <= line["end"] else 0) + 1) % count
        if len(indices) < 4:
            commands.append(f"L{fmt(following['a'][0])} {fmt(following['a'][1])}")
            continue
        # The curve between two lines, split at any sharp corner inside it.
        # A short curve between two lines is a rounded corner: one fillet that leaves
        # both lines tangentially, even where the corner test fired on its tight turn.
        cuts = gap_cuts(indices, found)
        for piece, (begin, finish) in enumerate(zip(cuts, cuts[1:])):
            # A rounded corner from a line into a sharp corner, drawn as an exact arc.
            ends = {0: "first", len(cuts) - 2: "last"} if len(cuts) > 2 else {}
            if ends.get(piece) in arc:
                radius, sweep = arc[ends[piece]]
                point = following["a"] if piece == len(cuts) - 2 else raw[indices[finish]]
                commands.append(f"A{fmt(radius)} {fmt(radius)} 0 0 {sweep} {fmt(point[0])} {fmt(point[1])}")
                continue
            # Smoothed on its own with its ends pinned (on the lines, or at a corner):
            # smoothing the whole loop pulls a tight corner inward, and a curve forced
            # back onto the line from there hooks.
            run = raw[indices[begin:finish + 1]].copy()
            if piece == 0:
                run[0] = line["b"]
            if piece == len(cuts) - 2:
                run[-1] = following["a"]
            run = smooth(run, TIDY_SMOOTHING / SPACING, False)
            if len(run) < 4:
                commands.append(f"L{fmt(run[-1][0])} {fmt(run[-1][1])}")
                continue
            start = line["direction"] if piece == 0 else unit(run[min(step, len(run) - 1)] - run[0])
            end = -following["direction"] if piece == len(cuts) - 2 else unit(run[max(len(run) - 1 - step, 0)] - run[-1])
            corner = fillet(run, start, -end) if len(cuts) == 2 else None
            if corner is not None:
                emit_curve(corner)
                continue
            for control in fit_run(run, start, end, tolerance=TIDY_FIT_ERROR):
                emit_curve(control)
    return " ".join(commands[:-1] if commands[-1] == commands[0].replace("M", "L") else commands) + "Z"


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

def measure(image, geometry=1, tidy=False, strokes=False, corners=False):
    """Trace the colour regions of an RGBA image.

    `geometry` 2 uses the solid-colour palette and makes `assemble` extend
    each region under the regions painted after it, so neighbours never leave
    a seam. Geometry 1 is the original engine, kept for other connections.
    `tidy` (geometry 2 only) makes `assemble` write near-straight edges as
    exact lines (fit_closed_tidy) and partly covered regions as whole shapes
    (hidden_shape); `strokes` (geometry 2 only) draws thin bars as stroked
    lines (bar_line); `corners` (with tidy) draws rounded corners as exact
    circular arcs (round_arcs), more freely in parts the model marks.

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
              "size": (width, height), "residual": 0.0, "flat": True, "geometry": geometry, "tidy": tidy,
              "strokes": strokes, "corners": corners}
    if not count:
        return result
    pixels = rgba[:, :, :3][opaque].astype(np.float32)
    if geometry >= 2:
        colors, shares = palette_v2(rgba, pixels, count, opaque)
    else:
        colors, shares = palette(pixels, count, opaque)
    lines = []
    if geometry >= 2:
        # Lines inside one colour get colours of their own, shared when alike.
        for color, mask in interior_lines(rgba, colors):
            if len(colors) > len(shares) and np.abs(colors[len(shares):] - color).max(1).min() <= SAME_COLOR:
                index = len(shares) + int(np.abs(colors[len(shares):] - color).max(1).argmin())
            else:
                colors, index = np.vstack([colors, color[None, :]]), len(colors)
            lines.append((index, mask))
        if lines:
            extra = np.array([sum(int(mask.sum()) for index, mask in lines if index == number) / count
                              for number in range(len(shares), len(colors))])
            shares = np.concatenate([shares, extra])
    residual = off_palette(pixels, colors, opaque)
    labels, factor = upscaled_labels(rgba, colors)
    if geometry >= 2:
        for index, mask in lines:
            upscaled = cv2.resize(mask.astype(np.uint8), (width * factor, height * factor),
                                  interpolation=cv2.INTER_NEAREST) > 0
            labels[upscaled & (labels >= 0)] = index
        labels = merge_slivers(labels, colors, factor)
    order = np.argsort(-shares)

    found = []
    for index in order:
        mask = (labels == index).astype(np.uint8) * 255
        contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
        for position, contour in enumerate(contours):
            # Upscaled pixel centres back to source pixels.
            points = (contour.reshape(-1, 2).astype(np.float64) + 0.5) / factor
            if geometry >= 2:
                points = to_border(outset(points, 0.5 / factor, hierarchy[0][position][3] >= 0), width, height, factor)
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
    result["factor"] = factor
    return result


def outset(points, distance, hole):
    """Geometry 2: move a traced contour `distance` outward, from pixel centres to pixel edges.

    findContours runs through the centres of a region's outermost traced
    pixels, so every region came out half a traced pixel too small: thin
    lines lost a whole traced pixel of width. A hole contour runs on the
    region's pixels around the hole, so it moves into the hole instead.
    """
    if len(points) < 3:
        return points
    area = 0.5 * float((points[:, 0] * np.roll(points[:, 1], -1) - np.roll(points[:, 0], -1) * points[:, 1]).sum())
    tangent = np.roll(points, -1, axis=0) - np.roll(points, 1, axis=0)
    length = np.linalg.norm(tangent, axis=1, keepdims=True)
    normal = np.column_stack([tangent[:, 1], -tangent[:, 0]]) / np.maximum(length, 1e-9)
    # With y pointing down, (ty, -tx) points out of a contour of positive area.
    sign = 1.0 if area > 0 else -1.0
    if hole:
        sign = -sign
    return points + sign * distance * normal


def to_border(points, width, height, factor):
    """Geometry 2: move contour points on the outermost traced pixels onto the canvas edge.

    Contours run through pixel centres, so a region reaching the edge of the
    picture would otherwise stop half a traced pixel short and leave a strip
    of background along the border.
    """
    edge = 0.5 / factor + 1e-6
    points = points.copy()
    points[points[:, 0] <= edge, 0] = 0
    points[points[:, 1] <= edge, 1] = 0
    points[points[:, 0] >= width - edge, 0] = width
    points[points[:, 1] >= height - edge, 1] = height
    return points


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


def round_regions(plan, measured):
    """Region ids the model says are designed with round corners: its "round_corners" list.

    Entries may be part ids from the same reply or region ids; anything else
    is ignored. Only geometry 2 with tidy and corners asks for the list.
    """
    names = plan.get("round_corners") if isinstance(plan, dict) else None
    if not isinstance(names, list):
        return set()
    names = {name for name in names if isinstance(name, str)}
    known = {outline["id"] for outline in measured["outlines"] if not outline["hole_of"]}
    marked = names & known
    for entry in plan.get("parts") or []:
        if isinstance(entry, dict) and entry.get("id") in names and isinstance(entry.get("outlines"), list):
            marked.update(value for value in entry["outlines"] if value in known)
    return marked


def transparent_inside(contour, alpha):
    """Whether a hole contains transparent pixels, so it must stay a hole."""
    height, width = alpha.shape
    mask = np.zeros((height, width), np.uint8)
    cv2.fillPoly(mask, [np.round(contour).astype(np.int32)], 1)
    return int(((alpha < 128) & (mask > 0)).sum()) >= MIN_AREA


SHAPE_NAMES = {"circle": "circle", "ellipse": "ellipse", "rect": "rect", "line": "line", "path": "shape"}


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

    marked = round_regions(plan, measured)
    if measured.get("geometry", 1) >= 2 and measured.get("tidy"):
        def fit(contour, key=None):
            if not measured.get("corners"):
                return fit_closed_tidy(contour)
            return fit_closed_tidy(contour, "marked" if key in marked else "auto")
    else:
        def fit(contour, key=None):
            return fit_closed(contour)
    nodes = {}
    covered = {}  # region id -> holes painted over by later regions
    transparent_holes = {}  # region id -> holes that show the transparent background
    for region in regions:
        kept = [hole for hole in holes.get(region["id"], []) if transparent_inside(hole["contour"], measured["alpha"])]
        transparent_holes[region["id"]] = kept
        covered[region["id"]] = [hole for hole in holes.get(region["id"], []) if hole not in kept]
        shape = None if kept else shape_of(region["contour"])
        style = {"fill": region["color"]}
        if shape:
            geometry, rotate = shape
            node = {"style": style, "geometry": geometry}
            if rotate:
                node["rotate"] = rotate
        else:
            data = " ".join([fit(region["contour"], region["id"]),
                             *(fit(hole["contour"], region["id"]) for hole in kept)])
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

    if measured.get("geometry", 1) >= 2:
        order = [key for _, members in sequence for key in members]
        changed, top = underlaps(measured, order, outlines, transparent_holes)
        if measured.get("strokes"):
            for key in order:
                contour = changed.get(key, outlines[key]["contour"])
                if isinstance(contour, tuple) or transparent_holes[key]:
                    continue
                bar = bar_line(contour, measured["size"])
                if bar:
                    geometry, thickness = bar
                    changed.pop(key, None)
                    nodes[key] = {"style": {"stroke": nodes[key]["style"]["fill"], "stroke-width": thickness},
                                  "geometry": geometry}
        if measured.get("strokes"):
            outlined_shapes(measured, order, outlines, nodes, changed, transparent_holes, top)
        for key, contour in changed.items():
            if nodes.get(key) is None:
                continue
            style = dict(nodes[key]["style"])
            if isinstance(contour, tuple):
                # A whole shape, partly covered by later regions.
                geometry, rotate = shape_geometry(contour)
                nodes[key] = {"style": style, "geometry": geometry, **({"rotate": rotate} if rotate else {})}
                continue
            data = " ".join([fit(contour, key), *(fit(hole["contour"], key) for hole in transparent_holes[key])])
            if transparent_holes[key]:
                style["fill-rule"] = "evenodd"
            nodes[key] = {"style": style, "geometry": {"type": "path", "d": data}}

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
        members = [key for key in members if nodes.get(key) is not None]
        if not members:
            continue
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


def circle_fit(points):
    """Least-squares circle (Kasa) through points: (cx, cy, r) or None."""
    x, y = points[:, 0], points[:, 1]
    matrix = np.column_stack([x, y, np.ones_like(x)])
    try:
        (d, e, f), *_ = np.linalg.lstsq(matrix, -(x * x + y * y), rcond=None)
    except np.linalg.LinAlgError:
        return None
    cx, cy = -d / 2, -e / 2
    radius_squared = cx * cx + cy * cy - f
    return (cx, cy, math.sqrt(radius_squared)) if radius_squared > 0 else None


def shape_distance(shape, points):
    """Signed distance from points to a shape's outline (positive outside)."""
    kind, cx, cy, a, b, angle, radius = shape
    theta = math.radians(angle)
    rotation = np.array([[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]])
    local = (points - (cx, cy)) @ rotation
    if kind == "circle":
        return np.linalg.norm(local, axis=1) - a
    if kind == "ellipse":
        u, v = local[:, 0], local[:, 1]
        implicit = (u / a) ** 2 + (v / b) ** 2 - 1
        return implicit / np.maximum(2 * np.hypot(u / a ** 2, v / b ** 2), 1e-6)
    q = np.abs(local) - np.array([a, b]) + radius
    return np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0) - radius


def shape_polygon(shape):
    """Points around a shape's outline, a quarter pixel apart, for rasterising."""
    kind, cx, cy, a, b, angle, radius = shape
    if kind in ("circle", "ellipse"):
        t = np.linspace(0, 2 * math.pi, max(16, int(4 * math.pi * max(a, b))), endpoint=False)
        local = np.column_stack([a * np.cos(t), (a if kind == "circle" else b) * np.sin(t)])
    else:
        corners_ = [(a - radius, b - radius, 0), (-(a - radius), b - radius, 90),
                    (-(a - radius), -(b - radius), 180), (a - radius, -(b - radius), 270)]
        steps = max(2, int(2 * math.pi * radius))
        local = np.vstack([np.column_stack([x + radius * np.cos(np.radians(start + np.linspace(0, 90, steps))),
                                            y + radius * np.sin(np.radians(start + np.linspace(0, 90, steps)))])
                           for x, y, start in corners_])
    theta = math.radians(angle)
    rotation = np.array([[math.cos(theta), math.sin(theta)], [-math.sin(theta), math.cos(theta)]])
    return local @ rotation + (cx, cy)


def enclosing_shapes(points):
    """The smallest circle, ellipse, and rounded rectangles (several corner radii) around a contour."""
    found = []
    (cx, cy), radius = cv2.minEnclosingCircle(points.astype(np.float32))
    found.append(("circle", cx, cy, radius, radius, 0.0, 0.0))
    hull = cv2.convexHull(points.astype(np.float32))
    if len(hull) >= 5:
        (cx, cy), (width, height), angle = cv2.fitEllipse(hull)
        if min(width, height) >= 6:
            found.append(("ellipse", cx, cy, width / 2, height / 2, angle, 0.0))
    (cx, cy), (width, height), angle = cv2.minAreaRect(points.astype(np.float32))
    if min(width, height) >= 6:
        # Corner radii from sharp to round; the coverage test picks the one that fits.
        for radius in [0.0, *np.geomspace(1, min(width, height) / 2 * 0.95, 16)]:
            found.append(("rect", cx, cy, width / 2, height / 2, angle, float(radius)))
    return found


def shape_candidates(points, visible, tolerance=PRIMITIVE_TOLERANCE):
    """Circles, ellipses, and rounded rectangles that fit the visible points within `tolerance`.

    Only the visible part of the outline is evidence; the rest lies under
    regions painted later, so any shape is free there.
    """
    seen = points[visible]

    def fits_outline(distance):
        distance = np.abs(distance)
        return np.quantile(distance, 0.95) <= tolerance and distance.max() <= 2 * tolerance

    found = []
    circle = circle_fit(seen)
    if circle and circle[2] >= 3:
        found.append(("circle", circle[0], circle[1], circle[2], circle[2], 0.0, 0.0))
    if len(seen) >= 5:
        (cx, cy), (width, height), angle = cv2.fitEllipse(seen.astype(np.float32))
        if min(width, height) >= 6 and np.isfinite([cx, cy, width, height]).all():
            found.append(("ellipse", cx, cy, width / 2, height / 2, angle, 0.0))
    # Rectangle directions: the commonest edge direction of the visible outline, and upright.
    tangent = np.roll(points, -2, axis=0) - np.roll(points, 2, axis=0)
    angles = np.degrees(np.arctan2(tangent[:, 1], tangent[:, 0]))[visible] % 90
    histogram = np.bincount(np.round(angles * 2).astype(int) % 180, minlength=180)
    histogram = histogram + np.roll(histogram, 1) + np.roll(histogram, -1)
    for angle in {round(float(np.argmax(histogram)) / 2, 2), 0.0}:
        theta = math.radians(angle)
        rotation = np.array([[math.cos(theta), -math.sin(theta)], [math.sin(theta), math.cos(theta)]])
        local = points @ rotation
        low, high = local.min(0), local.max(0)
        half = (high - low) / 2
        if half.min() < 3:
            continue
        centre = ((low + high) / 2) @ rotation.T
        best = None
        for radius in np.linspace(0, half.min() * 0.95, 40):
            shape = ("rect", centre[0], centre[1], half[0], half[1], angle, radius)
            distance = shape_distance(shape, seen)
            if fits_outline(distance):
                score = float(np.mean(distance ** 2))
                if best is None or score < best[0]:
                    best = score, shape
        if best:
            found.append(best[1])
    return [shape for shape in found if fits_outline(shape_distance(shape, seen))]


def enclosing_shapes(points):
    """The smallest circle, ellipse, and rounded rectangles (several corner radii) around a contour."""
    found = []
    (cx, cy), radius = cv2.minEnclosingCircle(points.astype(np.float32))
    found.append(("circle", cx, cy, radius, radius, 0.0, 0.0))
    hull = cv2.convexHull(points.astype(np.float32))
    if len(hull) >= 5:
        (cx, cy), (width, height), angle = cv2.fitEllipse(hull)
        if min(width, height) >= 6:
            found.append(("ellipse", cx, cy, width / 2, height / 2, angle, 0.0))
    (cx, cy), (width, height), angle = cv2.minAreaRect(points.astype(np.float32))
    if min(width, height) >= 6:
        # Corner radii from sharp to round; the coverage test picks the one that fits.
        for radius in [0.0, *np.geomspace(1, min(width, height) / 2 * 0.95, 16)]:
            found.append(("rect", cx, cy, width / 2, height / 2, angle, float(radius)))
    return found


def fits_outline(distance):
    distance = np.abs(distance)
    return np.quantile(distance, 0.95) <= PRIMITIVE_TOLERANCE and distance.max() <= 2 * PRIMITIVE_TOLERANCE


def shape_geometry(shape):
    """Scene geometry and rotation for a fitted shape."""
    if shape[0] == "sector":
        return {"type": "path", "d": sector_path(shape)}, None
    kind, cx, cy, a, b, angle, radius = shape
    angle = angle % 180
    if kind != "circle" and abs(angle - 90) <= 0.5:
        a, b, angle = b, a, 0.0
    rotate = [round(angle, 2), round(cx, 1), round(cy, 1)] if 0.5 < angle < 179.5 and kind != "circle" else None
    if kind == "circle":
        geometry = {"type": "circle", "cx": round(cx, 1), "cy": round(cy, 1), "r": round(a, 1)}
    elif kind == "ellipse":
        geometry = {"type": "ellipse", "cx": round(cx, 1), "cy": round(cy, 1), "rx": round(a, 1), "ry": round(b, 1)}
    else:
        geometry = {"type": "rect", "x": round(cx - a, 1), "y": round(cy - b, 1), "width": round(2 * a, 1),
                    "height": round(2 * b, 1), "rx": round(radius, 1), "ry": round(radius, 1)}
    return geometry, rotate


def hidden_shape(contour, position, top, factor):
    """Geometry 2 tidy: a whole shape for a region partly covered by later regions, or None.

    A whiteboard behind people, or a table under arms, is a rectangle the
    artist drew whole and then covered. Its visible outline is the only
    evidence; a circle, ellipse, or rounded rectangle is kept when it fits
    that outline within PRIMITIVE_TOLERANCE, covers all of the region, and
    adds area only where later regions or the canvas edge hide it. `top` is
    the paint position on top at each upscaled pixel.
    """
    rows, columns = top.shape
    tangent = np.roll(contour, -1, axis=0) - np.roll(contour, 1, axis=0)
    normal = np.column_stack([tangent[:, 1], -tangent[:, 0]]) / np.maximum(
        np.linalg.norm(tangent, axis=1, keepdims=True), 1e-9)
    area = 0.5 * float((contour[:, 0] * np.roll(contour[:, 1], -1) - np.roll(contour[:, 0], -1) * contour[:, 1]).sum())
    outside = (contour + normal * (1.0 / factor) * (1 if area > 0 else -1)) * factor
    column, row = np.floor(outside[:, 0]).astype(int), np.floor(outside[:, 1]).astype(int)
    inside = (column >= 0) & (row >= 0) & (column < columns) & (row < rows)
    # Beyond the canvas edge counts as hidden: the picture crops the shape there.
    visible = np.zeros(len(contour), bool)
    visible[inside] = top[row[inside], column[inside]] <= position
    if visible.all():
        return None
    if visible.sum() >= HIDDEN_MIN_POINTS and visible.mean() >= HIDDEN_MIN_VISIBLE:
        candidates = shape_candidates(contour, visible)
    else:
        # Covered nearly all round, as a fill under its own outline is: the
        # smallest enclosing shapes are candidates if they still follow most
        # of the outline (a fill hidden by its border does; a shape hidden by
        # a whole background could be anything), and the coverage test below
        # keeps anything visible from changing.
        candidates = [shape for shape in enclosing_shapes(contour)
                      if np.quantile(np.abs(shape_distance(shape, contour)), 0.8) <= HIDDEN_TOLERANCE]
    extent = float((contour.max(0) - contour.min(0)).max())
    candidates = [shape for shape in candidates if max(shape[3], shape[4]) <= 0.75 * HIDDEN_SIZE * extent]
    best = None
    for shape in candidates:
        changed = visible_change(shape_polygon(shape), contour, position, top, factor)
        if changed is None:
            continue
        kind, _, _, a, b, _, radius = shape
        area = math.pi * a * b if kind != "rect" else 4 * a * b - (4 - math.pi) * radius * radius
        # The shape that changes the fewest visible pixels wins; then the
        # tightest, with a simpler kind winning a near tie.
        score = (changed, area * (1 + 0.02 * ["circle", "ellipse", "rect"].index(kind)))
        if best is None or score < best[0]:
            best = score, shape
    return best[1] if best else None


def visible_change(polygon, contour, position, top, factor):
    """Visible pixels a replacement outline changes for a region, or None when it changes too much.

    The region is the area inside `contour`, painted at `position`; `top` is
    the paint position on top at each upscaled pixel. The replacement may add
    area freely where later regions hide it. Anything visible it misses or
    adds deeper than PRIMITIVE_TOLERANCE, beyond HIDDEN_SLACK source pixels,
    rejects it. Returns the count of upscaled pixels that differ visibly.
    """
    rows, columns = top.shape
    polygon = polygon * factor - 0.5
    both = np.vstack([polygon, contour * factor - 0.5])
    x0, y0 = np.maximum(np.floor(both.min(0)).astype(int) - 2, 0)
    x1, y1 = np.minimum(np.ceil(both.max(0)).astype(int) + 3, (columns, rows))
    if x1 <= x0 or y1 <= y0:
        return None
    own = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillPoly(own, [np.round((contour * factor - 0.5 - (x0, y0)) * 16).astype(np.int32).reshape(-1, 1, 2)],
                 1, shift=4)
    mask = np.zeros_like(own)
    cv2.fillPoly(mask, [np.round((polygon - (x0, y0)) * 16).astype(np.int32).reshape(-1, 1, 2)], 1, shift=4)
    later = (top[y0:y1, x0:x1] > position).astype(np.uint8)
    allowance = HIDDEN_SLACK * factor * factor
    depth = PRIMITIVE_TOLERANCE * factor
    missed = own & (1 - mask) & (1 - later)
    spill = mask & (1 - own) & (1 - later)
    if missed.any() and int((cv2.distanceTransform(1 - mask, cv2.DIST_L2, 3)[missed > 0] > depth).sum()) > allowance:
        return None
    if spill.any() and int((cv2.distanceTransform(1 - own, cv2.DIST_L2, 3)[spill > 0] > depth).sum()) > allowance:
        return None
    return int(missed.sum() + spill.sum())


def sector_fit(contour):
    """Geometry 2 tidy: a donut or pie slice as exact arcs and straight cuts, or None.

    The outline splits at its corners into runs that are either arcs about
    one centre (two for a ring slice, one for a pie slice) or straight cuts.
    Cuts need not point at the centre; designers often cut a donut chart
    with parallel or offset lines. Returns ("sector", centre, elements) where
    elements follow the outline: ("arc", radius, large, sweep, a point on
    it, traced length) or ("line", point, direction); corners are where
    neighbouring elements meet.
    """
    points = resample(contour, SPACING)
    if len(points) < 40:
        return None
    shift = int(np.argmax(turning(smooth(points, 0.5 / SPACING, True), max(2, int(2 / SPACING)))))
    points = np.roll(points, -shift, axis=0)
    found = corners(smooth(points, 0.5 / SPACING, True))
    if len(found) not in (3, 4):
        return None
    runs = []
    traced = [points[found[(number + 1) % len(found)]] for number in range(len(found))]
    for number, begin in enumerate(found):
        finish = found[(number + 1) % len(found)]
        run = points[np.arange(begin, finish + (len(points) if finish <= begin else 0) + 1) % len(points)]
        trimmed = run[int(1 / SPACING):len(run) - int(1 / SPACING)]  # Corners are softened by antialiasing.
        if len(trimmed) < 8:
            return None
        middle, direction, rms, deviation, _ = line_fit(trimmed)
        runs.append(("line", middle, direction) if rms <= TIDY_RMS and deviation <= TIDY_DEVIATION
                    else ("arc", trimmed))
    arcs = [run[1] for run in runs if run[0] == "arc"]
    lines = [run for run in runs if run[0] == "line"]
    if len(lines) != 2 or len(arcs) != len(found) - 2:
        return None
    # The longest arc fixes the centre; a short inner arc alone would place it loosely.
    circle = circle_fit(max(arcs, key=len))
    if not circle:
        return None
    centre = np.array(circle[:2])
    elements = []
    for run in runs:
        if run[0] == "line":
            elements.append(run)
            continue
        distance = np.linalg.norm(run[1] - centre, axis=1)
        radius = float(np.median(distance))
        error = np.abs(distance - radius)
        if np.quantile(error, 0.95) > PRIMITIVE_TOLERANCE or error.max() > 2 * PRIMITIVE_TOLERANCE or radius < 3:
            return None
        angles = np.unwrap(np.arctan2(run[1][:, 1] - centre[1], run[1][:, 0] - centre[0]))
        span = angles[-1] - angles[0]
        elements.append(("arc", radius, abs(span) > math.pi, span > 0, run[1][len(run[1]) // 2], len(run[1])))
    shape = ("sector", centre, elements, traced)
    return shape if sector_corners(shape) is not None else None


def sector_corners(shape):
    """The corner after each element, where it meets the next one, or None if they do not meet.

    A cut crosses a circle twice; the crossing nearest the traced corner is the one.
    """
    _, centre, elements, traced = shape
    found = []
    for number, element in enumerate(elements):
        following = elements[(number + 1) % len(elements)]
        if element[0] == "arc" and following[0] == "arc":
            return None
        if element[0] == "line" and following[0] == "line":
            (_, p1, d1), (_, p2, d2) = element, following
            cross = d1[0] * d2[1] - d1[1] * d2[0]
            if abs(cross) < 1e-6:
                return None
            delta = p2 - p1
            found.append(p1 + d1 * ((delta[0] * d2[1] - delta[1] * d2[0]) / cross))
            continue
        _, point, direction = element if element[0] == "line" else following
        radius = (following if element[0] == "line" else element)[1]
        offset = point - centre
        b = float(offset @ direction)
        root = b * b - (float(offset @ offset) - radius * radius)
        if root < 0:
            return None
        crossings = [point + direction * (-b + sign * math.sqrt(root)) for sign in (-1, 1)]
        found.append(min(crossings, key=lambda crossing: np.linalg.norm(crossing - traced[number])))
    if any(np.linalg.norm(corner - near) > SECTOR_CORNER for corner, near in zip(found, traced)):
        return None
    return found


def sector_points(shape, spacing=0.25):
    """Outline points of a slice, for rasterising."""
    _, centre, elements, _ = shape
    corners_ = sector_corners(shape)
    points = [corners_[-1]]
    for number, element in enumerate(elements):
        start, end = corners_[number - 1], corners_[number]
        if element[0] == "arc":
            first = math.atan2(*(start - centre)[::-1])
            span = (math.atan2(*(end - centre)[::-1]) - first) % (2 * math.pi)
            if not element[3]:
                span -= 2 * math.pi
            count = max(2, int(abs(span) * element[1] / spacing))
            angles = first + np.linspace(0, span, count)
            points.extend(np.column_stack([centre[0] + element[1] * np.cos(angles),
                                           centre[1] + element[1] * np.sin(angles)]))
        else:
            points.append(end)
    return np.array(points)


def sector_path(shape):
    """SVG path data with exact arcs for a slice."""
    _, centre, elements, _ = shape
    corners_ = sector_corners(shape)
    start = corners_[-1]
    data = [f"M{fmt(start[0])} {fmt(start[1])}"]
    for number, element in enumerate(elements):
        end = corners_[number]
        if element[0] == "arc":
            radius = fmt(element[1])
            data.append(f"A{radius} {radius} 0 {int(element[2])} {int(element[3])} {fmt(end[0])} {fmt(end[1])}")
        elif number < len(elements) - 1:
            data.append(f"L{fmt(end[0])} {fmt(end[1])}")
    return " ".join(data) + "Z"


def harmonise_sectors(fits):
    """Give slices of one chart one centre, shared radii, and shared cuts.

    Each slice is fitted alone, so a donut's slices come out with centres a
    pixel apart, radii that differ by a pixel or two, and the cut between two
    slices fitted twice. The artist drew one centre, two radii, and one line
    per cut; `fits` ({key: sector}) is updated in place to match.
    """
    keys = [key for key, shape in fits.items() if shape]
    groups = []
    for key in keys:
        for group in groups:
            if np.linalg.norm(fits[group[0]][1] - fits[key][1]) <= SECTOR_SNAP:
                group.append(key)
                break
        else:
            groups.append([key])
    for group in groups:
        if len(group) < 2:
            continue
        # Long arcs measure the centre and radii best, so they weigh most.
        weights = np.array([max(element[5] for element in fits[key][2] if element[0] == "arc") for key in group], float)
        centre = (np.array([fits[key][1] for key in group]) * weights[:, None]).sum(0) / weights.sum()
        arcs = sorted((element[1], element[5]) for key in group for element in fits[key][2] if element[0] == "arc")
        clusters = [[arcs[0]]]
        for arc in arcs[1:]:
            if arc[0] - clusters[-1][-1][0] <= SECTOR_RADIUS:
                clusters[-1].append(arc)
            else:
                clusters.append([arc])
        snapped = {radius: sum(r * w for r, w in cluster) / sum(w for _, w in cluster)
                   for cluster in clusters for radius, _ in cluster}
        lines = [(key, number) for key in group for number, element in enumerate(fits[key][2]) if element[0] == "line"]
        merged = {}
        for index, (key, number) in enumerate(lines):
            _, point, direction = fits[key][2][number]
            for other_key, other_number in lines[index + 1:]:
                _, other_point, other_direction = fits[other_key][2][other_number]
                parallel = abs(float(direction @ other_direction))
                offset = other_point - point
                if (other_key != key and parallel >= math.cos(math.radians(1))
                        and abs(offset[0] * direction[1] - offset[1] * direction[0]) <= SECTOR_LINE):
                    sign = 1 if direction @ other_direction > 0 else -1
                    shared = ("line", (point + other_point) / 2, unit(direction + sign * other_direction))
                    merged[(key, number)] = shared
                    merged[(other_key, other_number)] = ("line", shared[1], sign * shared[2])
        for key in group:
            _, _, elements, traced = fits[key]
            elements = [merged.get((key, number), element) if element[0] == "line"
                        else ("arc", snapped[element[1]], *element[2:]) for number, element in enumerate(elements)]
            candidate = ("sector", centre, elements, traced)
            if sector_corners(candidate) is not None:
                fits[key] = candidate


def sector_shape(contour, position, top, factor, shape=None):
    """A slice for a region, its cuts moved under later regions, or None.

    A straight cut shared with a later slice moves UNDERLAP pixels outward,
    beneath that slice, so no seam shows between slices. `shape` is a
    sector_fit already made (and harmonised); without it one is fitted.
    """
    shape = shape or sector_fit(contour)
    if not shape:
        return None
    _, centre, elements, traced = shape
    rows, columns = top.shape
    inside = contour.mean(axis=0)
    def hidden(point, normal):
        probe = (point + normal * 1.5) * factor
        column, row = int(probe[0]), int(probe[1])
        return 0 <= column < columns and 0 <= row < rows and top[row, column] > position

    moved = []
    for element in elements:
        if element[0] == "line":
            _, point, direction = element
            normal = np.array([-direction[1], direction[0]])
            if (inside - point) @ normal > 0:
                normal = -normal
            if hidden(point, normal):
                element = ("line", point + normal * UNDERLAP, direction)
        else:
            # An arc under a later region grows (outer arc) or shrinks (inner arc) beneath it.
            _, radius, large, sweep, point, length = element
            outward = unit(point - centre)
            if (inside - point) @ outward > 0:
                outward = -outward
            if hidden(point, outward):
                radius += UNDERLAP if outward @ (point - centre) > 0 else -UNDERLAP
                element = ("arc", radius, large, sweep, point, length)
        moved.append(element)
    shape = ("sector", centre, moved, traced)
    if sector_corners(shape) is None:
        return None
    return shape if visible_change(sector_points(shape), contour, position, top, factor) is not None else None


def node_shape(node):
    """The shape tuple of a rect, circle, or ellipse node, or None."""
    geometry, rotate = node.get("geometry", {}), node.get("rotate")
    angle = rotate[0] if rotate else 0.0
    if geometry.get("type") == "rect":
        return ("rect", geometry["x"] + geometry["width"] / 2, geometry["y"] + geometry["height"] / 2,
                geometry["width"] / 2, geometry["height"] / 2, angle, geometry.get("rx", 0.0))
    if geometry.get("type") == "circle":
        return ("circle", geometry["cx"], geometry["cy"], geometry["r"], geometry["r"], 0.0, 0.0)
    if geometry.get("type") == "ellipse":
        return ("ellipse", geometry["cx"], geometry["cy"], geometry["rx"], geometry["ry"], angle, 0.0)
    return None


def pill(shape, contour):
    """A rounded rectangle with fully round ends when its corners nearly are and the outline agrees.

    The shared primitive fitter caps corner radii below half the short side,
    so a pill (a seat, a button) comes out with slightly square ends.
    """
    if shape[0] != "rect":
        return shape
    kind, cx, cy, a, b, angle, radius = shape
    full = min(a, b)
    if radius >= full or radius < PILL * full:
        return shape
    candidate = (kind, cx, cy, a, b, angle, full)
    distance = np.abs(shape_distance(candidate, contour))
    if np.quantile(distance, 0.95) <= PRIMITIVE_TOLERANCE and distance.max() <= 2 * PRIMITIVE_TOLERANCE:
        return candidate
    return shape


def shape_mask(shape, factor, size):
    """A shape rasterised at upscaled pixels (centres inside are filled)."""
    mask = np.zeros(size, np.uint8)
    polygon = np.round((shape_polygon(shape) * factor - 0.5) * 16).astype(np.int32).reshape(-1, 1, 2)
    cv2.fillPoly(mask, [polygon], 1, shift=4)
    return mask


def outlined_shapes(measured, order, outlines, nodes, changed, transparent_holes, top):
    """Geometry 2 strokes: a filled shape with a drawn outline becomes one shape with fill and stroke.

    A chair seat is a rounded rectangle filled grey with a dark outline, but
    the outline is traced as part of the line art around it. When a band just
    outside a shape region belongs to one earlier region (the outline colour),
    apart from bits that later regions cover, the shape takes that colour as
    its stroke, as wide as the band, and the band is cut out of the line art.
    The line art keeps UNDERLAP pixels under the stroke where other lines join,
    so no seam shows. `nodes` and `changed` are updated in place.
    """
    factor = measured["factor"]
    size = top.shape
    position = {key: number for number, key in enumerate(order)}
    used = set()
    for key in order:
        shape = node_shape(nodes[key]) if nodes.get(key) else None
        if not shape or transparent_holes[key] or "fill" not in nodes[key]["style"] or max(shape[3], shape[4]) < 8:
            continue
        shape = pill(shape, outlines[key]["contour"])
        inside = shape_mask(shape, factor, size)
        bands = {}
        for steps in range(1, int(MAX_BAR * 4) + 1):
            width = steps / 4
            grown = (shape[0], *shape[1:3], shape[3] + width, shape[4] + width, shape[5],
                     shape[6] + width if shape[6] > 0 else 0.0)
            band = (shape_mask(grown, factor, size) > 0) & (inside == 0)
            owners = top[band]
            values, counts = np.unique(owners, return_counts=True)
            earlier = [(count, value) for value, count in zip(values, counts) if 0 <= value < position[key]]
            if not earlier:
                break
            count, owner = max(earlier)
            later = counts[values > position[key]].sum()
            # The band must be the outline colour, or hidden by later regions.
            if count + later < OUTLINE_SHARE * counts.sum() or count < 0.5 * counts.sum():
                break
            bands[width] = (order[owner], grown, band)
        if len(bands) < 4 or max(bands) >= MAX_BAR:
            continue  # Under a pixel is antialiasing; a band that never ends is an area, not an outline.
        width = max(bands)
        line_art, grown, band = bands[width]
        art = changed.get(line_art, outlines[line_art]["contour"])
        if line_art in used or isinstance(art, tuple) or transparent_holes[line_art] or nodes.get(line_art) is None \
                or nodes[line_art]["geometry"]["type"] != "path":
            continue
        # The line art without the band and the shape, keeping a little under the stroke where lines join.
        silhouette = np.zeros(size, np.uint8)
        cv2.fillPoly(silhouette, [np.round((art * factor - 0.5) * 16).astype(np.int32).reshape(-1, 1, 2)], 1, shift=4)
        covered = band | (inside > 0)
        rest = (silhouette & ~covered).astype(np.uint8)
        reach = max(1, round(UNDERLAP * factor))
        disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1, 2 * reach + 1))
        # Slivers left along the stroke where the drawn outline was a little
        # wider are its antialiased rim, not line work; drop them.
        found, pieces_, stats, _ = cv2.connectedComponentsWithStats(rest, connectivity=8)
        cored = np.zeros(found, bool)
        cored[np.unique(pieces_[cv2.erode(rest, np.ones((factor + 1, factor + 1), np.uint8)) > 0])] = True
        near = cv2.dilate(covered.astype(np.uint8), disk) > 0
        for number in range(1, found):
            x, y, w, h = stats[number, :4]
            piece = pieces_[y:y + h, x:x + w] == number
            if not cored[number] and near[y:y + h, x:x + w][piece].all():
                rest[y:y + h, x:x + w][piece] = 0
        rest = rest > 0
        rest = (rest | (cv2.dilate(rest.astype(np.uint8), disk).astype(bool) & covered & (silhouette > 0))).astype(np.uint8)
        contours, _ = cv2.findContours(rest, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        rounding = "auto" if measured.get("corners") else None
        fit = (lambda points: fit_closed_tidy(points, rounding)) if measured.get("tidy") else fit_closed
        width_px, height_px = measured["size"]
        pieces = [fit(to_border(outset((contour.reshape(-1, 2).astype(np.float64) + 0.5) / factor, 0.5 / factor, False),
                                width_px, height_px, factor))
                  for contour in contours if cv2.contourArea(contour) >= MIN_AREA * factor * factor]
        stroke = nodes[line_art]["style"]["fill"]
        middle = (shape[0], *shape[1:3], shape[3] + width / 2, shape[4] + width / 2, shape[5],
                  shape[6] + width / 2 if shape[6] > 0 else 0.0)
        geometry, rotate = shape_geometry(middle)
        nodes[key] = {"style": {**nodes[key]["style"], "stroke": stroke, "stroke-width": width},
                      "geometry": geometry, **({"rotate": rotate} if rotate else {})}
        changed.pop(key, None)
        changed.pop(line_art, None)
        nodes[line_art] = ({"style": {"fill": stroke}, "geometry": {"type": "path", "d": " ".join(pieces)}}
                           if pieces else None)
        used.add(line_art)


def bar_line(contour, canvas):
    """Geometry 2 strokes: a thin straight bar (a chair leg) as (line geometry, stroke width), or None.

    A bar's two long sides are straight and parallel: each is fitted as a
    line over the middle of the bar (the ends may be cut at an angle or run
    under other shapes), they must be within BAR_TAPER pixels of parallel
    over the bar's length, and no point may stray more than TIDY_DEVIATION
    from its side. The bar is at most MAX_BAR thick and BAR_RATIO times longer.
    Ends on the canvas edge run past it, where the SVG clips them.
    """
    width, height = canvas
    centre = contour.mean(axis=0)
    with np.errstate(all="ignore"):
        _, _, axes = np.linalg.svd(contour - centre, full_matrices=False)
        along, across = (contour - centre) @ axes[0], (contour - centre) @ axes[1]
    low, high = along.min(), along.max()
    length = high - low
    middle = np.abs(along - (low + high) / 2) <= 0.4 * length
    sides = []
    for side in (across > 0, across < 0):
        points = contour[side & middle]
        if len(points) < 10:
            return None
        sides.append(line_fit(points))
    (centre_a, direction_a, _, deviation_a, _), (centre_b, direction_b, _, deviation_b, _) = sides
    if direction_a @ direction_b < 0:
        direction_b = -direction_b
    taper = math.acos(min(1.0, float(direction_a @ direction_b))) * length
    direction = unit(direction_a + direction_b)
    normal = np.array([-direction[1], direction[0]])
    thickness = abs(float((centre_b - centre_a) @ normal))
    if (taper > BAR_TAPER or max(deviation_a, deviation_b) > TIDY_DEVIATION or not 1 <= thickness <= MAX_BAR
            or length < BAR_RATIO * thickness):
        return None
    middle_point = (centre_a + centre_b) / 2
    with np.errstate(all="ignore"):  # NumPy on macOS can warn spuriously inside matmul.
        offsets = (contour - middle_point) @ direction
    ends = [middle_point + direction * offsets.min(), middle_point + direction * offsets.max()]
    for number, end in enumerate(ends):
        if end[0] <= 1 or end[1] <= 1 or end[0] >= width - 1 or end[1] >= height - 1:
            ends[number] = end + (1 if number else -1) * direction * thickness
    (x1, y1), (x2, y2) = ends
    return ({"type": "line", "x1": round(float(x1), 1), "y1": round(float(y1), 1),
             "x2": round(float(x2), 1), "y2": round(float(y2), 1)}, round(thickness, 2))


def underlaps(measured, order, outlines, transparent_holes):
    """Geometry 2: each region's outline extended UNDERLAP pixels under the regions painted after it.

    Neighbouring regions are traced separately, so their edges sit a fraction
    of a pixel apart, and even edges that coincide exactly show a hairline in
    browsers, which antialias each shape on its own. Extending the lower
    region under the upper one closes both: the visible edge is always the
    upper region's exact traced edge. Edges against earlier regions and
    against transparency do not move. Returns {region id: new contour} for
    the regions that changed, in source pixels, and the paint map (the paint
    position on top at each upscaled pixel); with tidy, a region whose
    visible outline is a circle, ellipse, or rounded rectangle gets that
    whole shape instead (hidden_shape), as a shape tuple.
    """
    factor = measured["factor"]
    width, height = measured["size"]
    reach = max(1, round(UNDERLAP * factor))
    disk = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1, 2 * reach + 1))
    inner = np.ones((3, 3), np.uint8)

    def upscaled(contour, origin=(0, 0)):
        """Upscaled pixel coordinates with 4 fractional bits, so pixels whose centres lie inside are filled."""
        return np.round((contour * factor - 0.5 - np.array(origin)) * 16).astype(np.int32).reshape(-1, 1, 2)

    # Which region is painted on top at each upscaled pixel (-1 where nothing or a transparent hole).
    top = np.full((height * factor, width * factor), -1, np.int16)
    for position, key in enumerate(order):
        cv2.fillPoly(top, [upscaled(outlines[key]["contour"])], position, shift=4)
        for hole in transparent_holes[key]:
            cv2.fillPoly(top, [upscaled(hole["contour"])], -1, shift=4)

    sectors = {}
    if measured.get("tidy"):
        sectors = {key: sector_fit(outlines[key]["contour"]) for key in order if not transparent_holes[key]}
        harmonise_sectors(sectors)

    changed = {}
    for position, key in enumerate(order):
        corners_ = outlines[key]["contour"] * factor - 0.5
        x0, y0 = np.floor(corners_.min(0)).astype(int) - reach - 2
        x1, y1 = np.ceil(corners_.max(0)).astype(int) + reach + 3
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(top.shape[1], x1), min(top.shape[0], y1)
        own = np.zeros((y1 - y0, x1 - x0), np.uint8)
        cv2.fillPoly(own, [upscaled(outlines[key]["contour"], (x0, y0))], 1, shift=4)
        later = (top[y0:y1, x0:x1] > position).astype(np.uint8)
        # Stay one step back from the far side of a thin upper region, so the
        # fitted curve cannot show beyond it.
        later &= cv2.erode(later | own, inner)
        grow = cv2.dilate(own, disk) & later & (1 - own)
        if sectors.get(key):
            sector = sector_shape(outlines[key]["contour"], position, top, factor, sectors[key])
            if sector:
                changed[key] = sector
                continue
        if not grow.any():
            continue
        if measured.get("tidy") and not transparent_holes[key]:
            shape = hidden_shape(outlines[key]["contour"], position, top, factor)
            if shape:
                changed[key] = shape
                continue
        contours, _ = cv2.findContours(own | grow, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        contour = max(contours, key=cv2.contourArea).reshape(-1, 2).astype(np.float64)
        changed[key] = to_border(outset((contour + np.array([x0, y0]) + 0.5) / factor, 0.5 / factor, False),
                                 width, height, factor)
    return changed, top


def plan_text(plan):
    return json.dumps(plan, separators=(",", ":"))
