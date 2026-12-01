"use strict";

const el = id => document.getElementById(id);
const fileInput = el("file");
const connection = el("connection");
const generateButton = el("generate");
const download = el("download");
const drop = el("drop");
const original = el("original");
const vector = el("vector");
const settings = el("settings");
const settingsChoice = el("settings-choice");
const settingsType = el("settings-type");
const diffLayer = document.querySelector("#vector-canvas .diff-layer");
const SVG_NS = "http://www.w3.org/2000/svg";
const AI = "AI reconstruction";
const ZOOMS = [0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8];
const MAX_HISTORY = 20;
const MAX_SELECTION_POINTS = 2000;
const SCORE_SIDE = 600;          // Longest side, in pixels, used to score outputs.
const MATCH_RADIUS = 2;          // Pixels of shift, at the scoring size, that still count as a match.
const FINE_SIDE = 1600;          // Longest side for the fine edge check (the source size, up to this).
const FINE_RADIUS = 1;           // Pixels of shift, at the fine size, that still count as a match.
const EDGE_STEP = 48;            // Colour step between neighbouring pixels that counts as a drawn edge.
const REVIEW_REGIONS = 3;        // Regions with the most edge differences sent to each review round.
const REVIEW_BUDGET = 480;       // Seconds from the start of generation; no review round starts after it.
const REVIEW_CALL_LIMIT = 180;   // The server's limit for one review call.
const MIN_REVIEW_TIME = 60;      // A review round needs at least this many seconds of budget left.
const MIN_GAIN = 0.001;          // A review revision is kept only if edge match rises by 0.1 points or more.
const SCORE_HELP = "Edge match: how well the drawn edges (lines and colour boundaries) line up with the "
  + "original, as the balance of missing and extra edges. Fine edges: the same check at the original's own "
  + "size (up to 1600 px) with 1 pixel of tolerance, which catches flattened curves and wobble. Pixel match: "
  + "of the pixels where either image has drawn content, the share whose colour matches the original. Shape "
  + "overlap: intersection over union of the opaque areas. Except for fine edges, all are measured at 600 px "
  + "on the longest side and allow 2 pixels of shift there.";
const modes = new Map();
// Two linked views of the same image. Each stage is sized to the image at the
// shared scale; the selection overlay's viewBox is the image in source pixels.
const panes = ["original", "vector"].map(name => {
  const canvas = el(`${name}-canvas`);
  return {canvas, stage: canvas.querySelector(".stage"), overlay: canvas.querySelector(".selection-layer"), expected: null};
});
let savedConnections = [];
let saving = false;
let imageFile;
let imageSize;          // {width, height} of the source as displayed (EXIF-oriented).
let imageToken = 0;     // Changes with the source image, so late replies are dropped.
let sourceUrl;
let displayUrl;
let downloadUrl;
let current;            // Accepted output: {svg, scene, method}. scene is null for traces.
let candidate;          // Refinement awaiting review: {svg, scene, method, changes, diff}.
let history = [];       // Earlier accepted outputs for Undo.
let showingPrevious = false;
let selection;          // Closed polygon in source pixels.
let drawing;            // Points of the outline being drawn.
let tool = "pan";
let spaceHeld = false;
let hoverPane;
let gesture;            // Active pointer gesture: pan or draw.
let busy = true;
let refining = false;
let refineProgress = "";
let refineProblem = "";
let zoom = 1;           // Relative to the fitted size.
let scale = 1;          // Screen pixels per source pixel.
let view = {x: 0, y: 0}; // Source point at the centre of both previews.
let layoutFrame = 0;
let sourceSample;       // Source pixels at the scoring size, cached per image.
let reviewLog = [];     // Every valid version from the latest self-reviewed generation: {round, output, kept}.

function status(message, error = false) {
  const node = el("status");
  node.textContent = message;
  node.toggleAttribute("data-error", error);
}

function setBusy(value) {
  busy = value;
  fileInput.disabled = value;
  el("sample").disabled = value;
  el("settings-open").disabled = value || !modes.size;
  connection.disabled = value || !modes.size;
  generateButton.disabled = value || !imageFile || !modes.size;
  updateControls();
}

/* ---------- Output, candidate, and history ---------- */

function svgUrl(svg) {
  return URL.createObjectURL(new Blob([svg], {type: "image/svg+xml"}));
}

function refreshOutput() {
  const reviewing = Boolean(candidate);
  const shown = reviewing && !showingPrevious ? candidate : current;
  if (displayUrl) URL.revokeObjectURL(displayUrl);
  displayUrl = shown ? svgUrl(shown.svg) : undefined;
  if (displayUrl) vector.src = displayUrl;
  else vector.removeAttribute("src");
  panes[1].stage.hidden = !shown || !imageSize;
  el("vector-empty").hidden = Boolean(shown);
  diffLayer.hidden = !(reviewing && !showingPrevious && el("show-changes").checked && candidate.diff);
  el("candidate-badge").hidden = !reviewing;
  el("candidate-badge").textContent = showingPrevious ? "Previous" : "Candidate";
  if (shown) {
    const size = new Blob([shown.svg]).size;
    el("filesize").textContent = size < 1000 ? `${size} B` : `${(size / 1000).toFixed(1)} KB`;
    const paths = new DOMParser().parseFromString(shown.svg, "image/svg+xml").querySelectorAll("path").length;
    el("vector-count").textContent = `${shown.method}${shown.model ? ` (${shown.model})` : ""}`
      + ` · ${paths} ${paths === 1 ? "path" : "paths"}`
      + (reviewing ? " · accept or discard to export" : "");
  } else {
    el("filesize").textContent = "SVG";
    el("vector-count").textContent = "Output details will appear here";
  }

  // Copy and download always use the accepted version, never an unreviewed candidate.
  if (downloadUrl) URL.revokeObjectURL(downloadUrl);
  downloadUrl = undefined;
  const exportable = current && !reviewing;
  if (exportable) {
    downloadUrl = svgUrl(current.svg);
    download.href = downloadUrl;
    download.download = imageFile.name.replace(/\.[^.]+$/, "") + ".svg";
    download.setAttribute("aria-disabled", "false");
    download.tabIndex = 0;
  } else {
    download.removeAttribute("href");
    download.setAttribute("aria-disabled", "true");
    download.tabIndex = -1;
  }
  el("copy").disabled = !exportable;
  showScore();
  ensureScore(current);
  ensureScore(candidate);
  layout();
  updateControls();
}

