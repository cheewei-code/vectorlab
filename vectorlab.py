"""Offline raster-to-SVG tracing: Standard Trace (vtracer) and Precise Trace (fitted outlines)."""
import argparse
import sys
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


def precise(image):
    """Precise Trace as SVG text: the AI outline geometry, named by colour and shape type."""
    import outlines  # outlines imports primitive() from this module.
    from scene import render_scene

    measured = outlines.measure(image)
    if not measured["flat"]:
        print(f"Note: {round(measured['residual'] * 100)}% of this image is shading or gradient, which "
              "Precise Trace flattens; --mode trace keeps more of it.", file=sys.stderr)
    if not measured["outlines"]:
        return f'<svg xmlns="{SVG}" viewBox="0 0 {image.width} {image.height}"/>\n'
    scene, _ = outlines.assemble(measured, outlines.automatic_plan(measured), automatic=True)
    return render_scene(scene)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", choices=("trace", "precise", "assisted"), default="trace",
                        help="precise fits smooth curves, circles, and ellipses to flat-colour artwork")
    parser.add_argument("--annotations", type=Path, help="Vision hints for assisted mode")
    args = parser.parse_args()
    if args.mode == "assisted" and args.annotations is None:
        parser.error("assisted mode requires --annotations")
    with Image.open(args.image) as source:
        image = source.convert("RGBA")
    if args.mode == "precise":
        args.output.write_text(precise(image), encoding="utf-8")
        return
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
