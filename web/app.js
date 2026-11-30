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
const modes = new Map();
let savedConnections = [];
let saving = false;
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
  el("settings-open").disabled = value || !modes.size;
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
    : "Runs on this device.";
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

function showConnections(available, selected = connection.value) {
  modes.clear();
  connection.replaceChildren();
  const local = document.createElement("optgroup");
  const ai = document.createElement("optgroup");
  local.label = "On this device";
  ai.label = "Configured vision connections";
  for (const mode of available) {
    modes.set(mode.id, mode);
    const group = mode.detail === "AI reconstruction" ? ai : local;
    group.append(new Option(mode.label, mode.id));
  }
  connection.append(local);
  if (ai.children.length) connection.append(ai);
  connection.value = modes.has(selected) ? selected : "trace";
  describeConnection();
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
    const localModes = [...modes.values()].filter(mode => mode.detail !== "AI reconstruction");
    const aiModes = result.connections.map(({id, label}) => ({id, label, detail: "AI reconstruction"}));
    showConnections([...localModes, ...aiModes], action === "save" ? result.id : connection.value);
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
