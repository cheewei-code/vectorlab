"""Offline raster-to-SVG tracing and conservative primitive fitting."""
import argparse
from pathlib import Path
import xml.etree.ElementTree as ET

import cv2
import numpy as np
from PIL import Image
import vtracer

SVG = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG)


def add(parent, tag, **attrs):
    return ET.SubElement(parent, f"{{{SVG}}}{tag}", attrs)


def fmt(value):
    return f"{value:.2f}".rstrip("0").rstrip(".")


def point(pair):
    return " ".join(map(fmt, pair))


def fits(distance, tolerance):
    distances = np.abs(distance)
    return np.quantile(distances, 0.95) <= tolerance and distances.max() <= 2 * tolerance


def primitive(contour, tolerance):
    points = contour.reshape(-1, 2)
    if len(points) < 12 or cv2.contourArea(contour) < 80:
        return None
    (x, y), (width, height), angle = cv2.fitEllipse(contour)
    a, b = width / 2, height / 2
    if min(a, b) >= 3:
        theta = np.deg2rad(angle)
        u, v = ((points - (x, y)) @ np.array(
            [[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]]
        )).T
        # First-order distance normal to the fitted ellipse.
        implicit = (u / a) ** 2 + (v / b) ** 2 - 1
        gradient = 2 * np.hypot(u / a**2, v / b**2)
        if fits(implicit / np.maximum(gradient, 1e-6), tolerance):
            radius = (a + b) / 2
            if fits(np.linalg.norm(points - (x, y), axis=1) - radius, tolerance):
                return "circle", dict(cx=fmt(x), cy=fmt(y), r=fmt(radius))
            return "ellipse", dict(cx=fmt(x), cy=fmt(y), rx=fmt(a), ry=fmt(b),
                                   transform=f"rotate({fmt(angle)} {fmt(x)} {fmt(y)})")

    (x, y), (width, height), angle = cv2.minAreaRect(contour)
    if min(width, height) < 5:
        return None
    theta = np.deg2rad(angle)
    local = (points - (x, y)) @ np.array(
        [[np.cos(theta), -np.sin(theta)], [np.sin(theta), np.cos(theta)]]
    )
    half = np.array([width, height]) / 2
    # Search corner radii using the signed distance to a rounded box.
    best = None
    for radius in np.linspace(0, min(half) * 0.85, 36):
        q = np.abs(local) - half + radius
        distance = np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0) - radius
        if fits(distance, tolerance):
            score = np.mean(distance**2)
            if best is None or score < best[0]:
                best = score, radius
    if best is None:
        return None
    return "rect", dict(x=fmt(x - half[0]), y=fmt(y - half[1]), width=fmt(width),
                        height=fmt(height), rx=fmt(best[1]),
                        transform=f"rotate({fmt(angle)} {fmt(x)} {fmt(y)})")


def path_data(contour):
    points = cv2.approxPolyDP(contour, 0.8, True).reshape(-1, 2).astype(float)
    if len(points) < 3:
        return ""
    outgoing = np.roll(points, -1, axis=0) - points
    lengths = np.linalg.norm(outgoing, axis=1)
    directions = outgoing / lengths[:, None]
    previous = np.roll(directions, 1, axis=0)
    smooth = (previous * directions).sum(axis=1) > 0.7
    tangents = previous + directions
    tangents /= np.maximum(np.linalg.norm(tangents, axis=1, keepdims=True), 1e-6)
    commands = [f"M{point(points[0])}"]
    for i, length in enumerate(lengths):
        j = (i + 1) % len(points)
        if length > 12 or not (smooth[i] or smooth[j]):
            commands.append(f"L{point(points[j])}")
            continue
        start = tangents[i] if smooth[i] and lengths[i - 1] <= 12 else directions[i]
        end = tangents[j] if smooth[j] and lengths[j] <= 12 else directions[i]
        commands.append(f"C{point(points[i] + start * length / 3)} "
                        f"{point(points[j] - end * length / 3)} {point(points[j])}")
    return " ".join(commands) + "Z"


def smart(image, colors, tolerance):
    rgba = np.asarray(image)
    visible = rgba[:, :, 3] >= 128
    root = ET.Element(f"{{{SVG}}}svg", viewBox=f"0 0 {image.width} {image.height}")
    if visible.any():
        samples = Image.fromarray(rgba[visible, :3][None, :, :])
        quantized = samples.quantize(colors=colors, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
        palette = quantized.getpalette()
        labels = np.full(visible.shape, -1, dtype=np.int16)
        labels[visible] = np.asarray(quantized).ravel()
        for label in np.unique(labels[visible]):
            fill = "#%02x%02x%02x" % tuple(palette[3 * label:3 * label + 3])
            mask = (labels == label).astype(np.uint8)
            contours, hierarchy = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
            for i, (_, _, child, parent) in enumerate(hierarchy[0]):
                if parent != -1 or cv2.contourArea(contours[i]) < 4:
                    continue
                shape = primitive(contours[i], tolerance) if child == -1 else None
                if shape:
                    tag, attrs = shape
                    add(root, tag, fill=fill, **attrs)
                    continue
                paths = [path_data(contours[i])]
                while child != -1:
                    paths.append(path_data(contours[child]))
                    child = hierarchy[0][child][0]
                add(root, "path", fill=fill, d=" ".join(filter(None, paths)), **{"fill-rule": "evenodd"})
    return root


def trace(image):
    pixels = np.array(image)
    visible = pixels[:, :, 3] >= 128
    if not visible.any():
        return ET.Element(f"{{{SVG}}}svg", viewBox=f"0 0 {image.width} {image.height}")
    pixels[~visible] = 0
    pixels[visible, 3] = 255
    result = vtracer.convert_pixels_to_svg(
        list(Image.fromarray(pixels).getdata()), image.size,
        colormode="color", hierarchical="cutout", mode="spline",
    )
    root = ET.fromstring(result)
    root.set("viewBox", f"0 0 {image.width} {image.height}")
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", choices=("trace", "smart", "assisted"), default="trace")
    parser.add_argument("--colors", type=int, default=4, help="Smart palette size (1–16)")
    parser.add_argument("--tolerance", type=float, default=1.0, help="Smart fitting tolerance in pixels")
    parser.add_argument("--annotations", type=Path, help="Vision hints for assisted mode")
    args = parser.parse_args()
    if args.mode == "assisted" and args.annotations is None:
        parser.error("assisted mode requires --annotations")
    if not 1 <= args.colors <= 16 or not 0 < args.tolerance <= 4:
        parser.error("use 1–16 colors and a tolerance greater than 0 and at most 4 pixels")
    with Image.open(args.image) as source:
        image = source.convert("RGBA")
    if args.mode == "smart":
        root = smart(image, args.colors, args.tolerance)
    else:
        root = trace(image)
    if args.mode == "assisted" and len(root):
        from assisted import assist

        try:
            assist(image, root, args.annotations)
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(f"invalid annotations: {error}")
    args.output.write_text(ET.tostring(root, encoding="unicode") + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