/* ---------- Fidelity score ---------- */

const percent = value => `${(value * 100).toFixed(1)}%`;

// Source pixels with the longest side at most `side`, cached per image and size.
function sourcePixels(side = SCORE_SIDE) {
  if (sourceSample?.token !== imageToken) sourceSample = {token: imageToken, sizes: new Map()};
  if (!sourceSample.sizes.has(side)) {
    const factor = Math.min(1, side / Math.max(imageSize.width, imageSize.height));
    const width = Math.max(1, Math.round(imageSize.width * factor));
    const height = Math.max(1, Math.round(imageSize.height * factor));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d", {willReadFrequently: true});
    context.drawImage(original, 0, 0, width, height);
    sourceSample.sizes.set(side, context.getImageData(0, 0, width, height));
  }
  return sourceSample.sizes.get(side);
}

// Both images laid over white, as RGB.
function overWhite(data) {
  const out = new Uint8ClampedArray(data.length / 4 * 3);
  for (let i = 0, j = 0; i < data.length; i += 4, j += 3) {
    for (let k = 0; k < 3; k += 1) out[j + k] = 255 - (255 - data[i + k]) * data[i + 3] / 255;
  }
  return out;
}

// Edge match: an F-score of source edges found in the render (recall) and
// render edges that the source supports (precision), within `radius`.
// `errors` marks the edges that have no partner.
function edgeMatch(a, b, width, height, radius) {
  const sourceEdges = edgeMap(a, width, height);
  const renderEdges = edgeMap(b, width, height);
  const nearSource = dilate(sourceEdges, width, height, radius);
  const nearRender = dilate(renderEdges, width, height, radius);
  const errors = new Uint8Array(width * height);
  let sourceCount = 0, renderCount = 0, found = 0, supported = 0;
  for (let p = 0; p < errors.length; p += 1) {
    if (sourceEdges[p]) {
      sourceCount += 1;
      if (nearRender[p]) found += 1;
      else errors[p] = 1;
    }
    if (renderEdges[p]) {
      renderCount += 1;
      if (nearSource[p]) supported += 1;
      else errors[p] = 1;
    }
  }
  const recall = sourceCount ? found / sourceCount : 1;
  const precision = renderCount ? supported / renderCount : 1;
  return {score: recall + precision ? 2 * recall * precision / (recall + precision) : 0, errors};
}

// Edge match at the source's own size with one pixel of tolerance, which
// shows flattened curves and wobble that the 600 px check forgives.
async function fineEdges(svg) {
  const {width, height, data} = sourcePixels(FINE_SIDE);
  const render = (await rasterize(svg, width, height)).getContext("2d").getImageData(0, 0, width, height).data;
  return edgeMatch(overWhite(data), overWhite(render), width, height, FINE_RADIUS).score;
}

// Mark pixels where the colour steps sharply to the right or downward neighbour.
function edgeMap(rgb, width, height) {
  const edges = new Uint8Array(width * height);
  const step = (i, j) => Math.max(Math.abs(rgb[i] - rgb[j]), Math.abs(rgb[i + 1] - rgb[j + 1]),
                                  Math.abs(rgb[i + 2] - rgb[j + 2]));
  for (let y = 0, p = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1, p += 1) {
      const i = p * 3;
      if ((x + 1 < width && step(i, i + 3) > EDGE_STEP) || (y + 1 < height && step(i, i + width * 3) > EDGE_STEP)) {
        edges[p] = 1;
      }
    }
  }
  return edges;
}

// Grow marked pixels by `radius` in every direction (a square neighbourhood).
function dilate(map, width, height, radius) {
  const across = new Uint8Array(map.length);
  const grown = new Uint8Array(map.length);
  for (let p = 0; p < map.length; p += 1) {
    if (!map[p]) continue;
    const x = p % width;
    for (let q = Math.max(0, x - radius); q <= Math.min(width - 1, x + radius); q += 1) across[p - x + q] = 1;
  }
  for (let p = 0; p < map.length; p += 1) {
    if (!across[p]) continue;
    const y = (p - p % width) / width;
    for (let q = Math.max(0, y - radius); q <= Math.min(height - 1, y + radius); q += 1) grown[p + (q - y) * width] = 1;
  }
  return grown;
}

