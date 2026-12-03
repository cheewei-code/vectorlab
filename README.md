# VectorLab Phase 1

VectorLab converts flat raster illustrations to editable SVG locally. This prototype
is a command-line tool and requires Python 3.12. Installation downloads dependencies.
Conversion runs offline. The commands below apply to macOS and Linux with Python
3.12 installed. Validation was performed on Linux.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python vectorlab.py input.png trace.svg
.venv/bin/python vectorlab.py input.png precise.svg --mode precise
```

Both modes take PNG, JPEG and WebP and binarize alpha at 50%. SVGs use a viewBox.

- **Standard Trace** (`--mode trace`, the default) runs VTracer. It handles
  shading, gradients and photos best, as many small filled paths.
- **Precise Trace** (`--mode precise`) is the geometry engine behind the AI
  outline connections, without the AI. It finds the flat colours (up to 16,
  chosen automatically), traces each colour region at up to 4x for sub-pixel
  edges, and fits real circles, ellipses and rounded rectangles, smooth cubic
  curves, sharp corners and straight lines. Regions are stacked so neighbours
  meet without seams. Parts are named automatically: one group per colour
  (`fill-e63946`) holding `circle-1`, `ellipse-2`, `rect-3`, or `shape-4`.
  It suits flat illustrations, icons and logos. When an image has shading or
  gradients, it says so and suggests Standard Trace.

## Engine choice

| Engine | License | Local integration and trade-off |
| --- | --- | --- |
| VTracer | MIT | Python wheels and full-color spline output give a practical baseline. Contours are exported as paths. |
| Potrace | GPL-2.0-or-later | A mature binary tracer for monochrome contours. Limited-color art requires separately tracing and recombining color masks. |
| ImageTracerJS | Unlicense | Lightweight browser integration and color tracing. Its line and quadratic path output would still need a primitive-fitting pass. |
| OpenCV | Apache-2.0 | Offers contour hierarchy, ellipse fitting and oriented bounding boxes. SVG assembly and fit acceptance are handled by VectorLab. |

Project references [VTracer](https://github.com/visioncortex/vtracer),
[Potrace](https://potrace.sourceforge.net/),
[ImageTracerJS](https://github.com/jankovicsandras/imagetracerjs),
[OpenCV](https://github.com/opencv/opencv).

## Synthetic fixture

[Input PNG](benchmarks/synthetic.png) · [Standard Trace](benchmarks/synthetic-trace.svg) ·
[Precise Trace](benchmarks/synthetic-precise.svg) · [Rendered comparison](benchmarks/synthetic-comparison.png)

The comparison shows the input, Standard Trace and Precise Trace from top to
bottom. This fixture exercises a transparent ring, sharp corners, rounded boxes,
a divider, three dots and a rotated oval.

| Measure | Standard Trace | Precise Trace |
| --- | ---: | ---: |
| SVG bytes | 25,104 | 2,085 |
| Paths | 10 | 2 |
| Editable primitives | 0 | 7 |
| Cubic segments | 234 | 28 |
| Alpha silhouette intersection over union | 98.67% | 99.80% |

Both renders preserve the transparent exterior and ring hole. Precise Trace
exports the dots and ring as circles, the oval as a rotated ellipse, and the
boxes and divider as rounded rectangles; Standard Trace leaves the oval's
edge ragged. Silhouette overlap is measured on Chrome renders at source size.

## Benchmark 01

[Original PNG](benchmarks/benchmark-01.png) ·
[Standard Trace](benchmarks/benchmark-01-trace.svg) ·
[Precise Trace](benchmarks/benchmark-01-precise.svg) ·
[Rendered comparison](benchmarks/benchmark-01-comparison.png)

The comparison shows the original, Standard Trace and Precise Trace from left
to right.

| Measure | Standard Trace | Precise Trace |
| --- | ---: | ---: |
| SVG bytes | 179,956 | 16,893 |
| Paths | 26 | 21 |
| Editable primitives | 0 | 5 |
| Cubic segments | 1,777 | 267 |
| Edge match / fine edges / pixel match | 100 / 98.9 / 94.0 | 100 / 100 / 98.4 |

Precise Trace draws the same geometry as the AI outline connections, so it
scores the same; it exports the three browser buttons as circles and the two
eyes as ellipses, and is about a tenth of the size. It takes about a second.
What it cannot do without AI is name things: an AI connection turns
`fill-2d2c2c` and `shape-12` into `face` and `left-hand`.

## Vision-assisted experiment

[Assisted SVG](benchmarks/benchmark-01-assisted.svg) ·
[Rendered comparison](benchmarks/benchmark-01-assisted-comparison.png) ·
[Vision annotations](benchmarks/benchmark-01-annotations.json)

The comparison shows the original, Standard Trace and Assisted from left to
right. For this experiment, Codex visually identified the shapes and supplied
approximate edge locations and unobstructed replacement polygons. The CLI reads
that annotation file offline. It does not invoke a vision model or generate
annotations for new images.

```sh
.venv/bin/python vectorlab.py benchmarks/benchmark-01.png \
  benchmarks/benchmark-01-assisted.svg --mode assisted \
  --annotations benchmarks/benchmark-01-annotations.json
