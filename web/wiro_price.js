// Shows a Wiro node's price on its title bar before it runs, and what the
// run cost afterwards. Prices come from the Wiro AI catalog (the model's
// pricing tiers for the selected settings), served by this pack at
// /wiro/prices. The figures are in USD, after a discount that is open to
// everyone; the cost after a run is the amount Wiro reported for that task.
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const SKIP = new Set(["WiroApiKey"]);
const COUNT_KEYS = ["samples", "n", "numImages", "num_images", "maxImages", "max_images", "numberOfImages", "outputs"];
// The fields that hold a run's input images. A mask or a markup image is not one of them.
const IMAGE_FIELDS = ["inputImage", "inputImageUrl", "inputImageMultiple", "inputImageUrlMultiple"];
// Wiro Run Model inputs that say which files a run gets.
const FILE_SETTINGS = ["parameters", "image_field", "image_2_field", "audio_field", "video_field"];
const MUTED = 2;
const BYPASSED = 4;
// A page can stay open for days and a discount can end on any of them, so the prices are asked for again
// every hour. While the server has only an old copy of the catalog (current: false), the page asks sooner,
// each time after twice as long.
const PRICES_LAST_MS = 3600 * 1000;
const FIRST_WAIT_MS = 30 * 1000;
let prices = null;
let wait = FIRST_WAIT_MS;
let askAt = 0;

async function loadPrices() {
  askAt = Date.now() + wait;
  wait = Math.min(wait * 2, PRICES_LAST_MS);
  try {
    const response = await api.fetchApi("/wiro/prices");
    if (!response.ok) return;
    prices = await response.json();
    if (prices.current === false) return;
    wait = FIRST_WAIT_MS;
    askAt = Date.now() + PRICES_LAST_MS;
  } catch (error) {
    console.warn("[Wiro] could not load prices", error);
  }
}

function usd(value) {
  if (!Number.isFinite(value)) return "";
  if (value >= 1) return `$${value.toFixed(2)}`;
  if (value >= 0.01) return `$${value.toFixed(3).replace(/0$/, "")}`;
  return `$${Number(value.toPrecision(2))}`;
}

// The slot of an input that something is connected to, or -1.
function connectedSlot(node, name) {
  return (node.inputs ?? []).findIndex((input) => input.name === name && input.link != null);
}

// Undefined when another node sets the widget: what it shows is then not what runs.
function widgetValue(node, name) {
  if (connectedSlot(node, name) >= 0) return undefined;
  return node.widgets?.find((w) => w.name === name)?.value;
}

// The settings on the node. A blank one is not sent, so Wiro AI runs with its default.
function settings(node, prefix, defaults) {
  const values = {};
  for (const widget of node.widgets ?? []) {
    if (widget.name?.startsWith(prefix)) values[widget.name.slice(prefix.length)] = widgetValue(node, widget.name);
  }
  for (const [key, value] of Object.entries(defaults ?? {})) {
    if (lookup(values, key) === "") values[key] = value;
  }
  return values;
}

// The settings in Wiro Run Model's JSON, with Wiro AI's defaults for the ones left out. Empty when the
// JSON cannot be read, or comes from another node.
function typedSettings(node, defaults) {
  const text = widgetValue(node, "parameters");
  if (text === undefined) return {};
  try {
    const typed = Object.entries(JSON.parse(text.trim() || "{}")).filter(([, value]) => value !== null);
    return { ...defaults, ...Object.fromEntries(typed) };
  } catch (error) {
    return {};
  }
}

// Category nodes name their settings in snake_case; price tiers use Wiro's ids.
function snake(key) {
  return String(key).replace(/([a-z0-9])([A-Z])/g, "$1_$2").toLowerCase().replace(/[^a-z0-9_]+/g, "_");
}

function lookup(values, key) {
  return values[key] !== undefined ? values[key] : values[snake(key)];
}

