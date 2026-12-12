import { spawn } from "node:child_process";
import { realpathSync } from "node:fs";
import { isAbsolute, normalize } from "node:path";

function canonical(path) {
  const actual = normalize(realpathSync(path));
  return process.platform === "win32" ? actual.toLowerCase() : actual;
}

function writeMessage(options, message) {
  return new Promise((resolve, reject) => {
    const args = [
      "-m", "stampmem_mcp.mcp_server", "--db", options.database,
      "--project", options.project, "--timezone", options.timezone, "archive-message",
    ];
    const child = spawn(options.python, args, {
      stdio: ["pipe", "ignore", "ignore"], windowsHide: true, timeout: 8000,
    });
    child.once("error", reject);
    child.once("close", (code) => code === 0 ? resolve() : reject(new Error("Archive command failed")));
    child.stdin.once("error", reject);
    child.stdin.end(JSON.stringify(message), "utf8");
  });
}

export default {
  name: "stampmem-dsh-archive",
  apply(ctx, options = {}) {
    if (options.enabled !== true) return;
    const logger = ctx.logger("stampmem");
    if (![options.workspace, options.python, options.database].every(
      (path) => typeof path === "string" && isAbsolute(path),
    ) || !options.project || !options.timezone) {
      throw new Error("stampmem requires an explicit workspace, Python, database, project and timezone.");
    }
    const workspace = canonical(options.workspace);
    const pending = new Map();
    ctx.on("session/event", (session, event) => {
      const data = event.data;
      if (event.type !== "user/message" || event.surfaceOp !== "append"
          || data?.role !== "user" || data.source?.kind !== "user" || session.header.origin === "subagent"
          || typeof session.id !== "string" || typeof data.id !== "string"
          || !Number.isSafeInteger(event.time) || event.time < 0 || event.time > 8.64e15
          || !Array.isArray(data.content)
          || !data.content.every((block) => block?.type === "text" && typeof block.text === "string")) return;
      try {
        if (!session.header.cwd || canonical(session.header.cwd) !== workspace) return;
      } catch {
        return;
      }
      const text = data.content.map((block) => block.text).join("");
      if (!text.trim()) return;
      const message = {
        source_system: "dsh", conversation_id: session.id, message_id: data.id,
        role: "user", text, observed_at: new Date(event.time).toISOString(),
      };
      const previous = pending.get(session.id) ?? Promise.resolve();
      const write = previous.then(() => writeMessage(options, message))
        .catch(() => logger.warn("stampmem message archive failed"));
      pending.set(session.id, write);
      write.finally(() => {
        if (pending.get(session.id) === write) pending.delete(session.id);
      });
      return write;
    });
    // DSH publishes events synchronously; its separate flush event can await I/O.
    ctx.on("session/flush", async (session) => {
      while (pending.has(session.id)) await pending.get(session.id);
    });
  },
};