```

Annotations use source-image pixel coordinates. Each shape lists four sample
segments in clockwise order, starting with the top edge. Corner search ranges
start at the top-left corner and follow the same order. A null range marks a
corner without sufficient visible evidence. Replacement polygons cover only
visible areas away from overlaps.

The fitter measures stroke centers and thickness from the raster, intersects the
fitted straight edges, and searches for tangent circular arcs at visible corners.
It keeps Standard Trace when sampled edges or corners miss the fit thresholds.
The accepted frame is an SVG rounded rectangle and the tablet is an SVG path with
straight edges and circular arcs. Clipping preserves the traced hand and shirt
where they overlap the tablet. The masked baseline remains in the SVG, so this
experiment increases editability without reducing file size.

The assisted result is 181,743 bytes and has 99.61% alpha silhouette overlap
with the source. Standard Trace is 179,956 bytes and has 99.67% overlap. Rendered
pixels outside the replacement polygons and a two-pixel antialiasing margin
match Standard Trace. Small seams remain where fitted outlines meet the trace.
The external annotations have only been tested on Benchmark 01.

## Bring your own vision agent

Codex, Claude, or another vision-capable agent can inspect your image and create
a scene file. The [scene schema](scene.schema.json) describes editable shapes,
paint, and layer order. VectorLab renders the JSON locally without an AI account
or API key.

Install the requirements in the virtual environment as shown above, then try
the [Benchmark 01 scene](benchmarks/benchmark-01.scene.json):

```sh
.venv/bin/python -m scene benchmarks/benchmark-01.scene.json example.svg
```

For your own image, open this repository in your agent, give it access to the
source image, and use this prompt:

> Inspect my source image and create `scene.json` using `scene.schema.json`.
> Use the image dimensions as the canvas. Identify objects, the intended
> geometry, and which pieces overlap before drawing. Use native circles,
> ellipses, and rounded rectangles where appropriate. Use Bézier paths for
> organic shapes. Paint layers back to front and use clips where one object
> ends behind another. Leave the exterior transparent when the source does.
> Run `.venv/bin/python -m scene scene.json output.svg`. Render the SVG and
> compare it with the source, zooming in on joins and overlaps. Fix any
> visible errors you can verify and report any that remain.

Each scene node contains one of `geometry`, `children`, or `ref`. Use `children`
to group objects, `definitions` to share a primitive, and `clip` to reference
a clipping region from `clips`. The benchmark reuses one rounded rectangle for
the browser frame and its foreground bottom rim. That shared geometry keeps the
rim aligned and prevents the sleeve and wrist from interrupting the edge. Style
values inherit through groups. Paint accepts six-digit hex colors and `none`.
Fill and stroke default to `none`, unlike plain SVG, where an unpainted shape is
filled black. A shape needs a fill or stroke of its own or from a parent group
to be visible. Shape coordinates, stroke widths, and clip geometry use
source-image pixels.

The renderer validates scene structure and cross-references. Visual fidelity
still depends on the scene and the agent's ability to render and inspect it.
VectorLab does not invoke an agent or model directly in this workflow. Cloud
agents handle the source image under their own service terms. A local
vision-capable agent can use the same scene format without sending the image
to a hosted service.

## Run the web app

After installing the Python requirements, start the app from the repository:

```sh
.venv/bin/python -m webapp
```

Open `http://127.0.0.1:8765` in the browser on the same machine. Drop a PNG,
JPEG, or WebP, choose a connection, and click **Generate SVG**. You can preview
both images, zoom in, copy the SVG source, or download the file. Standard Trace
and Precise Trace are available offline from the start. The line under the
dropdown says what the selected option is best for and whether it can refine. Use `--port` if 8765 is
already in use.

