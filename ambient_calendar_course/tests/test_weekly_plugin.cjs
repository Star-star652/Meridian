"use strict";

// Exercise the real tool definitions/client with a tiny plugin-entry adapter.
// This does not claim that an installed OpenClaw SDK or a model was exercised.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { createRequire, stripTypeScriptTypes } = require("node:module");
const { pathToFileURL } = require("node:url");

async function main() {
  const directory = path.resolve(__dirname, "../integrations/openclaw");
  const requirePlugin = createRequire(path.join(directory, "package.json"));
  const typebox = pathToFileURL(requirePlugin.resolve("typebox")).href;
  const clientURL = pathToFileURL(path.join(directory, "client.ts")).href;
  const source = fs.readFileSync(path.join(directory, "index.ts"), "utf8")
    .replace('import { Type } from "typebox";', `import { Type } from ${JSON.stringify(typebox)};`)
    .replace('import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";', "const definePluginEntry = value => value;")
    .replace('from "./client.ts"', `from ${JSON.stringify(clientURL)}`);
  const compiled = stripTypeScriptTypes(source, { mode: "strip" });
  const plugin = (await import("data:text/javascript;base64," + Buffer.from(compiled).toString("base64"))).default;
  const { TOOL_NAMES } = await import(clientURL);
  const manifest = JSON.parse(fs.readFileSync(path.join(directory, "openclaw.plugin.json")));
  const config = JSON.parse(fs.readFileSync(path.join(directory, "openclaw.dedicated.example.json")));
  const token = "synthetic-only-not-a-real-token";
  process.env.MERIDIAN_SYNTHETIC_TOKEN = token;
  const registered = new Map();
  plugin.register({
    pluginConfig: { appTokenEnv: "MERIDIAN_SYNTHETIC_TOKEN" },
    registerTool(definition, options) {
      assert.equal(options.workspaceAccess, false);
      assert.equal(options.optional, true);
      registered.set(definition.name, definition);
    },
  });
  const names = [...registered.keys()].sort();
  assert.deepEqual(names, [...TOOL_NAMES].sort());
  assert.deepEqual(names, [...manifest.contracts.tools].sort());
  assert.deepEqual(names, Object.keys(manifest.toolMetadata).sort());
  for (const allow of [config.tools.allow, config.agents.entries["ambient-calendar"].tools.allow]) {
    assert.deepEqual(names, [...allow].sort(), "The new weekly tool must be permitted at every configured tool boundary");
  }
  assert.equal(plugin.name, "Meridian");
  assert.equal(manifest.id, "ambient-calendar");
  const series = registered.get("create_weekly_series");
  assert.ok(series);
  for (const required of ["source_transcript_id", "request_id", "title", "start_at", "end_at", "timezone"]) {
    assert.ok(series.parameters.required.includes(required), `${required} must be supplied`);
  }
  const weeks = series.parameters.properties.weeks.anyOf;
  assert.ok(weeks.some(schema => schema.type === "null"));
  assert.ok(weeks.some(schema => schema.type === "integer" && schema.minimum === 1 && schema.maximum === 52));
  assert.equal(series.parameters.properties.overrides.items.additionalProperties, false);

  const args = {
    source_transcript_id: "synthetic-transcript", request_id: "synthetic-transcript:0",
    title: "项目周会", timezone: "Asia/Shanghai", weeks: 8, reminder_minutes_before: 10,
    start_at: "2026-11-24T09:00:00+08:00", end_at: "2026-11-24T10:00:00+08:00",
    overrides: [{ week: 3, start_at: "2026-12-10T14:00:00+08:00", end_at: "2026-12-10T15:00:00+08:00" }],
  };
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url, body: JSON.parse(options.body) });
    assert.equal(options.headers.Authorization, "Bearer " + token);
    assert.equal(options.redirect, "error");
    return new Response(JSON.stringify({ series_id: "series-1", items: [{ id: "stable-week-3", week_index: 3 }] }), { status: 200 });
  };
  const result = await series.execute("synthetic-call", args);
  assert.equal(requests[0].url, "http://127.0.0.1:8000/api/tools/create_weekly_series");
  assert.deepEqual(requests[0].body, args);
  assert.equal(result.details.result.items[0].id, "stable-week-3");
  assert.equal(result.details.operation, "create_weekly_series");
  await series.execute("synthetic-ongoing", { ...args, weeks: null, overrides: [] });
  assert.equal(requests[1].body.weeks, null);
  const change = {
    source_transcript_id: "synthetic-next", request_id: "synthetic-next:0",
    item_id: "stable-week-3", expected_version: 1,
    start_at: "2026-12-11T14:00:00+08:00", end_at: "2026-12-11T15:00:00+08:00",
  };
  await registered.get("update_item").execute("synthetic-move", change);
  assert.equal(requests[2].url, "http://127.0.0.1:8000/api/tools/update_item");
  assert.deepEqual(requests[2].body, change);
  globalThis.fetch = async () => new Response(JSON.stringify({ detail: "Duplicate override week" }), { status: 409 });
  await assert.rejects(series.execute("synthetic-conflict", args), /HTTP 409/);
  delete process.env.MERIDIAN_SYNTHETIC_TOKEN;
  console.log("PASS: six runtime tools/manifest/allowlists agree; finite and ongoing weekly payloads, overrides, reminders, stable occurrence updates and conflict propagation. No network or model called.");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
