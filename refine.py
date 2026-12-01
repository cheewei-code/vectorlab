"""Prepare the images and metadata for refining one selected area of a scene."""
from io import BytesIO
import json
import math

from PIL import Image, ImageChops, ImageDraw, ImageFont

DEFAULT_INSTRUCTION = "Fix this area to match the original image more closely."
MAX_INSTRUCTION = 500
MAX_POINTS = 2000
PROMPT_POINTS = 48
FULL_LIMIT = 1600  # Longest side of the full images sent to the provider.
CROP_SIDE = 1024   # Longest side of the enlarged crops.
MAX_CROP_SCALE = 8
OUTLINE = (255, 0, 255, 255)
MAX_REGIONS = 4
REVIEW_CROP_SIDE = 768
REGION_BOX = (255, 140, 0)


def clean_selection(points, width, height):
    """Validate a closed polygon in source pixels and clamp it to the canvas."""
    if not isinstance(points, list) or not 3 <= len(points) <= MAX_POINTS:
        raise ValueError(f"Draw a selection outline with 3 to {MAX_POINTS} points.")
    cleaned = []
    for point in points:
        if (not isinstance(point, list) or len(point) != 2
                or not all(isinstance(value, (int, float)) and not isinstance(value, bool)
                           and math.isfinite(value) for value in point)):
            raise ValueError("Selection points must be [x, y] numbers.")
        cleaned.append((min(max(float(point[0]), 0.0), width), min(max(float(point[1]), 0.0), height)))
    area = abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(cleaned, cleaned[1:] + cleaned[:1]))) / 2
    if area < 16:
        raise ValueError("The selection is too small. Draw around a larger area.")
    return cleaned


def clean_instruction(value):
    if value is None:
        return DEFAULT_INSTRUCTION
    if not isinstance(value, str):
        raise ValueError("The instruction must be text.")
    value = " ".join(value.split())
    if len(value) > MAX_INSTRUCTION:
        raise ValueError(f"Keep the instruction under {MAX_INSTRUCTION} characters.")
    return value or DEFAULT_INSTRUCTION


def bounds(points):
    xs, ys = [x for x, _ in points], [y for _, y in points]
    return min(xs), min(ys), max(xs), max(ys)


def prompt_points(points):
    """Evenly subsample the outline so the prompt stays short."""
    if len(points) <= PROMPT_POINTS:
        return points
    step = len(points) / PROMPT_POINTS
    return [points[int(index * step)] for index in range(PROMPT_POINTS)]