To try another connection or other options on the same image, change them and
click **Regenerate SVG**. The current result stays on screen until the new one
is ready, a failed run leaves it unchanged, and **Undo** brings it back.

### Navigate the previews

The Original and Vector output previews are linked views of the same image.
Scrolling, zooming, or panning either one moves both to the same image
location, even when the two previews are different sizes. Use the **Pan** tool
to drag the image, or hold Space while dragging in **Select area** mode. Zoom
runs from 50% to 800% of the fitted size and keeps the viewed location.
**Fit** resets the zoom and centres the image.

### Fidelity score

Every output shows its scores beside its path count. All are measured in the
browser at 600 pixels on the longest side.

- **Edge match** finds the drawn edges in both images, meaning pixels where the
  color steps sharply to a neighbor, with both laid over white. It is the
  F-score of source edges found in the output (recall) and output edges that
  the source supports (precision), allowing two pixels of shift for
  antialiasing. Internal lines count as much as outlines, so a misplaced hand
  or a wrongly tilted object lowers it even inside a large opaque panel. This is
  the score Claude self-review uses to keep or discard a revision.
- **Fine edges** repeats the edge check at the original's own size, up to 1600
  pixels, with one pixel of tolerance. It shows flattened curves, cut corners,
  and wobble that the 600-pixel check forgives: on Benchmark 01 Standard Trace
  scores 98.9%, a scene copied from straight-line outlines 96.8%, and Codex
  scenes 87 to 90%.
- **Pixel match** compares the places where either image has drawn content,
  with both laid over white. It is the share of those pixels whose color matches
  the original within a small tolerance, at the same spot or up to two pixels
  away. It catches missing or misplaced lines and wrong colors.
- **Shape overlap** is the intersection over union of the opaque areas, the
  silhouette measure used in the benchmarks above. It appears only when the
  original has transparency. It barely notices errors inside an opaque shape,
  so do not use it alone to judge a drawing.

When the original has a transparent background, VectorLab removes any opaque
rectangle that a model adds over the whole canvas and says so in the status
message. A warning appears when the output still covers more than 15% of the
transparent background, for example a background drawn as a path. During
review, the summary compares edge and pixel match before and after. Use the
scores to compare outputs of the same image, not as an absolute grade. Texture
or grain in the original lowers the pixel match even for a close trace:
Standard Trace scores about 94% pixel match and 100% edge match on Benchmark 01.

Edge match has limits. Faint edges, below a step of 48 in any color channel,
are ignored. Shifts within two pixels at the scoring size, about four source
pixels on Benchmark 01, are not penalized. A thick line moved by its own width
can line its edges back up and score better than a smaller shift. Edges do not
show whether a region is filled with the right color, which pixel match covers.

### Refine a selected area

Refinement edits a scene: the one Precise Trace or an AI connection returned.
It is unavailable for Standard Trace and the example output, because those are
traced paths with no editable scene. The edit itself always needs an AI
connection, so after Precise Trace, choose an AI connection before refining.

1. Generate an SVG with Precise Trace or an AI connection.
2. Choose **Select area** and draw a closed outline around the problem on either
   preview. The outline appears on both previews and stays aligned while you
   navigate. **Clear selection** removes it. It is never part of the exported SVG.
3. Adjust the instruction if needed and click **Refine selected area**.
4. Review the candidate. **Previous** shows the accepted version, and
   **Highlight changes** marks changed pixels in blue inside the selection and
   red outside it. The summary names the scene nodes that changed.