// The windows with the most edge differences, as [x0, y0, x1, y1] boxes in source pixels.
function differenceRegions(errors, width, height) {
  const sideX = Math.min(width, Math.max(16, Math.round(Math.max(width, height) / 4)));
  const sideY = Math.min(height, Math.max(16, Math.round(Math.max(width, height) / 4)));
  const stride = width + 1;
  const sums = new Int32Array(stride * (height + 1));
  let total = 0;
  for (let y = 0; y < height; y += 1) {
    let row = 0;
    for (let x = 0; x < width; x += 1) {
      row += errors[y * width + x];
      sums[(y + 1) * stride + x + 1] = sums[y * stride + x + 1] + row;
    }
    total += row;
  }
  const starts = (size, limit) => {
    const list = [];
    for (let at = 0; at < limit - size; at += Math.max(1, Math.round(size / 2))) list.push(at);
    list.push(limit - size);
    return list;
  };
  const windows = [];
  for (const y of starts(sideY, height)) {
    for (const x of starts(sideX, width)) {
      const count = sums[(y + sideY) * stride + x + sideX] - sums[y * stride + x + sideX]
        - sums[(y + sideY) * stride + x] + sums[y * stride + x];
      windows.push({x, y, count});
    }
  }
  windows.sort((a, b) => b.count - a.count);
  const picked = [];
  const overlap = (a, b) => Math.max(0, Math.min(a.x, b.x) + sideX - Math.max(a.x, b.x))
    * Math.max(0, Math.min(a.y, b.y) + sideY - Math.max(a.y, b.y));
  for (const win of windows) {
    if (picked.length === REVIEW_REGIONS || win.count < Math.max(10, total * 0.05)) break;
    if (picked.every(other => overlap(win, other) <= 0.25 * sideX * sideY)) picked.push(win);
  }
  const factor = width / imageSize.width;
  return picked.map(({x, y}) => [x, y, x + sideX, y + sideY].map((value, index) =>
    Math.min(index % 2 ? imageSize.height : imageSize.width, Math.round(value / factor))));
}

// Compare an SVG with the source at the scoring size.
async function measure(svg, radius = MATCH_RADIUS) {
  const {width, height, data: s} = sourcePixels();
  const r = (await rasterize(svg, width, height)).getContext("2d").getImageData(0, 0, width, height).data;
  const pixels = s.length / 4;
  const a = overWhite(s);
  const b = overWhite(r);
  // True when pixel `p` of `x` matches `y` at the same spot or one pixel away,
  // so antialiasing and sub-pixel shifts are not counted as mismatches.
  const near = (x, y, p) => {
    const px = p % width, py = (p - px) / width;
    for (let dy = -radius; dy <= radius; dy += 1) {
      const qy = py + dy;
      if (qy < 0 || qy >= height) continue;
      for (let dx = -radius; dx <= radius; dx += 1) {
        const qx = px + dx;
        if (qx < 0 || qx >= width) continue;
        const i = p * 3, j = (qy * width + qx) * 3;
        if (Math.abs(x[i] - y[j]) <= 40 && Math.abs(x[i + 1] - y[j + 1]) <= 40 && Math.abs(x[i + 2] - y[j + 2]) <= 40) return true;
      }
    }
    return false;
  };
  let union = 0, overlap = 0, transparent = 0, covered = 0, content = 0, matched = 0;
  for (let p = 0; p < pixels; p += 1) {
    const solidSource = s[p * 4 + 3] >= 128;
    const solidRender = r[p * 4 + 3] >= 128;
    if (solidSource || solidRender) union += 1;
    if (solidSource && solidRender) overlap += 1;
    if (!solidSource) {
      transparent += 1;
      if (solidRender) covered += 1;
    }
    // Compare only where either image has drawn content.
    const i = p * 3;
    if (Math.min(a[i], a[i + 1], a[i + 2], b[i], b[i + 1], b[i + 2]) < 231) {
      content += 1;
      if (near(a, b, p) && near(b, a, p)) matched += 1;
    }
  }
  const edge = edgeMatch(a, b, width, height, radius);
  return {
    edges: edge.score,
    fine: await fineEdges(svg),
    pixels: content ? matched / content : 1,
    shape: transparent >= pixels * 0.01 && union ? overlap / union : null,
    covers: transparent ? covered / transparent : 0,
    regions: differenceRegions(edge.errors, width, height),
  };
}

function ensureScore(output) {
  if (!output || output.score || output.scoring || !imageSize) return;
  const token = imageToken;
  output.scoring = true;
  measure(output.svg).then(score => {
    if (token !== imageToken) return;
    output.score = score;
    showScore();
    if (output === candidate) updateRefineUI();
  }).catch(() => {}).finally(() => { output.scoring = false; });
}

function scoreText(score) {
  return `Edge match ${percent(score.edges)} · Fine edges ${percent(score.fine)} · Pixel match ${percent(score.pixels)}`
    + (score.shape === null ? "" : ` · Shape overlap ${percent(score.shape)}`);
}

function showScore() {
  const node = el("fidelity");
  const shown = candidate && !showingPrevious ? candidate : current;
  const score = shown?.score;
  node.hidden = !score;
  if (!score) return;
  const warn = score.covers > 0.15;
  node.textContent = scoreText(score)
    + (warn ? ` · Covers ${percent(score.covers)} of the transparent background` : "");
  node.title = SCORE_HELP;
  node.toggleAttribute("data-warn", warn);
}

function setCurrent(output) {
  history = [];
  current = output;
  candidate = undefined;
  showingPrevious = false;
  refineProblem = "";
  refreshOutput();
}

function resetOutput() {
  current = undefined;
  candidate = undefined;
  history = [];
  showingPrevious = false;
  refineProblem = "";
  refreshOutput();
}

function accept() {
  if (!candidate || busy) return;
  history.push(current);
  if (history.length > MAX_HISTORY) history.shift();
  current = {svg: candidate.svg, scene: candidate.scene, method: candidate.method, model: candidate.model,
             score: candidate.score};
  candidate = undefined;
  showingPrevious = false;
  refreshOutput();
  status("Revision accepted. Undo restores the previous version.");
}

function discard() {
  if (!candidate || busy) return;
  candidate = undefined;
  showingPrevious = false;
  refreshOutput();
  status("Candidate discarded. The current result is unchanged.");
}

function undo() {
  if (!history.length || candidate || busy) return;
  current = history.pop();
  refreshOutput();
  status("Restored the previous version.");
}

/* ---------- Source image ---------- */

