"""Render a validated, provider-neutral VectorLab scene as editable SVG."""
import argparse
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from jsonschema import Draft202012Validator, ValidationError

SVG = "http://www.w3.org/2000/svg"
SCHEMA = Path(__file__).with_name("scene.schema.json")
ET.register_namespace("", SVG)


def element(parent, tag, attributes):
    return ET.SubElement(parent, f"{{{SVG}}}{tag}", {key: str(value) for key, value in attributes.items()})


def geometry(parent, shape, attributes):
    return element(parent, shape["type"], {
        **{key: value for key, value in shape.items() if key != "type"},
        **attributes,
    })


def render_scene(scene):
    Draft202012Validator(json.loads(SCHEMA.read_text(encoding="utf-8"))).validate(scene)
    root = ET.Element(f"{{{SVG}}}svg", viewBox=f"0 0 {scene['width']} {scene['height']}")
    definitions = scene.get("definitions", {})
    clips = scene.get("clips", {})
    identifiers = set()

    def register(identifier):
        if identifier in identifiers:
            raise ValueError(f"duplicate SVG identifier {identifier!r}")
        identifiers.add(identifier)

    def render_layer(parent, layer):
        attributes = dict(layer.get("style", {}))
        # Layer IDs are labels nothing references, so a clash drops the label
        # instead of rejecting the scene. Definitions and clips stay strict.
        if "id" in layer and layer["id"] not in identifiers:
            register(layer["id"])
            attributes["id"] = layer["id"]
        if "clip" in layer:
            clip = layer["clip"]
            if clip not in clips:
                raise ValueError(f"unknown clip {clip!r}")
            attributes["clip-path"] = f"url(#{clip})"
        if "rotate" in layer:
            angle, x, y = layer["rotate"]
            attributes["transform"] = f"rotate({angle} {x} {y})"
        if "children" in layer:
            group = element(parent, "g", attributes)
            for child in layer["children"]:
                render_layer(group, child)
        elif "ref" in layer:
            reference = layer["ref"]
            if reference not in definitions:
                raise ValueError(f"unknown geometry reference {reference!r}")
            element(parent, "use", {**attributes, "href": f"#{reference}"})
        else:
            geometry(parent, layer["geometry"], attributes)

    if "title" in scene:
        register("scene-title")
        root.set("role", "img")
        root.set("aria-labelledby", "scene-title")
        element(root, "title", {"id": "scene-title"}).text = scene["title"]
    if definitions or clips:
        defs = element(root, "defs", {})
        for identifier, shape in definitions.items():
            register(identifier)
            geometry(defs, shape, {"id": identifier})
        for identifier, shapes in clips.items():
            register(identifier)
            clip = element(defs, "clipPath", {"id": identifier})
            for shape in shapes:
                geometry(clip, shape, {})
    for layer in scene["layers"]:
        render_layer(root, layer)
    ET.indent(root)
    return ET.tostring(root, encoding="unicode") + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.scene.resolve() == args.output.resolve():
        parser.error("use separate paths for the scene and the SVG")
    try:
        scene = json.loads(args.scene.read_text(encoding="utf-8"))
        svg = render_scene(scene)
        args.output.write_text(svg, encoding="utf-8")
    except ValidationError as error:
        location = ".".join(map(str, error.absolute_path)) or "scene"
        parser.error(f"{location}: {error.message}")
    except (OSError, ValueError, RecursionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
