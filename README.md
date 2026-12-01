# VectorLab Phase 1

VectorLab converts flat raster illustrations to editable SVG locally. This prototype
is a command-line tool and requires Python 3.12. Installation downloads dependencies.
Conversion runs offline. The commands below apply to macOS and Linux with Python
3.12 installed. Validation was performed on Linux.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python vectorlab.py input.png trace.svg
.venv/bin/python vectorlab.py input.png smart.svg --mode smart --colors 2 --tolerance 1
```

Both modes take PNG, JPEG and WebP. Smart mode accepts a palette size from 1 to 16
and a fitting tolerance in source pixels. Begin around two colors for monochrome
art and about one pixel for tolerance. Both modes binarize alpha at 50%.
Smart mode quantizes visible colors, extracts contour hierarchies, and fits
circles, rotated ellipses and rotated rounded rectangles to isolated contours.
Its even-odd path fallback retains enclosed holes, uses line segments and cubic
curves, and avoids smoothing across detected sharp turns. SVGs use a viewBox.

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
[Smart Geometry](benchmarks/synthetic-smart.svg) · [Rendered comparison](benchmarks/synthetic-comparison.png)

The comparison shows the input, Standard Trace and Smart Geometry from top to
bottom. This fixture exercises a transparent ring, sharp corners, rounded boxes,
a divider, three dots and a rotated oval.

| Measure | Standard Trace | Smart Geometry |
| --- | ---: | ---: |
| SVG bytes | 25,104 | 3,859 |
| Paths | 10 | 3 |
| Editable primitives | 0 | 6 |
| Cubic segments | 234 | 85 |
| Alpha silhouette intersection over union | 99.57% | 97.70% |

Both renders preserve the transparent exterior and ring hole. Smart Geometry
gives the isolated oval a clean outline and uses real circles and rectangles.
VTracer follows the ring and the multi-feature frame more closely. The Smart
fallback introduces noticeable facets in the ring and slightly rounds the
divider's ends. Alpha overlap measures silhouette fidelity only, so it does
not measure color, corner placement or editability.

The current fitter treats color regions independently. Adjacent fills can show
seams, and partially occluded outlines, shared circle radii, stroke widths and
individual arc segments are not reconstructed.

## Benchmark 01

[Original PNG](benchmarks/benchmark-01.png) ·
[Standard Trace](benchmarks/benchmark-01-trace.svg) ·
[Smart Geometry](benchmarks/benchmark-01-smart.svg) ·
[Rendered comparison](benchmarks/benchmark-01-comparison.png)

The comparison shows the original, Standard Trace and Smart Geometry from
left to right. Smart Geometry used two colors and the default one-pixel
fitting tolerance.

| Measure | Standard Trace | Smart Geometry |
| --- | ---: | ---: |
| SVG bytes | 179,956 | 41,682 |
| Paths | 26 | 21 |
| Editable primitives | 0 | 5 |
| Cubic segments | 1,777 | 905 |
| Alpha silhouette intersection over union | 99.67% | 97.74% |

Smart Geometry exports the three browser buttons as circles and the two eyes
as rotated ellipses. The button radii are fitted independently. The frame,
divider and tablet remain in general paths. Standard Trace produces smoother
connected outlines, particularly along the frame and sleeve. Smart Geometry
reduces file size by about 77% and leaves small gaps between adjacent fills.
Both renders preserve the transparent exterior.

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
and Smart Geometry are available offline from the start. Use `--port` if 8765 is
already in use.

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

Refinement edits the scene that an AI connection returned. It is unavailable
for Standard Trace, Smart Geometry, and the example output, because those are
traced paths with no editable scene.

1. Generate an SVG with an AI connection.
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
instruction. Transparent areas are shown as a checkerboard. The revised scene
is validated and rendered like a generated one. If the request or validation
fails, the current result stays as it was. Copy and download stay disabled
while a candidate is waiting for review.

Prompting cannot keep edits inside the selection. Models often edit a whole
path that only partly lies inside it, so check the red highlight before
accepting. Refinement edits one area per request, it is not a chat, and history
resets when you generate again or change the image.

### Traced outlines: Claude names, VectorLab draws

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
3. The model receives the image and a list of the regions (id, colour,
   bounding box, coarse polygon) and replies only with named parts, such as
   `{"id": "left-hand", "outlines": ["o12"]}`.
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
only the regions near the selected area. The Claude API connection uses
outlines by default, a custom command or OpenAI-compatible connection opts in
with `"outlines": true`, and Codex never uses them.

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

### Add AI connections

Click **Settings** next to **Connection**. Select **Codex CLI**, **OpenAI-compatible
API**, or **Claude API**, then click **Save connection**. The new connection is
selected immediately. VectorLab saves it in the local `connections.json` file and
loads it the next time the app starts. Changes made in Settings take effect
without restarting. For API connections, enter the name of the key variable
available in the shell running VectorLab. Key values stay out of the app.

You can also edit the connection file manually, for example to add a custom
command. Replace the example model names with vision-capable models available
to your setup and remove entries you do not use.

```json
{
  "codex": {
    "label": "Codex CLI",
    "type": "codex"
  },
  "local-vision": {
    "label": "Local vision",
    "type": "openai-compatible",
    "url": "http://127.0.0.1:11434/v1/chat/completions",
    "model": "your-local-vision-model"
  },
  "openai": {
    "label": "OpenAI API",
    "type": "openai-compatible",
    "url": "https://api.openai.com/v1/chat/completions",
    "model": "your-openai-vision-model",
    "key_env": "OPENAI_API_KEY"
  },
  "claude": {
    "label": "Claude API",
    "type": "anthropic",
    "url": "https://api.anthropic.com/v1/messages",
    "model": "your-claude-vision-model",
    "key_env": "ANTHROPIC_API_KEY"
  },
  "custom-agent": {
    "label": "Custom agent",
    "type": "command",
    "command": ["/absolute/path/to/your-vectorlab-bridge"]
  }
}
```

Start or restart VectorLab with that file:

```sh
.venv/bin/python -m webapp --connections /path/to/connections.json
```

- **Codex CLI** uses a recent installed and signed-in `codex` executable. It
  runs non-interactively with a read-only sandbox.
- **Local vision** uses a server such as Ollama with an image-capable model that
  accepts OpenAI-compatible chat requests. The image stays on the machine when
  the endpoint and model both run locally.
- **Hosted APIs** use credentials from your local shell environment. The config
  stores variable names. Keep key values out of the file. Generating sends the
  selected image to that provider.
- **Custom agents** use a trusted executable or wrapper you supply. VectorLab
  sends a JSON object on stdin with `task` (`generate`, `refine`, or
  `review`), `image` (temporary PNG path of the source), `images` (a list of
  `label` and `path` entries in prompt order), `width`, `height`, `prompt`
  (including the scene schema), `timeout` (seconds before VectorLab stops the
  command), and `model` when the connection sets one. The wrapper must write
  one scene JSON object to stdout, or `{"model": "...", "scene": {...}}` to
  report the model it used, and exit successfully within `timeout`. It can use any agent that can read the
  images and return that format. Bridges written before refinement keep
  working for generation, because `image` is unchanged. A refinement sends four
  images, so a custom connection can refine only after its bridge reads every
  entry in `images` and its connection sets `"refine": true`. Codex, the
  OpenAI-compatible connections, and the Claude API support refinement without
  extra settings.

To use a Claude subscription without an API key, run the
[Claude Code bridge](bridges/claude_code.py) as a custom agent. It needs a
signed-in `claude` CLI and supports refinement and self-review. `model` chooses
the Claude model; without it, Claude Code uses its own default. The model
Claude Code reports using appears beside the connection name under the preview.

```json
"claude-code": {
  "label": "Claude (subscription)",
  "type": "command",
  "refine": true,
  "outlines": true,
  "review": 2,
  "model": "claude-opus-5-5",
  "command": ["/absolute/path/to/.venv/bin/python", "/absolute/path/to/bridges/claude_code.py"]
}
```

The app validates and renders the returned scene locally. Claude can only read
the images it is given. Rendering and scoring stay in VectorLab, and the bridge
grants Claude no shell access. Check the side-by-side preview before exporting. When a reply cannot
be read, the start and end of it are printed in the terminal running the app.