5. **Accept** makes the candidate current. **Undo** then restores the earlier
   version. **Discard** keeps the current result.

The selected connection receives the original image, a browser render of the
current SVG, enlarged crops of both around the selection with the outline drawn
in magenta, the current scene, the selection in source-image pixels, and your
instruction. Transparent areas are shown as a checkerboard. With `"geometry": 2`
the scene is sent focused: shapes away from the selection are sent as their
ids only and restored exactly afterwards, so the reply stays short enough to
finish in time and nothing outside the selection can change. The revised scene
is validated and rendered like a generated one. If the request or validation
fails, the current result stays as it was. Copy and download stay disabled
while a candidate is waiting for review.

Prompting cannot keep edits inside the selection. Models often edit a whole
path that only partly lies inside it, so check the red highlight before
accepting. Refinement edits one area per request, it is not a chat, and history
resets when you generate again or change the image.

### Traced outlines: the model names, VectorLab draws

Claude reads what an illustration shows very well, but it places coordinates
loosely when it estimates them from the picture, and it cannot fit curves
numerically. On Benchmark 01, Claude Opus 5.5 scored 75 to 82% edge match from
the image alone, whichever way the image was sent and at any effort level.
When it copied traced points instead, it wrote straight segments and dropped
points, so curves and rounded corners came out faceted.

A connection with `"outlines": true` therefore splits the work:

1. VectorLab finds the image's flat colours, merging grain and antialiasing
   into the colour they belong to, and traces every colour region at up to 4x
   resolution, so antialiased edges land to a fraction of a pixel.
2. It fits each region: a circle, ellipse, or rounded rectangle when one fits
   within 0.75 pixels, otherwise smooth cubic Bezier curves within half a pixel.
   Corners where lines meet stay sharp: a corner turns by the same angle
   measured 4 or 8 pixels either side, while a tight curve such as a fingertip
   keeps turning. Stretches at least 10 pixels long that stay within 0.6 pixels
   of a line and change direction by at most 3 degrees are written as exact
   straight lines, and curves leave them tangentially.
3. The model receives two images, the illustration and a copy with each
   region's id drawn inside it in magenta, plus a short list of the regions
   (id, colour, bounding box, area, holes). A region running through several
   objects has its id drawn in several places and is flagged as connected
   lines. The model replies only with named parts, such as
   `{"id": "left-hand", "outlines": ["o12"]}`. Drawing the ids on the image
   (set-of-mark prompting) replaced a list of polygons and cut the prompt from
   about 12,000 to 3,400 tokens, which matters most for local models.
4. VectorLab builds the scene: one group or shape per part, in the exact
   colours. Regions are painted larger first and drawn over the holes that
   other regions fill, so neighbours never leave hairline seams; holes that
   show the transparent background stay holes. Paint order follows
   containment, whatever order the model lists the parts in.

On Benchmark 01 and a mirrored, shifted copy this gives 100% edge match, 100%
fine edges, and 97.5 to 98.5% pixel match in about 10 seconds, with parts such
as face, tablet, pointing-hand, eyes (two ellipses), and window-dots (three
circles). Regions the model leaves out go to a part named "other" with a note,
and a reply that names no traced region is an error.

Area refinement and self-review receive the region list too; a refinement gets
only the regions near the selected area. Codex and the Claude API connection use outlines by default. A custom command
or OpenAI-compatible connection opts in with `"outlines": true`. Set
`"outlines": false` to use the original model-drawn scene workflow.

Codex's measured-geometry run matched the Claude screenshot benchmark on
2026-12-01: **100.0% edge match, 100.0% fine edges, 98.4% pixel match, and
99.9% shape overlap**, in 11.23 seconds (one real Codex CLI call, no review).
The Claude screenshot provides rounded scores; it does not provide a timed
run. Codex used its CLI default model, whose resolved name is not reported.
[SVG](benchmarks/benchmark-01-codex-outlines.svg) ·
[Comparison](benchmarks/benchmark-01-codex-outlines-comparison.png) ·
[Results](benchmarks/benchmark-01-codex-outlines-results.json).

Reproduce the real provider run from the repository root:

