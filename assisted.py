"""Fit annotated rounded outlines and replace only their unobstructed regions."""
import json

import cv2
import numpy as np

from vectorlab import add, fmt, point


def sample_stroke(ink, centers, normals, reach):
    """Find each complete dark run nearest the annotated centerline."""
    offsets = np.arange(-reach, reach + 1)
    samples = centers[:, None, :] + normals[:, None, :] * offsets[None, :, None]
    xy = np.rint(samples).astype(int)
    valid = ((xy[:, :, 0] >= 0) & (xy[:, :, 0] < ink.shape[1])
             & (xy[:, :, 1] >= 0) & (xy[:, :, 1] < ink.shape[0]))
    rows, columns = np.nonzero(valid)
    dark = np.zeros(valid.shape, dtype=bool)
    dark[rows, columns] = ink[xy[rows, columns, 1], xy[rows, columns, 0]]
    midpoints, widths, selected = [], [], []
    for i, row in enumerate(dark):
        edges = np.flatnonzero(np.diff(row, prepend=False, append=False))
        runs = [(a, b) for a, b in zip(edges[::2], edges[1::2]) if 0 < a < b < len(row)]
        if runs:
            start, end = min(runs, key=lambda run: abs(sum(run) / 2 - reach))
            midpoints.append((start + end - 1) / 2 - reach)
            widths.append(end - start)
            selected.append(i)
    return np.asarray(selected, dtype=int), np.asarray(midpoints), np.asarray(widths)


def fit_edge(ink, segment, horizontal, vertical):
    start, end = np.asarray(segment, dtype=float)
    direction = (end - start) / np.linalg.norm(end - start)
    normal = np.array([-direction[1], direction[0]])
    centers = np.linspace(start, end, 48)
    selected, offsets, widths = sample_stroke(ink, centers, np.tile(normal, (48, 1)), 23)
    if len(selected) < 42:
        raise ValueError("too few samples along an annotated edge")
    pixels = centers[selected] + offsets[:, None] * normal
    vx, vy, x, y = cv2.fitLine(pixels.astype(np.float32), cv2.DIST_HUBER, 0, .01, .01).ravel()
    if horizontal:
        vx, vy, y = 1, 0, np.median(pixels[:, 1])
    if vertical:
        vx, vy, x = 0, 1, np.median(pixels[:, 0])
    normal = np.array([-vy, vx])
    if np.quantile(np.abs((pixels - [x, y]) @ normal), .95) > 1.75:
        raise ValueError("straight edge deviates from the source")
    return normal, normal @ [x, y], float(np.median(widths))


def corner_geometry(vertex, previous, following, radius):
    bisector = previous + following
    bisector /= np.linalg.norm(bisector)
    half_angle = np.arccos(np.clip(previous @ following, -1, 1)) / 2
    center = vertex + bisector * radius / np.sin(half_angle)
    distance = radius / np.tan(half_angle)
    return center, vertex + previous * distance, vertex + following * distance


def corner_score(ink, vertex, previous, following, radius, width):
    center, start, end = corner_geometry(vertex, previous, following, radius)
    normals = np.linspace(start - center, end - center, 17)[2:-2]
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    _, offsets, widths = sample_stroke(ink, center + radius * normals, normals, 17)
    agreeing = np.abs(widths - width) <= 4
    if np.count_nonzero(agreeing) < len(normals) - 2:
        return np.inf
    return np.sqrt(np.mean(offsets[agreeing] ** 2))


def fit_outline(ink, shape):
    is_frame = shape["kind"] == "frame"
    edges = [fit_edge(ink, segment, is_frame and i % 2 == 0, is_frame and i % 2 == 1)
             for i, segment in enumerate(shape["edges"])]
    corners = []
    for i, (normal, offset, _) in enumerate(edges):
        prior_normal, prior_offset, _ = edges[i - 1]
        corners.append(np.linalg.solve([prior_normal, normal], [prior_offset, offset]))
    corners = np.asarray(corners)
    incoming = np.roll(corners, 1, axis=0) - corners
    outgoing = np.roll(corners, -1, axis=0) - corners
    incoming /= np.linalg.norm(incoming, axis=1)[:, None]
    outgoing /= np.linalg.norm(outgoing, axis=1)[:, None]
    width = float(np.median([edge[2] for edge in edges]))
    radii = []
    for i, bounds in enumerate(shape["corner_radius_ranges"]):
        if bounds is None:
            radii.append(None)
            continue
        scores = [(corner_score(ink, corners[i], incoming[i], outgoing[i], radius, width), radius)
                  for radius in np.arange(bounds[0], bounds[1] + .5, .5)]
        score, radius = min(scores)
        if score > 2.5:
            raise ValueError(f"corner {i + 1} deviates from the source")
        radii.append(radius)
    radius = float(np.median([r for r in radii if r is not None]))
    if is_frame:
        x, y = corners[0]
        w, h = corners[2] - corners[0]
        return "rect", dict(x=fmt(x), y=fmt(y), width=fmt(w), height=fmt(h), rx=fmt(radius)), width
    tangencies = [corner_geometry(v, a, b, radius if r is None else r)[1:]
                  for v, a, b, r in zip(corners, incoming, outgoing, radii)]
    commands = [f"M{point(tangencies[-1][1])}"]
    for (start, end), value in zip(tangencies, radii):
        r = fmt(radius if value is None else value)
        commands.extend((f"L{point(start)}", f"A{r} {r} 0 0 1 {point(end)}"))
    return "path", dict(d=" ".join(commands) + "Z"), width


def assist(image, root, annotations_path):
    annotations = json.loads(annotations_path.read_text(encoding="utf-8"))
    if annotations["image_size"] != list(image.size):
        raise ValueError("annotation size differs from the raster")
    rgba = np.asarray(image)
    ink = (rgba[..., 3] >= 128) & (rgba[..., :3].mean(axis=2) < 128)
    fitted = []
    for shape in annotations["shapes"]:
        try:
            fitted.append((shape, *fit_outline(ink, shape)))
        except (ValueError, np.linalg.LinAlgError) as error:
            print(f"{shape['kind']}: kept Standard Trace ({error})")
    if not fitted:
        return
    width, height = image.size
    defs = add(root, "defs")
    mask = add(defs, "mask", id="retain-trace", maskUnits="userSpaceOnUse",
               x="0", y="0", width=str(width), height=str(height))
    add(mask, "rect", width=str(width), height=str(height), fill="white")
    paths = [item for item in root if item is not defs]
    baseline = add(root, "g", id="standard-trace", mask="url(#retain-trace)")
    for item in paths:
        root.remove(item)
        baseline.append(item)
    for shape, tag, attributes, stroke_width in fitted:
        name = shape["kind"]
        clip = add(defs, "clipPath", id=f"{name}-visible")
        for region in shape["regions"]:
            polygon = " ".join(point(p) for p in region)
            add(clip, "polygon", points=polygon)
            add(mask, "polygon", points=polygon, fill="black")
        overlay = add(root, "g", id=name, **{"clip-path": f"url(#{name}-visible)"})
        if name == "tablet":
            add(overlay, "rect", width=str(width), height=str(height), fill="#fbfbfb")
        add(overlay, tag, **attributes, fill="#fbfbfb", stroke="#2f2e2d",
            **{"stroke-width": fmt(stroke_width)})
        print(f"{name}: replaced annotated visible regions (stroke {fmt(stroke_width)} px)")
