import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, join } from "node:path";
import plugin from "./index.js";

const python = process.argv[2];
if (!python) throw new Error("Pass the Python executable with stampmem MCP 1.2.0 installed.");
const root = mkdtempSync(join(tmpdir(), "stampmem-dsh-check-"));
try {
  const workspace = join(root, "workspace");
  mkdirSync(workspace);
  const options = {
    enabled: true, workspace, python, database: join(root, "memory.sqlite3"),
    project: "smoke", timezone: "Asia/Shanghai",
  };
  const invoke = (...args) => {
    const cmd = ["-m", "stampmem_mcp.mcp_server", "--db", options.database,
      "--project", options.project, "--timezone", options.timezone, ...args];
    const result = spawnSync(python, cmd, { encoding: "utf8" });
    assert.equal(result.status, 0, result.stderr);
    return JSON.parse(result.stdout);
  };
  invoke("init");
  let receive;
  const warnings = [];
  const context = {
    logger: () => ({ warn: (text) => warnings.push(text) }),
    on(name, callback) {
      if (name === "session/event") receive = callback;
      else assert.equal(name, "session/flush");
    },
  };
  plugin.apply(context, {});
  assert.equal(receive, undefined);
  plugin.apply(context, options);
  const session = { id: "chat-1", header: { cwd: workspace } };
  const observed = "2026-12-03T02:00:00.000Z";
  const text = "DSH 原文验收。";
  const event = {
    type: "user/message", surfaceOp: "append", time: Date.parse(observed),
    data: { id: "msg-1", role: "user", source: { kind: "user" }, content: [{ type: "text", text }] },
  };
  await receive({ ...session, header: { cwd: root } }, event);
  await receive({ ...session, header: { cwd: workspace, origin: "subagent" } }, event);
  await receive(session, { ...event, data: { ...event.data, source: { kind: "runtime-context" } } });
  await receive(session, { ...event, surfaceOp: { op: "replace", startSeq: 1, endSeq: 2 } });
  assert.deepEqual(invoke("check"), { ok: true, current_messages: 0 });
  await receive(session, event);
  await receive(session, event);
  assert.deepEqual(warnings, []);
  assert.deepEqual(invoke("check"), { ok: true, current_messages: 1 });
  const calendar = join(root, "calendar");
  assert.deepEqual(invoke("export-calendar", calendar), { messages: 1 });
  const saved = JSON.parse(readFileSync(join(calendar, "2026", "12", "03", "messages.jsonl"), "utf8"));
  assert.equal(saved.text, text);
  assert.equal(saved.observed_at.original_value, observed);
  console.log("Passed: project opt-in, scope and message filters, duplicate replay, and original text and time.");

  const modules = process.argv[3];
  if (modules) {
    const { pathToFileURL } = await import("node:url");
    const { Context } = await import(pathToFileURL(join(modules, "cordis/lib/index.js")));
    const { SessionStore } = await import(pathToFileURL(join(modules, "dsh-session/lib/index.js")));
    const { createUserMessage } = await import(pathToFileURL(join(modules, "dsh-llm/lib/index.js")));
    const host = new Context();
    await host.plugin(SessionStore);
    await host.plugin(plugin, options);
    const live = host.sessions.create("synthetic-live", { meta: { cwd: workspace } });
    const foreign = host.sessions.create("synthetic-foreign", { meta: { cwd: root } });
    const message = createUserMessage({
      content: [{ type: "text", text: "DSH committed event" }], source: { kind: "user" },
    });
    foreign.append("user/message", message, { surfaceOp: "append" });
    const committed = live.append("user/message", message, { surfaceOp: "append" });
    assert.equal(await host.sessions.flush(live), true);
    assert.equal(await host.sessions.flush(foreign), true);
    assert.deepEqual(invoke("check"), { ok: true, current_messages: 2 });
    const liveCalendar = join(root, "live-calendar");
    invoke("export-calendar", liveCalendar);
    const localDate = new Intl.DateTimeFormat("en-CA", {
      timeZone: options.timezone, year: "numeric", month: "2-digit", day: "2-digit",
    }).format(new Date(committed.time));
    const records = readFileSync(join(liveCalendar, ...localDate.split("-"), "messages.jsonl"), "utf8")
      .trim().split("\n").map(JSON.parse);
    const archived = records.find((record) => record.conversation_id === "synthetic-live");
    assert.equal(archived.text, "DSH committed event");
    assert.equal(archived.observed_at.original_value, new Date(committed.time).toISOString());
    console.log("Passed: installed DSH Cordis and SessionStore emitted a real session event, archived and verified after flush.");
  }
} finally {
  const target = realpathSync(root);
  if (dirname(target) === realpathSync(tmpdir()) && basename(target).startsWith("stampmem-dsh-check-")) {
    rmSync(target, { recursive: true });
  }
}