function useImage(file) {
  if (!file || file.size > 16 * 1024 * 1024 || !/\.(png|jpe?g|webp)$/i.test(file.name)) {
    status("Choose a PNG, JPEG, or WebP file up to 16 MB.", true);
    return;
  }
  if (sourceUrl) URL.revokeObjectURL(sourceUrl);
  imageToken += 1;
  imageFile = file;
  imageSize = undefined;
  selection = undefined;
  drawing = undefined;
  gesture = undefined;
  resetOutput();
  sourceUrl = URL.createObjectURL(file);
  panes[0].stage.hidden = true;
  original.src = sourceUrl;
  el("original-empty").hidden = true;
  el("filename").textContent = file.name;
  el("dimensions").textContent = "Raster";
  status("");
  renderSelection();
  setZoom(1);
  setBusy(busy);
}

async function loadSample() {
  const [png, svg] = await Promise.all([fetch("/example.png"), fetch("/example.svg")]);
  if (!png.ok || !svg.ok) throw new Error("The example could not be loaded.");
  useImage(new File([await png.blob()], "illustration-example.png", {type: "image/png"}));
  connection.value = "trace";
  describeConnection();
  setCurrent({svg: await svg.text(), scene: null, method: "Standard Trace"});
}

function describeConnection() {
  const mode = modes.get(connection.value);
  if (!mode) return;
  const note = mode.detail === AI
    ? "The selected connection receives your image to create an editable scene."
      + (mode.refine ? "" : " It can't refine selected areas.")
    : "Runs on this device.";
  el("connection-note").textContent = note;
}

async function generate() {
  if (!imageFile || busy) return;
  const selected = modes.get(connection.value);
  if (!selected) return;
  const token = imageToken;
  const started = performance.now();
  setBusy(true);
  resetOutput();
  reviewLog = [];
  status(selected.review ? `Generating with ${selected.label} (then reviewing up to ${selected.review}×)…`
    : `Generating with ${selected.label}…`);
  try {
    const response = await fetch(`/api/generate?connection=${encodeURIComponent(selected.id)}`, {
      method: "POST", body: imageFile,
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || typeof result.svg !== "string") throw new Error(result.error);
    if (token !== imageToken) return;
    setCurrent({svg: result.svg, scene: result.scene || null, method: selected.label, model: result.model || null});
    const notes = [...(result.notes || [])];
    if (selected.review && result.scene) {
      const reviewed = await selfReview(selected, token, started);
      if (!reviewed) return;
      notes.push(...reviewed);
    }
    status(["SVG ready.", ...notes].join(" "));
  } catch (error) {
    if (token === imageToken) status(error.message || "Generation failed. Try again.", true);
  } finally {
    setBusy(false);
  }
}

// Render an SVG at the source size as base64 PNG, for the server to crop.
async function renderBase64(svg) {
  const render = await rasterize(svg, imageSize.width, imageSize.height);
  const blob = await new Promise(resolve => render.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("The current SVG could not be rendered.");
  return blobToBase64(blob);
}

// After generation, ask the connection to correct its own scene where the
// render differs most from the source. A revision replaces the best version
// only when edge match improves; a failed round ends the review and keeps the
// best version so far. Returns status notes, or null if the image changed.
async function selfReview(mode, token, started) {
  const rounds = mode.review;
  let best = current;
  best.score = await measure(best.svg);
  if (token !== imageToken) return null;
  reviewLog = [{round: 0, output: best, kept: true}];
  refreshOutput();
  const notes = [];
  const source = await blobToBase64(imageFile);
  for (let round = 1; round <= rounds; round += 1) {
    const remaining = REVIEW_BUDGET - (performance.now() - started) / 1000;
    if (remaining < MIN_REVIEW_TIME) {
      notes.push(`Review ${round}/${rounds} skipped: the ${REVIEW_BUDGET / 60}-minute budget is used up.`);
      break;
    }
    if (!best.score.regions.length) {
      notes.push("Review found no large differences to correct.");
      break;
    }
    status(`Reviewing ${round}/${rounds} with ${mode.label}…`);
    let next;
    try {
      const render = await renderBase64(best.svg);
      const response = await fetch(`/api/review?connection=${encodeURIComponent(mode.id)}`, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
          source, render, scene: best.scene, regions: best.score.regions, round,
          timeout: Math.floor(Math.min(REVIEW_CALL_LIMIT, remaining)),
        }),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok || typeof result.svg !== "string") throw new Error(result.error || "The review failed.");
      if (token !== imageToken) return null;
      next = {svg: result.svg, scene: result.scene, method: mode.label, model: result.model || best.model};
      next.score = await measure(next.svg);
    } catch (error) {
      if (token !== imageToken) return null;
      notes.push(`Review ${round}/${rounds} failed (${(error.message || "unknown error").replace(/\.$/, "")}), `
        + "so the best earlier version is kept.");
      break;
    }
    if (token !== imageToken) return null;
    const kept = next.score.edges >= best.score.edges + MIN_GAIN;
    reviewLog.push({round, output: next, kept});
    notes.push(`Review ${round}/${rounds} ${kept ? "kept" : "discarded"}: edge match `
      + `${percent(best.score.edges)} → ${percent(next.score.edges)}.`);
    if (kept) {
      history.push(best);
      best = next;
      current = next;
      refreshOutput();
    }
  }
  if (history.length) notes.push("Undo restores the earlier version.");
  return notes;
}

/* ---------- Linked navigation ---------- */

function fitScale() {
  let best = Infinity;
  for (const {canvas} of panes) {
    const width = canvas.clientWidth - 24;
    const height = canvas.clientHeight - 24;
    if (width > 0 && height > 0) best = Math.min(best, width / imageSize.width, height / imageSize.height);
  }
  return Number.isFinite(best) ? best : 1;
}

function layout() {
  if (!imageSize) return;
  scale = fitScale() * zoom;
  for (const {stage} of panes) {
    stage.style.width = `${imageSize.width * scale}px`;
    stage.style.height = `${imageSize.height * scale}px`;
  }
  applyView();
}

function scheduleLayout() {
  if (!layoutFrame) layoutFrame = requestAnimationFrame(() => { layoutFrame = 0; layout(); });
}

