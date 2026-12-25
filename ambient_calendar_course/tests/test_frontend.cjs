"use strict";

// No extra dependencies. This exercises app.js with a small DOM stub; it is
// intentionally not a substitute for visual or device testing in a browser.
// Run from the project root: node tests/test_frontend.cjs
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");

const staticPath = path.join(__dirname, "..", "ambient_calendar", "static");
const script = fs.readFileSync(path.join(staticPath, "app.js"), "utf8");
const html = fs.readFileSync(path.join(staticPath, "index.html"), "utf8");
const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map((match) => match[1]));
const referenced = new Set([...script.matchAll(/\$\("([^"]+)"\)/g)].map((match) => match[1]));
assert.deepEqual([...referenced].filter((id) => !ids.has(id)), [], "JS references an absent HTML element");

class Element {
  constructor() {
    this.value = "";
    this.hidden = false;
    this.open = false;
    this.textContent = "";
    this.dataset = {};
    this.listeners = {};
    this.children = [];
    this.classList = { toggle() {}, add() {} };
  }
  addEventListener(name, listener) { (this.listeners[name] ||= []).push(listener); }
  async fire(name) {
    for (const listener of this.listeners[name] || []) {
      await listener({ preventDefault() {}, target: this, currentTarget: this });
    }
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  querySelectorAll() { return []; }
  setAttribute() {}
  reset() {}
  focus() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  remove() {}
}

const elements = Object.fromEntries([...ids].map((id) => [id, new Element()]));
const requests = [];
const emptyState = {
  settings: { user_name: "小陈", timezone: "Asia/Shanghai", engine: "demo", calendar_mode: "local" },
  audio: {}, items: [], transcripts: [], history: [], notifications: [],
  integration: { engine: "demo", calendar_mode: "local" },
};
const context = {
  document: {
    getElementById: (id) => elements[id],
    querySelectorAll: () => [],
    createElement: () => new Element(),
    createTextNode: (text) => ({ textContent: text }),
    createDocumentFragment: () => new Element(),
    addEventListener() {},
    hidden: false,
  },
  window: { addEventListener() {} },
  sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  matchMedia: () => ({ addEventListener() {}, matches: true }),
  setTimeout() {}, clearTimeout() {}, Intl, Date,
  fetch: async (requestPath, options) => {
    requests.push({ path: requestPath, method: options.method, body: options.body ? JSON.parse(options.body) : undefined });
    return { ok: true, status: 200, json: async () => requestPath === "/api/state" ? emptyState : {} };
  },
};
vm.createContext(context);
// Disable only the automatic polling entry point in this in-memory copy.
// Submit handlers, serialization, timezone conversion and rendering are app code.
vm.runInContext(script.replace(
  /  poll\(\);\n\}\)\(\);\s*$/,
  "  globalThis.testHooks = { openItem, renderAudio, renderIntegration };\n})();",
), context);
assert.ok(context.testHooks, "Unable to install the in-memory test hook; review the app entry point");

const item = {
  id: "item-1", kind: "event", title: "讨论项目", status: "active", version: 4,
  start_at: "2026-11-17T10:00:00+08:00", end_at: "2026-11-17T11:00:00+08:00",
  remind_at: "2026-11-17T09:50:00+08:00",
};
const latestPatch = () => requests.filter((request) => request.method === "PATCH").at(-1).body;

async function main() {
  context.testHooks.openItem(item);
  elements["item-start"].value = "2026-11-17T12:00";
  elements["item-end"].value = "2026-11-17T13:00";
  await elements["item-form"].fire("submit");
  assert.equal(Object.hasOwn(latestPatch(), "remind_at"), false, "Untouched reminder must be omitted so the server preserves its offset");
  assert.equal(latestPatch().start_at, "2026-11-17T04:00:00.000Z", "Input must use the configured timezone");
  assert.equal(latestPatch().expected_version, 4, "Edits must preserve optimistic concurrency checks");

  context.testHooks.openItem(item);
  elements["item-remind"].value = "";
  await elements["item-remind"].fire("input");
  await elements["item-form"].fire("submit");
  assert.equal(latestPatch().remind_at, null, "A cleared reminder must be explicitly sent as null");

  context.testHooks.openItem(item);
  elements["item-remind"].value = "2026-11-17T09:45";
  await elements["item-remind"].fire("input");
  await elements["item-form"].fire("submit");
  assert.equal(latestPatch().remind_at, "2026-11-17T01:45:00.000Z", "An edited reminder must be sent in the configured timezone");

  context.testHooks.renderAudio({ available: false, error: "", availability_error: "请先配置本地语音模型" });
  assert.equal(elements["audio-error"].textContent, "请先配置本地语音模型");
  assert.equal(elements["audio-error"].hidden, false);
  context.testHooks.renderAudio({ available: true, error: "", warning: "主动录音达到 60 秒，已自动停止" });
  assert.equal(elements["audio-error"].textContent, "主动录音达到 60 秒，已自动停止");
  assert.equal(elements["audio-error"].hidden, false);

  context.testHooks.renderIntegration({ integration: { engine: "demo", last_error: "同步错误", led_error: "灯光不可用" } });
  assert.equal(elements["page-alert"].textContent, "同步错误 · 灯光不可用");
  console.log(`PASS: ${referenced.size} DOM IDs; unchanged/cleared/edited reminder payloads; audio availability/warning and LED errors.`);
  console.log("Node DOM stub only; browser layout and actual hardware are not verified by this test.");
}

main().catch((error) => { console.error(error); process.exitCode = 1; });
