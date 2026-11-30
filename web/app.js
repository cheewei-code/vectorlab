"use strict";

const el = id => document.getElementById(id);
const fileInput = el("file");
const connection = el("connection");
const generateButton = el("generate");
const download = el("download");
const drop = el("drop");
const original = el("original");
const vector = el("vector");
const modes = new Map();
let imageFile;
let sourceUrl;
let vectorUrl;
let svgText;
let busy = true;
let zoom = 100;

function status(message, error = false) {
  const node = el("status");
  node.textContent = message;
  node.toggleAttribute("data-error", error);
}

function setBusy(value) {
  busy = value;
  fileInput.disabled = value;
  el("sample").disabled = value;
  connection.disabled = value || !modes.size;
  generateButton.disabled = value || !imageFile || !modes.size;
}

function resetOutput() {
  if (vectorUrl) URL.revokeObjectURL(vectorUrl);
  vectorUrl = undefined;
  svgText = undefined;
  vector.hidden = true;
  vector.removeAttribute("src");
  el("vector-empty").hidden = false;
  el("filesize").textContent = "SVG";
  el("vector-count").textContent = "Output details will appear here";
  el("copy").disabled = true;
  download.removeAttribute("href");
  download.setAttribute("aria-disabled", "true");
  download.tabIndex = -1;
}

function useImage(file) {
  if (!file || file.size > 16 * 1024 * 1024 || !/\.(png|jpe?g|webp)$/i.test(file.name)) {
    status("Choose a PNG, JPEG, or WebP file up to 16 MB.", true);
    return;
  }
  if (sourceUrl) URL.revokeObjectURL(sourceUrl);
  resetOutput();
  imageFile = file;
  sourceUrl = URL.createObjectURL(file);
  original.hidden = false;
  original.src = sourceUrl;
  el("original-empty").hidden = true;
  el("filename").textContent = file.name;
  el("dimensions").textContent = "Raster";
  status("");
  setZoom(100);
  setBusy(busy);
}

function showOutput(svg, method) {
  resetOutput();
  svgText = svg;
  const blob = new Blob([svg], {type: "image/svg+xml"});
  vectorUrl = URL.createObjectURL(blob);
  vector.src = vectorUrl;
  vector.hidden = false;
  el("vector-empty").hidden = true;
  download.href = vectorUrl;
  download.download = imageFile.name.replace(/\.[^.]+$/, "") + ".svg";
  download.setAttribute("aria-disabled", "false");
  download.tabIndex = 0;
  el("copy").disabled = false;
  el("filesize").textContent = blob.size < 1000 ? `${blob.size} B` : `${(blob.size / 1000).toFixed(1)} KB`;
  const documentSvg = new DOMParser().parseFromString(svg, "image/svg+xml");
  const paths = documentSvg.querySelectorAll("path").length;
  el("vector-count").textContent = `${method} · ${paths} ${paths === 1 ? "path" : "paths"}`;
}

async function loadSample() {
  const [png, svg] = await Promise.all([fetch("/example.png"), fetch("/example.svg")]);
  if (!png.ok || !svg.ok) throw new Error("The example could not be loaded.");
  useImage(new File([await png.blob()], "illustration-example.png", {type: "image/png"}));
  connection.value = "trace";
  describeConnection();
  showOutput(await svg.text(), "Standard Trace");
}

function describeConnection() {
  const mode = modes.get(connection.value);
  if (!mode) return;
  const note = mode.detail === "AI reconstruction"
    ? "The selected connection receives your image to create an editable scene."
    : (modes.size === 2 ? "Runs on this device. See the README to add a vision connection." : "Runs on this device.");
  el("connection-note").textContent = note;
}

async function generate() {
  if (!imageFile || busy) return;
  const selected = modes.get(connection.value);
  if (!selected) return;
  setBusy(true);
  resetOutput();
  status(`Generating with ${selected.label}…`);
  try {
    const response = await fetch(`/api/generate?connection=${encodeURIComponent(selected.id)}`, {
      method: "POST", body: imageFile,
    });
    if (!response.ok) throw new Error((await response.json()).error);
    showOutput(await response.text(), selected.label);
    status("SVG ready.");
  } catch (error) {
    status(error.message || "Generation failed. Try again.", true);
  } finally {
    setBusy(false);
  }
}

function setZoom(value) {
  zoom = Math.min(300, Math.max(50, value));
  el("zoom-reset").textContent = `${zoom}%`;
  for (const image of [original, vector]) {
    image.style.setProperty("--preview-size", `${zoom * .95}%`);
    image.style.setProperty("--preview-height", `${zoom}%`);
  }
}

original.addEventListener("load", () => {
  el("dimensions").textContent = `${original.naturalWidth} × ${original.naturalHeight}`;
});
original.addEventListener("error", () => {
  imageFile = undefined;
  original.hidden = true;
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
connection.addEventListener("change", describeConnection);
generateButton.addEventListener("click", generate);
el("zoom-in").addEventListener("click", () => setZoom(zoom + 25));
el("zoom-out").addEventListener("click", () => setZoom(zoom - 25));
el("zoom-reset").addEventListener("click", () => setZoom(100));
el("copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(svgText);
    status("SVG source copied.");
  } catch {
    status("Clipboard access is unavailable. You can still download the SVG.", true);
  }
});

async function init() {
  setBusy(true);
  try {
    const response = await fetch("/api/connections");
    if (!response.ok) throw new Error("Connections could not be loaded.");
    const groups = {
      local: document.createElement("optgroup"),
      ai: document.createElement("optgroup"),
    };
    groups.local.label = "On this device";
    groups.ai.label = "Configured vision connections";
    for (const mode of await response.json()) {
      modes.set(mode.id, mode);
      const group = mode.detail === "AI reconstruction" ? groups.ai : groups.local;
      group.append(new Option(mode.label, mode.id));
    }
    connection.append(groups.local);
    if (groups.ai.children.length) connection.append(groups.ai);
    describeConnection();
    await loadSample();
  } catch (error) {
    status(error.message, true);
  } finally {
    setBusy(false);
  }
}
init();