function viewCenter({canvas, stage}) {
  return {
    x: (canvas.scrollLeft + canvas.clientWidth / 2 - stage.offsetLeft) / scale,
    y: (canvas.scrollTop + canvas.clientHeight / 2 - stage.offsetTop) / scale,
  };
}

// Scroll every visible pane (except the one the user moved) to the shared view.
// The resulting scroll events are recognised by `expected` and not echoed back.
function applyView(except) {
  for (const pane of panes) {
    if (pane === except || pane.stage.hidden) continue;
    const {canvas, stage} = pane;
    canvas.scrollTo(view.x * scale + stage.offsetLeft - canvas.clientWidth / 2,
                    view.y * scale + stage.offsetTop - canvas.clientHeight / 2);
    pane.expected = {left: canvas.scrollLeft, top: canvas.scrollTop};
  }
}

function onScroll(pane) {
  const {canvas, expected} = pane;
  pane.expected = null;
  if (expected && Math.abs(canvas.scrollLeft - expected.left) < 1 && Math.abs(canvas.scrollTop - expected.top) < 1) return;
  if (!imageSize || pane.stage.hidden) return;
  view = viewCenter(pane);
  applyView(pane);
}

function setZoom(value) {
  zoom = Math.min(ZOOMS.at(-1), Math.max(ZOOMS[0], value));
  el("zoom-level").textContent = `${Math.round(zoom * 100)}%`;
  layout();
  updateControls();
}

function stepZoom(direction) {
  const next = direction > 0
    ? ZOOMS.find(value => value > zoom + 1e-9)
    : ZOOMS.findLast(value => value < zoom - 1e-9);
  if (next) setZoom(next);
}

function fitView() {
  if (imageSize) view = {x: imageSize.width / 2, y: imageSize.height / 2};
  setZoom(1);
}

/* ---------- Tools, panning, and drawing ---------- */

function setTool(name) {
  tool = name;
  el("tool-pan").setAttribute("aria-pressed", String(name === "pan"));
  el("tool-select").setAttribute("aria-pressed", String(name === "select"));
  updateControls();
}

function updateCursors() {
  for (const {canvas} of panes) {
    canvas.dataset.tool = tool;
    canvas.classList.toggle("has-image", Boolean(imageSize));
    canvas.classList.toggle("space-pan", spaceHeld && tool === "select");
    canvas.classList.toggle("panning", gesture?.type === "pan");
  }
}

function imagePoint(pane, event) {
  const rect = pane.stage.getBoundingClientRect();
  const clamp = (value, max) => Math.min(max, Math.max(0, value));
  return [
    clamp((event.clientX - rect.left) / rect.width * imageSize.width, imageSize.width),
    clamp((event.clientY - rect.top) / rect.height * imageSize.height, imageSize.height),
  ];
}

function polygonArea(points) {
  let total = 0;
  points.forEach(([x0, y0], index) => {
    const [x1, y1] = points[(index + 1) % points.length];
    total += x0 * y1 - x1 * y0;
  });
  return Math.abs(total) / 2;
}

function renderSelection() {
  const points = drawing || selection;
  for (const {overlay} of panes) {
    overlay.replaceChildren();
    if (!imageSize || !points) continue;
    overlay.setAttribute("viewBox", `0 0 ${imageSize.width} ${imageSize.height}`);
    overlay.setAttribute("preserveAspectRatio", "none");
    const text = points.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    for (const name of ["halo", "outline"]) {
      const shape = document.createElementNS(SVG_NS, drawing ? "polyline" : "polygon");
      shape.setAttribute("points", text);
      shape.setAttribute("class", name);
      overlay.append(shape);
    }
  }
}

function setSelection(points) {
  selection = points;
  refineProblem = "";
  renderSelection();
  updateControls();
}

function startGesture(pane, event) {
  if (!imageSize || gesture || pane.stage.hidden) return;
  if (event.pointerType === "mouse" && event.button !== 0 && event.button !== 1) return;
  const pan = tool === "pan" || spaceHeld || event.button === 1;
  if (!pan && (refining || candidate)) {
    status(refining ? "Wait for the refinement to finish before selecting another area."
      : "Accept or discard the candidate before selecting another area.");
    return;
  }
  event.preventDefault();
  pane.canvas.setPointerCapture(event.pointerId);
  if (pan) {
    gesture = {type: "pan", pane, id: event.pointerId, x: event.clientX, y: event.clientY,
               left: pane.canvas.scrollLeft, top: pane.canvas.scrollTop};
  } else {
    gesture = {type: "draw", pane, id: event.pointerId, x: event.clientX, y: event.clientY};
    drawing = [imagePoint(pane, event)];
    renderSelection();
  }
  updateCursors();
}

function moveGesture(event) {
  if (!gesture || gesture.id !== event.pointerId) return;
  event.preventDefault();
  const {pane} = gesture;
  if (gesture.type === "pan") {
    pane.canvas.scrollTo(gesture.left - (event.clientX - gesture.x), gesture.top - (event.clientY - gesture.y));
  } else if (Math.hypot(event.clientX - gesture.x, event.clientY - gesture.y) >= 3
             && drawing.length < MAX_SELECTION_POINTS) {
    gesture.x = event.clientX;
    gesture.y = event.clientY;
    drawing.push(imagePoint(pane, event));
    renderSelection();
  }
}

function endGesture(event, commit) {
  if (!gesture || gesture.id !== event.pointerId) return;
  const finished = gesture;
  gesture = undefined;
  if (finished.type === "draw") {
    const points = drawing;
    drawing = undefined;
    if (commit && points.length >= 3 && polygonArea(points) >= 16) {
      setSelection(points);  // The polygon closes back to its first point.
      status("Area selected.");
    } else {
      renderSelection();
      if (commit) status("Draw around a larger area to select it.");
    }
  }
  updateCursors();
}