// The number of files in a field of Wiro Run Model's JSON: a list, or text with commas between the URLs. A comma
// that no URL follows is part of the one before it.
function urlCount(value) {
  const urls = Array.isArray(value) ? value : String(value ?? "").split(/,(?=[\s,"]*(?:https?:|data:|$))/i);
  return urls.filter((url) => String(url ?? "").trim()).length;
}

// How many files a run gets in a field, as a function of the field that returns [at least, at most].
// inputs: { name: [field, the most files it sends, whether the node needs it] }, when files change the price.
function fileCounter(node, inputs, values) {
  if (!inputs || FILE_SETTINGS.some((name) => connectedSlot(node, name) >= 0)) return () => [0, Infinity];
  const counts = {};
  for (const [name, [auto, limit, needed]] of Object.entries(inputs)) {
    const slot = connectedSlot(node, name);
    if (slot < 0 && !needed) continue;
    const typed = widgetValue(node, `${name}_field`)?.trim() || "auto";
    const count = (counts[typed.toLowerCase() === "auto" ? auto : typed] ??= [0, 0]);
    // One image or a batch of them. A muted or bypassed node, a reroute and a subgraph can also bring nothing,
    // but the node does not run without an input it needs.
    const source = slot < 0 ? null : node.getInputNode?.(slot);
    const live = source && !source.isVirtualNode && source.mode !== MUTED && source.mode !== BYPASSED;
    if (live || needed) count[0] += 1;
    count[1] += limit ?? Infinity;
  }
  return (field) => {
    const [least, most] = counts[field] ?? [0, 0];
    const urls = urlCount(lookup(values, field));
    // A setting for URLs that another node sets can hold any number of them.
    const open = [field, snake(field)].some((key) => key in values && values[key] === undefined);
    return [least + urls, open ? Infinity : most + urls];
  };
}

// The inputs of a price option that the node cannot tell about, or null when the option does not fit the run.
function openInputs(entry, values, files) {
  const open = [];
  for (const [key, want] of Object.entries(entry.inputs ?? {})) {
    const asked = /^QUANTITY:(\d+)$/.exec(String(want));
    if (asked) {
      const [least, most] = files(key);
      if (most < Number(asked[1])) return null;
      if (least < Number(asked[1])) open.push(key);
      continue;
    }
    const value = lookup(values, key);
    if (value === undefined) open.push(key);
    else if (String(value) !== String(want)) return null;
  }
  return open;
}

export function priceLabel(info, values, files, promptText = "") {
  if (!info) return "";
  // The amounts are after the discount already. At 100% a run is free.
  if (info.discount === 100) return "free (100% off)";
  const label = modelLabel(info, values, files, promptText);
  return label && info.discount ? `${label} (${info.discount}% off)` : label;
}

function modelLabel(info, values, files, promptText) {
  const entries = info.price ?? [];
  if (!entries.length) {
    // Priced by processing time: Wiro's typical cost per run, else the rate.
    if (info.approx) return `~${usd(info.approx)} per run`;
    return info.cps ? `${usd(info.cps)} per second of run time` : "";
  }
  // The options come in the order Wiro AI tries them, and a run is billed by the first that fits. When the
  // node cannot tell which one that is, the label is the lowest price it can be.
  const possible = [];
  for (const entry of entries) {
    const open = openInputs(entry, values, files);
    // Not this one either when an earlier option fits every time it does.
    const same = ({ entry: earlier, open: keys }) => keys.every((key) => earlier.inputs[key] === entry.inputs?.[key]);
    if (!open || possible.some(same)) continue;
    possible.push({ entry, open });
    if (!open.length) break;
  }
  const labels = new Set(possible.map(({ entry }) => optionLabel(entry, values, files, promptText)));
  if (labels.size === 1 && !possible.at(-1).open.length) return [...labels][0];
  const priced = possible.length ? possible.map(({ entry }) => entry) : entries;
  const amounts = priced.map((entry) => lowestPrice(entry, values, files)).filter((price) => price > 0);
  return amounts.length ? `from ${usd(Math.min(...amounts))}` : "";
}

// The number of output files the settings ask for: their count, or one for each size of Smart Resize.
// Wan 2.7 Image makes at most 4 images while enableSequential is off.
function outputCount(values) {
  const key = COUNT_KEYS.find((k) => Number(lookup(values, k)) > 1);
  if (key) {
    const sequential = lookup(values, "enableSequential");
    const asked = Math.floor(Number(lookup(values, key)));
    return sequential !== undefined && String(sequential) !== "true" ? Math.min(asked, 4) : asked;
  }
  const sizes = lookup(values, "targetSizes") ?? "";
  const listed = Array.isArray(sizes) ? sizes : String(sizes).split(/[;,]/);
  return Math.max(1, listed.filter((size) => String(size).trim()).length);
}

// The price of one output file, as [at least, at most]: each input image adds entry.input to it.
function filePrice(entry, files) {
  const price = Number(entry.price) || 0;
  if (!entry.input) return [price, price];
  const counts = IMAGE_FIELDS.map((field) => files(field));
  return [0, 1].map((end) => price + entry.input * counts.reduce((sum, count) => sum + count[end], 0));
}

// What the badge says "from" for an option: with a price for input images, all the run's files and images count.
function lowestPrice(entry, values, files) {
  if (entry.method === "per-output-file" && entry.input) return filePrice(entry, files)[0] * outputCount(values);
  return Number(entry.price) || 0;
}

function optionLabel(entry, values, files, promptText) {
  const price = Number(entry.price) || 0;
  // Wiro's price methods, each with the words Wiro shows after its price.
  switch (entry.method) {
    case "per-run":
      return `${usd(price)} per run`;
    case "per-output-file": {
      const [least, most] = filePrice(entry, files);
      const count = outputCount(values);
      if (most > least) return `from ${usd(least * count)}`;
      return count > 1 ? `${usd(least * count)} per run` : `${usd(least)} per output file`;
    }
    case "per-run-second":
      return `${usd(price)} per second of run time`;
    case "per-total-token":
      return `${usd(price * 1e6)} per 1M input and output tokens`;
    case "per-output-megapixel":
      // Each input image is billed per megapixel too, on the options for runs with images.
      return entry.input ? `from ${usd(price + entry.input)}` : `${usd(price)} per output megapixel`;
    case "per-input-character": {
      const length = String(promptText ?? "").length;
      return length ? `~${usd(price * length)}` : `${usd(price)} per prompt character`;
    }
    case "per-input-audio-second":
      return `${usd(price)} per second of input audio`;
    case "per-input-video-second":
      return `${usd(price)} per second of input video`;
    case "per-output-video-second": {
      const seconds = Number(lookup(values, "duration") ?? lookup(values, "durationSeconds") ?? lookup(values, "length"));
      return seconds > 0 ? `~${usd(price * seconds)}` : `${usd(price)} per second of output video`;
    }
    case "reported-price":
      // The run reports its own price when it ends (from tokens, seconds of output); the option's price is a reference.
      return "price set when the run ends";
    default:
      return price ? usd(price) : "";
  }
}

function estimate(node) {
  if (!prices) return "";
  const type = node.comfyClass;
  if (type === "WiroLLM") {
    const p = prices.llm?.[widgetValue(node, "model")];
    if (!p || p.prompt == null) return "token priced";
    return `${usd(p.prompt * 1e6)} in, ${usd(p.completion * 1e6)} out /1M tok`;
  }
  if (type === "WiroRunWorkflow") return "billed per step";
  const fixed = prices.fixed?.[type];
  const typed = type === "WiroRunModel";
  const info = prices.models?.[fixed ?? String(widgetValue(node, "model") ?? "").trim()];
  if (!info) return "";
  const values = typed ? typedSettings(node, info.defaults) : settings(node, fixed ? "" : "model.", info.defaults);
  const prompt = widgetValue(node, "prompt") || widgetValue(node, "text") || (typed && values.prompt) || "";
  return priceLabel(info, values, fileCounter(node, info.files?.[type], values), prompt);
}

function signature(node) {
  // Settings and connections only: "$$" widgets are the frontend's own (progress
  // text, previews) and change while and after the node runs.
  const settingsWidgets = (node.widgets ?? []).filter((w) => !String(w.name ?? "").startsWith("$$"));
  const connected = (node.inputs ?? []).filter((input) => input.link != null);
  return JSON.stringify([settingsWidgets.map((w) => [w.name, w.value]), connected.map((i) => [i.name, i.link])]);
}

function badgeText(node) {
  const paid = node.__wiroPaid;
  if (paid && paid.signature === signature(node)) return `${paid.listed ? "list price" : "paid"} ${usd(paid.cost)}`;
  return estimate(node);
}

function attach(node) {
  if (!node?.comfyClass?.startsWith("Wiro") || SKIP.has(node.comfyClass) || node.__wiroBadge) return;
  node.__wiroBadge = true;
  const Badge = window.LGraphBadge;
  if (!Badge || !Array.isArray(node.badges)) return;
  node.badges.push(() => {
    if (Date.now() > askAt) loadPrices().then(() => app.canvas?.setDirty?.(true, true));
    const text = badgeText(node);
    const paid = text.startsWith("paid");
    return new Badge({
      text,
      fgColor: paid ? "#d8f5df" : "#e8eaed",
      bgColor: paid ? "#1f5130" : "#3a3f44",
      fontSize: 11,
    });
  });
}

api.addEventListener("executed", (event) => {
  const detail = event.detail ?? {};
  const cost = Number(detail.output?.wiro_cost?.[0]);
  if (!Number.isFinite(cost)) return;
  const node = app.graph?.getNodeById?.(detail.display_node ?? detail.node);
  if (!node) return;
  // Wiro had not booked the charge yet, and with a discount it is lower than this.
  const listed = Boolean(detail.output?.wiro_list_price?.[0]);
  node.__wiroPaid = { cost, listed, signature: signature(node) };
  node.setDirtyCanvas?.(true, true);
});

app.registerExtension({
  name: "wiro.Price",
  async setup() {
    await loadPrices();
    for (const node of app.graph?.nodes ?? []) attach(node);
    app.canvas?.setDirty?.(true, true);
  },
  nodeCreated(node) {
    attach(node);
  },
  loadedGraphNode(node) {
    attach(node);
  },
});