def checkerboard(size, cell):
    board = Image.new("RGBA", size, (255, 255, 255, 255))
    draw = ImageDraw.Draw(board)
    for top in range(0, size[1], cell):
        for left in range((top // cell) % 2 * cell, size[0], 2 * cell):
            draw.rectangle((left, top, left + cell - 1, top + cell - 1), fill=(214, 214, 214, 255))
    return board


def flatten(image, cell=12):
    """Show transparency as a checkerboard so providers can tell it from white."""
    return Image.alpha_composite(checkerboard(image.size, cell), image)


def png(image):
    buffer = BytesIO()
    image.convert("RGB").save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def prepare(source, render, points):
    """Build the four labelled provider images and the layout the prompt describes.

    `source` and `render` are RGBA images of the same size; `points` is a cleaned
    selection polygon in source pixels.
    """
    width, height = source.size
    x0, y0, x1, y1 = bounds(points)
    pad = max(24.0, 0.35 * max(x1 - x0, y1 - y0))
    crop = (max(0, math.floor(x0 - pad)), max(0, math.floor(y0 - pad)),
            min(width, math.ceil(x1 + pad)), min(height, math.ceil(y1 + pad)))
    crop_width, crop_height = crop[2] - crop[0], crop[3] - crop[1]
    crop_scale = round(min(MAX_CROP_SCALE, CROP_SIDE / max(crop_width, crop_height)), 3)
    crop_size = (max(1, round(crop_width * crop_scale)), max(1, round(crop_height * crop_scale)))
    full_scale = round(min(1.0, FULL_LIMIT / max(width, height)), 4)
    full_size = (max(1, round(width * full_scale)), max(1, round(height * full_scale)))
    outline = [((x - crop[0]) * crop_scale, (y - crop[1]) * crop_scale) for x, y in points]
    line_width = max(2, round(crop_size[0] / 300))

    def full(image):
        return png(flatten(image if full_scale == 1 else image.resize(full_size, Image.LANCZOS)))

    def enlarged(image):
        view = flatten(image.crop(crop).resize(crop_size, Image.LANCZOS), cell=16)
        ImageDraw.Draw(view).line(outline + outline[:1], fill=OUTLINE, width=line_width, joint="curve")
        return png(view)

    images = [
        ("Image 1 - SOURCE (original illustration)", full(source)),
        ("Image 2 - CURRENT RENDER (current scene)", full(render)),
        ("Image 3 - SOURCE CROP around the selection", enlarged(source)),
        ("Image 4 - RENDER CROP around the selection", enlarged(render)),
    ]
    return images, {"crop": crop, "crop_scale": crop_scale, "full_scale": full_scale}


def scene_nodes(nodes, path="", owner="scene"):
    """Map every node to (label, own content) by id, or by position under its parent."""
    found = {}
    for index, node in enumerate(nodes, 1):
        key = node.get("id") or f"{path}/{index}"
        label = node.get("id") or f"{owner} item {index}"
        own = json.dumps({name: value for name, value in node.items() if name != "children"}, sort_keys=True)
        found[key] = (label, own)
        found.update(scene_nodes(node.get("children", []), key, node.get("id") or owner))
    return found


def scene_changes(before, after):
    """Summarize which nodes a revision added, removed, or edited, at any depth."""
    old, new = scene_nodes(before["layers"]), scene_nodes(after["layers"])
    shared = [name for name in ("definitions", "clips") if before.get(name, {}) != after.get(name, {})]
    return {
        "edited": [new[key][0] for key in new if key in old and old[key][1] != new[key][1]],
        "added": [new[key][0] for key in new if key not in old],
        "removed": [old[key][0] for key in old if key not in new],
        "shared": shared,
        "nodes": len(new),
    }


def clean_regions(regions, width, height):
    """Validate the review regions the browser chose: [x0, y0, x1, y1] boxes in source pixels."""
    if not isinstance(regions, list) or not 1 <= len(regions) <= MAX_REGIONS:
        raise ValueError(f"Send 1 to {MAX_REGIONS} review regions.")
    cleaned = []
    for box in regions:
        if (not isinstance(box, list) or len(box) != 4
                or not all(isinstance(value, (int, float)) and not isinstance(value, bool)
                           and math.isfinite(value) for value in box)):
            raise ValueError("Review regions must be [x0, y0, x1, y1] numbers.")
        x0, x1 = sorted((min(max(box[0], 0), width), min(max(box[2], 0), width)))
        y0, y1 = sorted((min(max(box[1], 0), height), min(max(box[3], 0), height)))
        x0, y0, x1, y1 = math.floor(x0), math.floor(y0), math.ceil(x1), math.ceil(y1)
        if x1 - x0 < 16 or y1 - y0 < 16:
            raise ValueError("Each review region must be at least 16 pixels wide and high.")
        cleaned.append((x0, y0, x1, y1))
    return cleaned


def ink(image):
    """How much drawn content each pixel has over white: 0 empty, 255 black."""
    white = Image.new("RGBA", image.size, (255, 255, 255, 255))
    return ImageChops.invert(Image.alpha_composite(white, image).convert("L"))


def overlay(source, render):
    """Source ink in red and render ink in blue, dark where they coincide."""
    a, b = ink(source), ink(render)
    return Image.merge("RGB", (ImageChops.invert(b), ImageChops.invert(ImageChops.lighter(a, b)),
                               ImageChops.invert(a)))


def prepare_review(source, render, regions):
    """Build the provider images for a self-review round and the layout its prompt describes.

    Full source, full render, and an overlay with the regions boxed, then a
    source crop and a render crop for each region, all sharing source pixels.
    """
    width, height = source.size
    full_scale = round(min(1.0, FULL_LIMIT / max(width, height)), 4)
    full_size = (max(1, round(width * full_scale)), max(1, round(height * full_scale)))

    def full(image):
        return image if full_scale == 1 else image.resize(full_size, Image.LANCZOS)

    marked = full(overlay(source, render))
    draw = ImageDraw.Draw(marked)
    line = max(3, round(full_size[0] / 300))
    font = ImageFont.load_default(size=max(14, round(full_size[0] / 40)))
    layout = []
    crops = []
    for index, (x0, y0, x1, y1) in enumerate(regions, 1):
        scale = round(min(MAX_CROP_SCALE, REVIEW_CROP_SIDE / max(x1 - x0, y1 - y0)), 3)
        size = (max(1, round((x1 - x0) * scale)), max(1, round((y1 - y0) * scale)))
        layout.append(((x0, y0, x1, y1), scale))
        box = [round(value * full_scale) for value in (x0, y0, x1, y1)]
        draw.rectangle(box, outline=REGION_BOX, width=line)
        draw.text((box[0] + 2 * line, box[1] + line), str(index), fill=REGION_BOX, font=font)
        for name, image in (("SOURCE", source), ("RENDER", render)):
            crops.append((f"Image {2 + 2 * index + (name == 'RENDER')} - REGION {index} {name} crop",
                          png(flatten(image.crop((x0, y0, x1, y1)).resize(size, Image.LANCZOS), cell=16))))
    images = [
        ("Image 1 - SOURCE (original illustration)", png(flatten(full(source)))),
        ("Image 2 - CURRENT RENDER (current scene)", png(flatten(full(render)))),
        ("Image 3 - OVERLAY (source red, render blue, regions boxed)", png(marked)),
        *crops,
    ]
    return images, {"regions": layout, "full_scale": full_scale}