function isTyping(target) {
  return target instanceof HTMLElement
    && (target.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName));
}

/* ---------- Refinement ---------- */

function refinementBlocker() {
  const mode = modes.get(connection.value);
  if (!current) return "Generate an SVG, then use Select area to draw around anything that needs fixing.";
  if (!current.scene) {
    return "Refinement edits an AI scene. Standard Trace, Smart Geometry, and the example output are "
      + "traced paths without one, so generate with an AI connection first.";
  }
  if (!mode || mode.detail !== AI) return "Choose an AI connection to refine this result.";
  if (!mode.refine) {
    return `${mode.label} can't refine selected areas. A custom command needs a bridge that reads `
      + "every attached image and \"refine\": true in connections.json.";
  }
  if (!selection) return "Use Select area to draw around the part that needs fixing.";
  return "";
}

function describeReview() {
  const {changes, diff, method} = candidate;
  el("review-detail").textContent = `from ${method.replace(/ refinement$/, "")}.`;
  const lines = [];
  if (changes) {
    const names = (label, list) => list.length
      ? `${label} ${list.slice(0, 4).join(", ")}${list.length > 4 ? ` and ${list.length - 4} more` : ""}` : "";
    const parts = [names("edited", changes.edited), names("added", changes.added), names("removed", changes.removed)]
      .filter(Boolean);
    if (changes.shared.length) parts.push(`changed shared ${changes.shared.join(" and ")}`);
    const text = parts.join("; ");
    lines.push(text ? `Layers: ${text}.` : "No layer changes.");
  }
  let warn = false;
  if (diff) {
    const changed = diff.inside + diff.outside;
    if (!changed) {
      lines.push("No visible change.");
    } else {
      const share = diff.area ? Math.max(0.1, Math.round(diff.inside / diff.area * 1000) / 10) : 0;
      lines.push(`About ${share}% of the selected area changed (blue).`);
      if (diff.outside) {
        const outside = Math.max(1, Math.round(diff.outside / changed * 100));
        warn = diff.outside > 25 && diff.outside / changed > 0.02;
        lines.push(`${outside}% of the changed pixels are outside the selection (red).`);
      } else {
        lines.push("Nothing changed outside the selection.");
      }
    }
  }
  if (current?.score && candidate.score) {
    lines.push(`Edge match ${percent(current.score.edges)} → ${percent(candidate.score.edges)}, `
      + `pixel match ${percent(current.score.pixels)} → ${percent(candidate.score.pixels)}.`);
  }
  el("review-changes").textContent = lines.join(" ");
  el("review-changes").toggleAttribute("data-warn", warn);
}

function updateRefineUI() {
  const note = el("refine-note");
  const reviewing = Boolean(candidate);
  const blocker = reviewing ? "" : refinementBlocker();
  el("review").hidden = !reviewing;
  if (reviewing) describeReview();
  el("refine-form").hidden = reviewing || Boolean(blocker);
  el("refine-button").disabled = busy;
  el("refine-instruction").disabled = refining;
  let message = "";
  let error = false;
  if (refining) {
    message = refineProgress;
  } else if (refineProblem && !reviewing) {
    message = refineProblem;
    error = true;
  } else if (!reviewing) {
    message = blocker || `The original, the current output, close-ups of the selected area, and the current `
      + `scene go to ${modes.get(connection.value).label}. Changes outside the selection are flagged for review, not prevented.`;
  }
  note.textContent = message;
  note.toggleAttribute("data-error", error);
}

function updateControls() {
  const ready = Boolean(imageSize);
  el("tool-pan").disabled = !ready;
  el("tool-select").disabled = !ready;
  el("clear-selection").disabled = !selection || refining;
  el("zoom-out").disabled = !ready || zoom <= ZOOMS[0];
  el("zoom-in").disabled = !ready || zoom >= ZOOMS.at(-1);
  el("zoom-fit").disabled = !ready;
  el("undo").disabled = busy || !history.length || Boolean(candidate);
  el("accept").disabled = busy;
  el("discard").disabled = busy;
  el("show-candidate").setAttribute("aria-pressed", String(!showingPrevious));
  el("show-previous").setAttribute("aria-pressed", String(showingPrevious));
  updateCursors();
  updateRefineUI();
}

function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
    reader.onerror = () => reject(new Error("The image could not be read."));
    reader.readAsDataURL(blob);
  });
}

// Draw an SVG at an exact pixel size with the browser's own renderer.
async function rasterize(svg, width, height) {
  const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
  if (doc.querySelector("parsererror")) throw new Error("The current SVG could not be read.");
  doc.documentElement.setAttribute("width", width);
  doc.documentElement.setAttribute("height", height);
  const url = svgUrl(new XMLSerializer().serializeToString(doc));
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    canvas.getContext("2d", {willReadFrequently: true}).drawImage(image, 0, 0, width, height);
    return canvas;
  } finally {
    URL.revokeObjectURL(url);
  }
}

