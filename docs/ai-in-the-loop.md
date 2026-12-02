# AI in the loop: let the model decide, let code execute

A design note for anyone, person or AI agent, adding AI features to VectorLab
or building something similar. It summarises what changed in SVG generation
and turns it into rules to reuse. The full story with every measurement is in
[claude-svg-fidelity.md](claude-svg-fidelity.md).

## Before and after

**Before: the model did the drawing.** It looked at the image and wrote the
whole scene, including every coordinate and curve.

**After: the model only names things; VectorLab draws.** Code traces the
regions and fits exact geometry. The model replies with a short list such as
`"face": ["o18"], "eyes": ["o28", "o29"]`, and code assembles the scene.

| Job | Before | After |
|---|---|---|
| Find each colour region and its exact edge | Model, by eye | Code: tracing at up to 4x with antialiasing |
| Smooth curves, circles, ellipses, sharp corners, straight lines | Model, by guessing | Code: curve and primitive fitting |
| Paint order and exact colours | Model | Code: containment rules and measured colours |
| Say what each region is and group it into parts | Model | **Model** |
| Title of the drawing | Model | **Model** |

Results on Benchmark 01 (edge match / fine edges / pixel match):

| | Before | After |
|---|---|---|
| Claude Opus 5.5 | 74–82 / 25–44 / 18–67, 30–220 s | 100 / 100 / 98.4, 12 s |
| Qwen 3.8 27B (local) | black squares, then 40 pixel match | 100 / 100 / 98.4, 19 s |
| Codex | 97.5–100 / 87–90 / 94–96 | 100 / 100 / 98.4, 14 s |

Every model now produces the same geometry; they differ only in how tidy the
part names are and how fast they answer.

## Why the model was bad at the old job

- **Models cannot read exact positions from an image.** Claude recognised
  everything correctly but placed lines several pixels off. More thinking time
  and different image sizes did not help.
- **Models cannot compute curves.** Given exact traced points to copy, Claude
  wrote straight segments and dropped half the points. Fitting a curve
  through hundreds of points is numerical work that a model estimates.
- **Numbers are expensive.** Coordinates split into many tokens: polygons were
  about 9,000 of a 12,000-token prompt, which made a local model slow.

## What the model is still for

Understanding, not measurement:

- Naming and grouping regions into parts a designer would select.
- Area edits from an instruction ("make the smile bigger"). Today the model
  still rewrites scene JSON here; the better shape is for it to describe the
  change and for code to apply it exactly.
- Recognising intent. The first case: with geometry 2 the label reply may
  list `"round_corners"`, the parts designed with round corners (a screen, a
  chair back). The model only names them; code finds each corner, fits the
  circle tangent to both edges, and draws an exact arc, allowing 1.5 px
  from the trace in those parts instead of 0.75 px, with one shared radius
  for alike corners.
- Future: deciding where shared line art splits between objects, and more
  intent (a perfect circle, parallel lines, real text).

Without the model the geometry is the same but anonymous: Precise Trace runs
this exact pipeline with no AI and scores the same, naming parts only by
colour and shape type (`fill-2d2c2c`, `circle-1`). The model turns those into
`face`, `left-hand`, and `tablet-screen`.

## Rules for the next feature

1. **Split the task by strength.** Ask of each step: is it judgement (what is
   this, what does the user mean) or measurement (where, how big, which
   colour)? Judgement goes to the model; measurement and geometry go to code.
2. **Keep the model's reply small and checkable.** Prefer ids and choices
   (`"outlines": ["o12"]`) to free-form coordinates. Code validates the reply,
   ignores unknown ids, and puts anything unnamed in a fallback such as
   `other` instead of failing.
3. **Give the model pictures with labels, not lists of numbers.** Drawing
   region ids on the image (set-of-mark prompting) cut the prompt from about
   12,000 to 3,400 tokens with better naming. Flag tricky cases in the text,
   such as "connected lines of several objects".
4. **Make every model interchangeable.** If code owns the hard part, a fast or
   local model can do the model's part. Turn off a reasoning model's thinking
   when the task is simple (`"reasoning_effort": "none"` on Ollama).
5. **Measure with a score that matches what people see,** and keep looking at
   zoomed renders. Shape overlap said 98% for wrong drawings; fine edges
   caught faceting that edge match forgave; the grey outline and bulging
   junctions were found only by zooming in.
6. **Compare with a baseline and a control.** Codex and Standard Trace showed
   what was possible; a mirrored copy ruled out memorisation.
7. **Test the model's real behaviour before building around it.** The event
   log showed Codex used no tools; a five-way experiment showed Claude's limit
   was positional accuracy, not effort or image size. Each finding changed the
   design.
8. **Keep a working path stable while experimenting,** and keep the old
   behaviour available behind a setting (`"outlines": false`).
