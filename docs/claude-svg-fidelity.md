# Making Claude produce accurate SVG

How VectorLab went from Claude scenes that were visibly wrong to scenes that
match the source as closely as a tracer, while staying editable. Everything
was measured on Benchmark 01 (`benchmarks/benchmark-01.png`, 1254 x 1254 line
art), with a mirrored and shifted copy used to rule out memorisation. Claude
ran as Claude Opus 5.5 (`claude-opus-5-5`) through the Claude Code bridge on a
subscription login.

## The result

| Version | Edge match | Fine edges | Pixel match | Time |
|---|---|---|---|---|
| Claude, drawing the scene itself | 74–82% (94% once, after review) | 25–44% | 18–67% | 30–220 s |
| Claude, copying traced points | 100% | 96.8% | 93.1% | 29 s |
| **Claude, naming parts; VectorLab draws** | **100%** | **100%** | **98.4%** | **11 s** |
| Codex, drawing the scene itself | 97.5–100% | 87–90% | 94–96% | 30–70 s |
| Standard Trace (no AI) | 100% | 98.9% | 94.0% | <1 s |

Edge match compares drawn edges at 600 px with 2 px tolerance; fine edges does
the same at the source size with 1 px tolerance; pixel match compares colour
where either image has content. The README explains each score.

## The path, step by step

### 1. Black scenes (fixed: paint defaults)

Claude and Qwen scenes came out as black squares. SVG fills any shape without
a fill in black, and models often leave fill out on outlines. The renderer now
sets `fill="none" stroke="none"` on the root, the prompts state the paint
rules, and a canvas-sized background a model adds over a transparent source is
removed. Lesson: check the renderer's defaults before blaming the model.

### 2. A score that tells the truth

Shape overlap (silhouette IoU) said 97–98% for drawings that were obviously
wrong, because the large opaque panel hides errors inside it. We added edge
match, which compares drawn lines and colour boundaries, and later fine edges,
which catches faceting and wobble that 2 px of tolerance forgives. Lesson: pick
the metric by looking at failures, and keep checking renders by eye.

### 3. Self-review loop (helped once, not reliably)

After generating, VectorLab rendered the scene, found the three regions with
the most edge differences, and sent Claude the source, the render, a red/blue
overlay, enlarged crops, and the scene, keeping a revision only if edge match
improved. One run improved from 81% to 94%; another run kept nothing. The
ceiling was Claude's own estimate of positions. The loop remains as a safety
net (`"review"` on a connection).

### 4. Finding the real cause

Codex reached 99.7% in one pass. Its event log showed it ran no commands and
used almost no reasoning: it simply placed coordinates accurately from the
image. It scored 99.9% on the mirrored copy, so it was not memorising.

We then tested Claude in five ways on both images:

| Variant | Edge match |
|---|---|
| Image through the Read tool (as before) | 77–81% |
| Image sent directly at full resolution | 75–77% |
| Full resolution, `--effort max` (14 minutes, 85k tokens) | 82% |
| Asked to measure key coordinates before drawing | 75–79% |
| **Given the traced outlines as text** | **100%** |

How the image was sent and how long Claude thought made no difference. Claude
reads what the picture shows very well but estimates positions loosely. Given
measurements, it matched the source exactly.

### 5. Copying outlines exposed the next problem

With traced polygons in the prompt, edge match was 100%, but zoomed in the
curves were faceted, the rounded window corner was cut, and the eyes were
polygons. Claude wrote every path with straight `L` segments and kept about
half of the 1,367 points it was given. A prompt asking for smooth curves would
not fix this: fitting Bezier curves to hundreds of points is numerical work
that a language model estimates rather than computes.

### 6. The fix: Claude names, VectorLab draws

The work is now split by strength (`outlines.py`, `"outlines": true`):

1. VectorLab finds the image's flat colours and traces every colour region at
   up to 4x resolution, so antialiased edges land to a fraction of a pixel.
2. It fits each region: a circle, ellipse, or rounded rectangle when one fits
   within 0.75 px, otherwise smooth cubic Bezier curves within 0.5 px
   (Schneider's algorithm).
3. Claude gets the image and a short list of regions and replies only with
   names: `{"id": "left-hand", "outlines": ["o12"]}`. (Later, the list of
   polygons was replaced by region ids drawn on a copy of the image; see
   step 8.)
4. VectorLab assembles the scene: one group per part, exact colours, regions
   painted over the holes others fill so there are no seams, and a paint order
   derived from containment rather than from the reply.

Replies became small, so generation dropped to about 10 seconds. The geometry
is exact whichever model names the parts, so the same mode can work with
weaker models.

### 7. Finishing details found by zooming in

- **Straight lines wobbled and junctions bulged.** A corner is now where the
  turning over 4 px matches the turning over 8 px (a fingertip keeps turning,
  so it stays round), and stretches of 10 px or more that stay within 0.6 px of
  a line and bend at most 3 degrees are written as exact lines. A first
  version turned gentle arcs into short lines, so the rule also requires a
  constant direction.
- **A grey outline around every shape** on a strongly antialiased image. The
  soft edge between black and white was common enough to count as a colour.
  A colour that is a blend of two others and only forms 1–2 px strips is now
  folded back into its neighbours; solid areas of such a colour are kept.

### 8. The same result with a local model (Qwen)

Turning on outlines for Qwen 3.8 27B on Ollama gave the same geometry as
Claude at once (100% edge match, 100% fine edges), because VectorLab draws it.
Two things made it slow, about two minutes per image:

- **Thinking.** Qwen spent about 4,000 tokens reasoning before answering. With
  `"reasoning_effort": "none"` the answer took seconds; `"low"` made no
  difference on Ollama.
- **The prompt.** Polygon coordinates cost about 9,000 of the 12,000 prompt
  tokens, because numbers split into many tokens, and Qwen spent 35 seconds
  just reading them. Shrinking the image did not help.

The fix was set-of-mark prompting: VectorLab draws each region's id on a copy
of the image, labels connected line work in several places, and sends only a
short list of ids, colours, and boxes. The prompt fell to 3,400 tokens.

| Model | Time per image | Edge / fine / pixel |
|---|---|---|
| Qwen 3.8 27B, local, thinking off | 19 s | 100 / 100 / 98.4 |
| Claude Opus 5.5 | 12 s | 100 / 100 / 98.4 |
| Codex | 14 s | 100 / 100 / 98.4 |

Rendering each part in its own colour showed that all three group regions
sensibly. Without thinking, Qwen's names are a little looser: once it called
the shared ink lines `browser-window-frame` instead of `line-art`. The
geometry is identical, so this only affects names.

## Lessons

The reusable version of these lessons is in [ai-in-the-loop.md](ai-in-the-loop.md).


- Measure, then look. Every fix after the first came from zooming into renders
  that already scored well.
- Use a model for what it is good at. Claude names objects and structures a
  scene well; numerical geometry belongs in code.
- Compare against a strong baseline (Codex, Standard Trace) and a control
  (the mirrored image) before concluding anything about a model.
- Keep the working path stable while experimenting: Codex's original
  model-drawn prompt stayed byte for byte the same, and remains available with
  `"outlines": false`.
- For local models, count tokens. Numbers in prompts are expensive; pictures
  with labels are cheap.

## Known limits

- Lines that touch form one region, so connected line art becomes a single
  `line-art` shape; parts are selected by their filled regions.
- Gradients and photographs have no flat regions to trace.
- Area refinement still has the model rewrite the scene JSON.