// Pixel-compare two versions and paint changed pixels: blue inside the
// selection, red outside it. A two-pixel margin absorbs antialiasing.
async function compareOutputs(beforeSvg, afterSvg, area) {
  const factor = Math.min(1, 1200 / Math.max(imageSize.width, imageSize.height));
  const width = Math.max(1, Math.round(imageSize.width * factor));
  const height = Math.max(1, Math.round(imageSize.height * factor));
  const [before, after] = await Promise.all([rasterize(beforeSvg, width, height), rasterize(afterSvg, width, height)]);
  const mask = document.createElement("canvas");
  mask.width = width;
  mask.height = height;
  const pen = mask.getContext("2d", {willReadFrequently: true});
  pen.beginPath();
  area.forEach(([x, y], index) => (index ? pen.lineTo : pen.moveTo).call(pen, x * factor, y * factor));
  pen.closePath();
  pen.fill();
  pen.lineWidth = 4;
  pen.lineJoin = "round";
  pen.stroke();
  const a = before.getContext("2d").getImageData(0, 0, width, height).data;
  const b = after.getContext("2d").getImageData(0, 0, width, height).data;
  const m = pen.getImageData(0, 0, width, height).data;
  const marks = new ImageData(width, height);
  const result = {inside: 0, outside: 0, area: 0};
  for (let i = 0; i < a.length; i += 4) {
    const within = m[i + 3] > 127;
    if (within) result.area += 1;
    const alpha = Math.max(a[i + 3], b[i + 3]);
    if (alpha < 8) continue;
    const color = Math.max(Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2]));
    if (Math.max(Math.abs(a[i + 3] - b[i + 3]), color * alpha / 255) <= 40) continue;
    if (within) {
      result.inside += 1;
      marks.data.set([39, 79, 216, 150], i);
    } else {
      result.outside += 1;
      marks.data.set([220, 38, 38, 235], i);
    }
  }
  diffLayer.width = width;
  diffLayer.height = height;
  diffLayer.getContext("2d").putImageData(marks, 0, 0);
  return result;
}

async function refineSelection() {
  const mode = modes.get(connection.value);
  if (busy || candidate || refinementBlocker()) return;
  const token = imageToken;
  const base = current;
  const area = selection.map(point => [...point]);
  refining = true;
  refineProblem = "";
  refineProgress = "Rendering the current SVG…";
  setBusy(true);
  status(`Refining with ${mode.label}…`);
  try {
    const [source, renderData] = await Promise.all([blobToBase64(imageFile), renderBase64(base.svg)]);
    refineProgress = `Sending the selected area to ${mode.label}. This can take a few minutes…`;
    updateRefineUI();
    const response = await fetch(`/api/refine?connection=${encodeURIComponent(mode.id)}`, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        source, render: renderData, scene: base.scene, selection: area,
        instruction: el("refine-instruction").value,
      }),
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || typeof result.svg !== "string") throw new Error(result.error || "Refinement failed.");
    if (token !== imageToken || current !== base) return;
    refineProgress = "Comparing the candidate with the current version…";
    updateRefineUI();
    const next = {svg: result.svg, scene: result.scene, method: `${mode.label} refinement`, model: result.model || null,
                  changes: result.changes};
    next.diff = await compareOutputs(base.svg, next.svg, area);
    candidate = next;
    showingPrevious = false;
    status(["Candidate ready. Compare it with the previous version, then accept or discard it.",
            ...(result.notes || [])].join(" "));
  } catch (error) {
    if (token === imageToken) {
      refineProblem = `${error.message || "Refinement failed."} Your current result is unchanged.`;
      status(refineProblem, true);
    }
  } finally {
    refining = false;
    refineProgress = "";
    setBusy(false);
    refreshOutput();
  }
}

/* ---------- Events ---------- */

original.addEventListener("load", () => {
  imageSize = {width: original.naturalWidth, height: original.naturalHeight};
  el("dimensions").textContent = `${imageSize.width} × ${imageSize.height}`;
  panes[0].stage.hidden = false;
  view = {x: imageSize.width / 2, y: imageSize.height / 2};
  renderSelection();
  refreshOutput();
});
original.addEventListener("error", () => {
  imageFile = undefined;
  imageSize = undefined;
  panes[0].stage.hidden = true;
  el("original-empty").hidden = false;
  setBusy(busy);
  status("This image could not be opened.", true);
});
fileInput.addEventListener("change", () => {
  if (fileInput.files.length) useImage(fileInput.files[0]);
  fileInput.value = "";
});
drop.addEventListener("dragover", event => {
  event.preventDefault();
  if (!busy) drop.classList.add("active");
});
drop.addEventListener("dragleave", () => drop.classList.remove("active"));
drop.addEventListener("drop", event => {
  event.preventDefault();
  drop.classList.remove("active");
  if (!busy) useImage(event.dataTransfer.files[0]);
});
el("sample").addEventListener("click", async () => {
  setBusy(true);
  try {
    await loadSample();
  } catch (error) {
    status(error.message, true);
  } finally {
    setBusy(false);
  }
});
connection.addEventListener("change", () => {
  describeConnection();
  refineProblem = "";
  updateControls();
});
generateButton.addEventListener("click", generate);
el("zoom-in").addEventListener("click", () => stepZoom(1));
el("zoom-out").addEventListener("click", () => stepZoom(-1));
el("zoom-fit").addEventListener("click", fitView);
el("tool-pan").addEventListener("click", () => setTool("pan"));
el("tool-select").addEventListener("click", () => setTool("select"));
el("clear-selection").addEventListener("click", () => {
  if (refining) return;
  setSelection(undefined);
  status("Selection cleared.");
});
el("refine-form").addEventListener("submit", event => {
  event.preventDefault();
  refineSelection();
});
el("accept").addEventListener("click", accept);
el("discard").addEventListener("click", discard);
el("undo").addEventListener("click", undo);
el("show-candidate").addEventListener("click", () => { showingPrevious = false; refreshOutput(); });
el("show-previous").addEventListener("click", () => { showingPrevious = true; refreshOutput(); });
el("show-changes").addEventListener("change", refreshOutput);
el("copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(current.svg);
    status("SVG source copied.");
  } catch {
    status("Clipboard access is unavailable. You can still download the SVG.", true);
  }
});
for (const pane of panes) {
  const {canvas} = pane;
  canvas.addEventListener("scroll", () => onScroll(pane), {passive: true});
  canvas.addEventListener("pointerdown", event => startGesture(pane, event));
  canvas.addEventListener("pointermove", moveGesture);
  canvas.addEventListener("pointerup", event => endGesture(event, true));
  canvas.addEventListener("pointercancel", event => endGesture(event, false));
  canvas.addEventListener("lostpointercapture", event => endGesture(event, false));
  canvas.addEventListener("pointerenter", () => { hoverPane = pane; });
  canvas.addEventListener("pointerleave", () => { if (hoverPane === pane) hoverPane = undefined; });
  canvas.addEventListener("dragstart", event => event.preventDefault());
  canvas.addEventListener("auxclick", event => event.preventDefault());
  new ResizeObserver(scheduleLayout).observe(canvas);
}
// Hold Space over a preview to pan temporarily, unless typing in a field.
document.addEventListener("keydown", event => {
  if (event.code !== "Space" || isTyping(event.target) || settings.open) return;
  if (!spaceHeld && !hoverPane) return;
  event.preventDefault();
  if (!spaceHeld) {
    spaceHeld = true;
    updateCursors();
  }
});
document.addEventListener("keyup", event => {
  if (event.code !== "Space" || !spaceHeld) return;
  event.preventDefault();
  spaceHeld = false;
  updateCursors();
});
window.addEventListener("blur", () => {
  spaceHeld = false;
  updateCursors();
});

