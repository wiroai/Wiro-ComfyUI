// Runs web/wiro_price.js outside ComfyUI, for test_price_badge.py. Reads the price tables and a list of nodes
// as JSON on stdin and prints each node's badge text. With `cost` and `connect` on a node, it prints the badge
// after a run that cost that much, and then with those inputs connected too.
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const { prices, nodes } = JSON.parse(readFileSync(0, "utf8"));

// A node as the ComfyUI frontend keeps it. A widget has an input slot of its own, and a connected slot has a
// link id. `inputs` holds the source node of each connected input: null for one the graph cannot find, such
// as the input of a subgraph.
function makeNode({ type, widgets, inputs }) {
  const names = [...new Set([...Object.keys(widgets), ...Object.keys(inputs)])];
  return {
    comfyClass: type,
    badges: [],
    widgets: Object.entries(widgets).map(([name, value]) => ({ name, value })),
    inputs: names.map((name, slot) => ({ name, link: name in inputs ? slot + 1 : null })),
    getInputNode(slot) {
      return inputs[this.inputs[slot].name] ?? null;
    },
  };
}

const root = mkdtempSync(join(tmpdir(), "wiro-price-"));
try {
  // ComfyUI serves a pack's scripts at /extensions/<pack>/ and its own modules at /scripts/.
  mkdirSync(join(root, "extensions", "wiro"), { recursive: true });
  mkdirSync(join(root, "scripts"));
  writeFileSync(join(root, "package.json"), '{ "type": "module" }');
  writeFileSync(join(root, "scripts", "app.js"), "export const app = { registerExtension(it) { this.extension = it; } };");
  writeFileSync(join(root, "scripts", "api.js"), "export const api = { addEventListener(name, it) { this[name] = it; } };");
  copyFileSync(new URL("../web/wiro_price.js", import.meta.url), join(root, "extensions", "wiro", "wiro_price.js"));
  const load = (...path) => import(pathToFileURL(join(root, ...path)).href);

  const { app } = await load("scripts", "app.js");
  const { api } = await load("scripts", "api.js");
  api.fetchApi = async () => ({ ok: true, json: async () => prices });
  globalThis.window = { LGraphBadge: class { constructor(options) { Object.assign(this, options); } } };
  await load("extensions", "wiro", "wiro_price.js");
  await app.extension.setup();

  const badges = nodes.map((spec) => {
    const node = makeNode(spec);
    app.extension.nodeCreated(node);
    const text = () => node.badges[0]().text;
    if (spec.cost === undefined) return text();
    app.graph = { getNodeById: () => node };
    api.executed({ detail: { node: 1, output: { wiro_cost: [String(spec.cost)] } } });
    const paid = text();
    Object.assign(node, makeNode({ ...spec, inputs: { ...spec.inputs, ...spec.connect } }), { badges: node.badges });
    return [paid, text()];
  });
  process.stdout.write(JSON.stringify(badges));
} finally {
  rmSync(root, { recursive: true });
}