```sh
.venv/bin/python scripts/benchmark_codex_outlines.py --output /tmp/vectorlab-codex
```

Open the generated `compare.html` in a browser. It renders source and SVG and
runs the application's scoring functions verbatim. Provider latency can vary;
these results cover Benchmark 01, not arbitrary images.

Lines that touch are one region, so in line art the connected ink (window
frame, hair, and body outline on Benchmark 01) is a single `line-art` shape,
and the lighter regions on top (face, hands, screen) are the parts you select.
Gradients and photographs have no flat regions to trace, so this mode suits
flat illustrations, icons, and line art.

### Claude self-review

A connection with `"review"` set checks its own output after generating. The
Claude API (`anthropic`) connection reviews twice by default. A custom command
such as the Claude Code bridge opts in with `"review": 1` or `2`, and also needs
`"refine": true`. Codex and OpenAI-compatible connections do not review.

1. **Generating**: the connection draws the scene with a prompt that puts source
   fidelity ahead of a short scene.
2. VectorLab validates and renders the scene, scores it, and finds up to three
   regions with the most edge differences.
3. **Reviewing 1/2**: the connection receives the source, the render, an overlay
   (source lines red, rendered lines blue, regions boxed), an enlarged source
   crop and render crop of each region with its offset and scale, and the
   current scene. It returns a corrected scene that keeps existing IDs.
4. The revision is kept only if edge match improves by at least 0.1 points.
   Otherwise the earlier version stays, and the next round starts from it.
5. **Reviewing 2/2** repeats the review from the best version so far.

The status line reports each round as kept or discarded, with edge match before
and after. **Undo** steps back through the kept versions. If a review call
fails, times out, or returns an unusable scene, the review stops and the best
valid version so far stays as the result.

Each generation call may take four minutes. Each review call may take three, and
no review round starts later than eight minutes after you click **Generate**, or
with less than a minute of that budget left. Expect one to three minutes per
review round with the Claude Code bridge.

### Configure AI connections

AI connections are configured in one place: `connections.json` in the
repository folder, or the file passed with `--connections`. The web app has no
settings screen. VectorLab reloads the file whenever it changes, so edits apply
without a restart; switch back to the browser tab and the connection list
refreshes. An edit that fails validation is reported in the terminal running
VectorLab, and the last good connections stay in use.

Start from the example, then delete the entries you do not use:

```sh
cp connections.example.json connections.json
```

`connections.json` is ignored by git because it holds local paths. Keep API key
values out of it: `key_env` names a variable in the shell that runs VectorLab.

Every entry is keyed by a connection ID (letters, numbers, and hyphens) and has
a `label` and a `type`. Any entry may also have a `description`:

| Type | For | Required | Optional |
|---|---|---|---|
| `command` | A trusted local bridge, such as the Claude Code bridge | `command` (argument list) | `model`, `refine`, `outlines`, `geometry`, `review` |
| `anthropic` | The Claude API with an API key | `url`, `model`, `key_env` | `outlines` (default on), `geometry`, `review` (default 2) |
| `codex` | The signed-in Codex CLI | | `model`, `outlines` (default on), `geometry` |
| `openai-compatible` | Ollama, LM Studio, OpenAI, and similar | `url`, `model` | `key_env`, `outlines`, `geometry`, `reasoning_effort` |

Options:

- `description`: the text shown under the Connection dropdown when this
  connection is selected. Without it, VectorLab describes the connection from
  its settings: whether it uses traced outlines, self-review, and refinement.
- `model`: the model to use. For a command it is passed to the bridge in the
  request; the Claude Code bridge passes it to `claude --model`.
- `refine`: a command bridge reads every image in `images`, so it can refine
  selected areas and self-review. Built-in types always can.