function showConnections(available, selected = connection.value) {
  modes.clear();
  connection.replaceChildren();
  const local = document.createElement("optgroup");
  const ai = document.createElement("optgroup");
  local.label = "On this device";
  ai.label = "Configured vision connections";
  for (const mode of available) {
    modes.set(mode.id, mode);
    const group = mode.detail === AI ? ai : local;
    group.append(new Option(mode.label, mode.id));
  }
  connection.append(local);
  if (ai.children.length) connection.append(ai);
  connection.value = modes.has(selected) ? selected : "trace";
  describeConnection();
  updateControls();
}

const providerDefaults = {
  codex: {label: "Codex", note: "Uses the Codex CLI installed and signed in on this Mac."},
  "openai-compatible": {
    label: "Local vision",
    url: "http://127.0.0.1:11434/v1/chat/completions",
    note: "Use a local vision server or enter your hosted provider’s endpoint.",
  },
  anthropic: {
    label: "Claude",
    url: "https://api.anthropic.com/v1/messages",
    key_env: "ANTHROPIC_API_KEY",
    note: "Uses your Anthropic API account.",
  },
  command: {note: "Edit this custom command in your local connections file."},
};

function fillSettings(config) {
  settingsType.value = config.type;
  const api = ["openai-compatible", "anthropic"].includes(config.type);
  const command = config.type === "command";
  for (const [id, field] of [["label", "label"], ["url", "url"], ["key", "key_env"], ["model", "model"]]) {
    el(`settings-${id}`).value = config[field] || "";
  }
  settingsType.disabled = command;
  el("settings-label").disabled = command;
  el("settings-model").disabled = command;
  el("settings-model").required = api;
  el("settings-model").placeholder = api ? "Vision-capable model ID" : "Optional";
  el("settings-endpoint").hidden = !api;
  el("settings-url").required = api;
  el("settings-url").disabled = !api;
  el("settings-key").disabled = !api;
  el("settings-key").required = config.type === "anthropic";
  el("settings-provider-note").textContent = providerDefaults[config.type].note;
  el("settings-status").textContent = "";
  el("settings-remove").hidden = command || !settingsChoice.value;
  el("settings-save").disabled = command;
}

function chooseSettings() {
  const chosen = savedConnections.find(config => config.id === settingsChoice.value);
  fillSettings(chosen || {type: "codex", ...providerDefaults.codex});
}

el("settings-open").addEventListener("click", async () => {
  el("settings-open").disabled = true;
  try {
    const response = await fetch("/api/settings");
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    savedConnections = result;
    settingsChoice.replaceChildren(
      new Option("Add a connection", ""),
      ...savedConnections.map(config => new Option(config.label, config.id)),
    );
    chooseSettings();
    settings.showModal();
  } catch (error) {
    status(error.message, true);
  } finally {
    el("settings-open").disabled = busy;
  }
});
el("settings-close").addEventListener("click", () => { if (!saving) settings.close(); });
settings.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
settingsChoice.addEventListener("change", chooseSettings);
settingsType.addEventListener("change", () => {
  fillSettings({type: settingsType.value, ...providerDefaults[settingsType.value]});
});

async function writeSettings(action) {
  if (saving) return;
  const data = {action, id: settingsChoice.value || null};
  if (action === "save") {
    data.connection = {
      type: settingsType.value,
      label: el("settings-label").value,
      url: el("settings-url").value,
      model: el("settings-model").value,
      key_env: el("settings-key").value,
    };
  }
  saving = true;
  el("settings-save").disabled = true;
  el("settings-remove").disabled = true;
  const errorMessage = el("settings-status");
  errorMessage.textContent = "";
  try {
    const response = await fetch("/api/settings", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    // Reload the list so each connection's refinement support stays accurate.
    const listing = await fetch("/api/connections");
    if (!listing.ok) throw new Error("Connections could not be reloaded.");
    showConnections(await listing.json(), action === "save" ? result.id : connection.value);
    settings.close();
    status(action === "save" ? "Connection saved and selected." : "Connection removed.");
  } catch (error) {
    if (settings.open) errorMessage.textContent = error.message;
    else status(error.message, true);
  } finally {
    saving = false;
    el("settings-save").disabled = settingsType.value === "command";
    el("settings-remove").disabled = false;
  }
}

el("settings-form").addEventListener("submit", event => {
  event.preventDefault();
  writeSettings("save");
});
el("settings-remove").addEventListener("click", () => writeSettings("remove"));

async function init() {
  setBusy(true);
  try {
    const response = await fetch("/api/connections");
    if (!response.ok) throw new Error("Connections could not be loaded.");
    showConnections(await response.json());
    await loadSample();
  } catch (error) {
    status(error.message, true);
  } finally {
    setBusy(false);
  }
}
init();