- `outlines`: VectorLab traces the image and fits the geometry, and the model
  only names the parts. See [Traced outlines](#traced-outlines-the-model-names-vectorlab-draws).
  On by default for `anthropic` and `codex`; `false` turns it off.
- `geometry`: the outline engine version, `1` (default) or `2`. Version 2
  keeps every solid colour of the source, including small details and greys a
  few levels apart, and thin lines drawn inside one colour (the creases of a
  hand); gives antialiasing slivers to the colours around them; traces shapes
  to pixel edges rather than pixel centres; and extends each region 1.5 px
  under the regions painted on top of it, so no hairline seams show between
  neighbouring colours. With version 2 the page shows three options, all on
  by default:
  - **Straighten lines and complete hidden shapes**: edges that are straight
    apart from tracing noise become exact lines that meet at exact corners,
    lines within a degree of horizontal or vertical are snapped, and nearly
    parallel lines of one shape are made parallel; rounded corners stay
    rounded, and curves that really bend, even gently,
    stay curves. A shape partly covered by others (a seat under its outline,
    the hole of a donut chart) becomes a whole rectangle, rounded rectangle,
    circle, or ellipse when one matches what is visible, and changes no
    visible pixel. Donut and pie chart slices become exact arcs and straight
    cuts, with one centre and shared radii for the whole chart.
  - **Draw rounded corners as true arcs** (with straightening): a rounded
    corner between two straight edges, or between an edge and a sharp point,
    becomes an exact circular arc that leaves both edges smoothly, when one
    fits within 0.75 px. The AI also says which parts are designed with
    round corners (a screen, a card, a chair back); there arcs may differ
    from the trace by up to 1.5 px, and alike corners of a shape share one
    radius. The AI only names the parts; VectorLab measures and draws.
  - **Draw thin bars as stroked lines**: straight bars of even width (chair
    legs, legend lines, creases) become one `<line>` with a stroke width, and
    a filled shape with a drawn outline (a seat) becomes one shape with fill
    and stroke, the outline cut out of the line art around it. Recolour
    strokes with `stroke`, not `fill`; turn the option off for fill-only
    output.

  Version 2 is on for the Claude connections in the example while it is
  proven there; Precise Trace and the other connections stay on version 1.
- `reasoning_effort`: `none`, `low`, `medium`, or `high`, sent to an
  OpenAI-compatible server. On Ollama, `none` turns off the thinking phase of
  reasoning models such as Qwen; `low` did not shorten it in our tests.
- `review`: 0 to 2 self-review rounds after generating, for `anthropic` and
  `command` connections. A command also needs `"refine": true`.

The connections in the example:

- **Claude (subscription)** runs the [Claude Code bridge](bridges/claude_code.py)
  with a signed-in `claude` CLI, so no API key is needed. Replace the two paths
  with absolute paths on your machine. The model Claude Code reports using
  appears beside the connection name under the preview. Claude only reads the
  images it is given; rendering and scoring stay in VectorLab, and the bridge
  grants no shell access.
- **Claude API** uses `ANTHROPIC_API_KEY` from your shell.
- **Codex** uses a recent installed and signed-in `codex` executable,
  non-interactively with a read-only sandbox. By default it names traced regions
  and VectorLab builds the geometry, using the same pipeline as Claude. Set
  `"outlines": false` to have Codex draw the scene itself.
- **Qwen (local)** uses Ollama with an image-capable model, with traced
  outlines and thinking turned off. The image stays on the machine when the
  endpoint and model both run locally. On Benchmark 01 and a mirrored copy it
  produces the same geometry as Claude and Codex (100% edge match, 100% fine
  edges) in about 20 seconds. With thinking on it took about two minutes; its
  part names were a little tidier, but the geometry is the same either way.
- **OpenAI API** and other hosted APIs send the image to that provider.

#### Custom command bridges

VectorLab runs the command and sends one JSON object on stdin:

- `task`: `generate`, `label`, `refine`, or `review`.
- `image`: temporary PNG path of the source; `images`: a list of `label` and
  `path` entries in prompt order.
- `width`, `height`, and `prompt`, the full instructions.
- `timeout`: seconds before VectorLab stops the command.
- `model`: present when the connection sets one.

The command must print one JSON object to stdout and exit successfully within
`timeout`: a scene for `generate`, `refine`, and `review`, or
`{"title": ..., "parts": [...]}` for `label`. It may wrap the object as
`{"model": "...", "scene": <object>}` to report the model it used. Bridges
written before refinement keep working for generation, because `image` is
unchanged. When a reply cannot be read, its start and end are printed in the
terminal running the app.
