// ai-review stop-review gate for opencode (installed by install-opencode.sh).
//
// opencode has no blocking Stop hook, so this plugin runs the shared
// skills/ai-review/scripts/stop_gate.py when a root session finishes a turn.
// A BLOCK is sent back into the session as a follow-up prompt, so the agent
// keeps working on the judge's findings. The gate itself is a no-op until
// enabled per repo: `python3 <skills>/ai-review/scripts/stop_gate.py --enable`.
//
// One default export serves both plugin APIs: opencode v2 calls `setup(ctx)`
// (turn end = `session.execution.succeeded`), v1 calls `server(input)` (turn
// end = `session.idle`). No other exports: v1 treats every export as a plugin.

import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

// Symlinked install -> the repo copy next to this file; --copy install -> the
// skills dir that install-opencode.sh copies beside the plugins dir.
function findGate() {
  const here = path.dirname(fs.realpathSync(fileURLToPath(import.meta.url)));
  const plain = path.dirname(fileURLToPath(import.meta.url));
  return [
    path.join(here, "..", "skills", "ai-review", "scripts", "stop_gate.py"),
    path.join(plain, "..", "skills", "ai-review", "scripts", "stop_gate.py"),
  ].find((p) => fs.existsSync(p));
}

function runGate(gate, input, args = [], cwd = undefined) {
  return new Promise((resolve) => {
    const child = spawn("python3", [gate, ...args], { cwd, stdio: ["pipe", "pipe", "pipe"] });
    let out = "";
    child.stdout.on("data", (d) => (out += d));
    child.on("error", () => resolve(null));
    child.on("close", () => {
      try {
        resolve(out.trim() ? JSON.parse(out.trim().split("\n").pop()) : null);
      } catch {
        resolve(null);
      }
    });
    child.stdin.end(JSON.stringify(input));
  });
}

// Host-neutral core. `api` adapts one plugin API:
// { isChild(), lastText(), prompt(text), warn(message) }.
function makeGate() {
  const gate = findGate();
  const running = new Set();
  const enabled = Boolean(gate) && !process.env.AI_REVIEW_JUDGE; // headless agents run by run_round.py
  return {
    enabled,
    async turnEnded(sessionID, cwd, api) {
      if (!enabled || !sessionID || running.has(sessionID)) return;
      running.add(sessionID);
      try {
        if (await api.isChild()) return; // subagent sessions are not gated
        const result = await runGate(gate, {
          host: "opencode",
          cwd,
          session_id: sessionID,
          last_assistant_message: await api.lastText(),
        });
        if (result?.decision === "block") await api.prompt(result.reason);
        // Mark the tree reviewed only once the verdict reached the session: if
        // opencode exits first (e.g. one-shot `opencode run`), the next session
        // reviews it again instead of silently losing a BLOCK.
        if (result?.fingerprint) {
          await runGate(gate, {}, ["--mark-reviewed", result.fingerprint], cwd);
        }
        if (result?.systemMessage) await api.warn(result.systemMessage);
      } catch (err) {
        await Promise.resolve(api.warn(`ai-review stop gate error: ${err}`)).catch(() => {});
      } finally {
        running.delete(sessionID);
      }
    },
  };
}

function textOf(parts) {
  return (parts ?? []).filter((p) => p?.type === "text").map((p) => p.text).join("\n");
}

export default {
  id: "ai-review-stop-gate",

  // opencode v2
  async setup(ctx) {
    const gate = makeGate();
    if (!gate.enabled) return;
    const controller = new AbortController();
    (async () => {
      for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
        if (event?.type !== "session.execution.succeeded") continue;
        const sessionID = event.data?.sessionID;
        // Not awaited: keep draining events while the judge runs.
        gate.turnEnded(sessionID, event.location?.directory ?? ctx.location.directory, {
          isChild: async () => Boolean((await ctx.session.get({ sessionID }))?.parentID),
          lastText: async () => {
            const messages = (await ctx.session.context({ sessionID })) ?? [];
            const last = [...messages].reverse().find((m) => m?.type === "assistant");
            return textOf(last?.content);
          },
          prompt: (text) => ctx.session.prompt({ sessionID, text, delivery: "queue" }),
          warn: (message) => console.warn(message),
        });
      }
    })().catch(() => {}); // aborted on unload
    return () => controller.abort();
  },

  // opencode v1
  async server({ client, directory, worktree }) {
    const gate = makeGate();
    return {
      event: async ({ event }) => {
        if (!gate.enabled || event.type !== "session.idle") return;
        const id = event.properties?.sessionID;
        await gate.turnEnded(id, worktree || directory, {
          isChild: async () => Boolean((await client.session.get({ path: { id } })).data?.parentID),
          lastText: async () => {
            const messages = (await client.session.messages({ path: { id } })).data ?? [];
            const last = [...messages].reverse().find((m) => m?.info?.role === "assistant");
            return textOf(last?.parts);
          },
          prompt: (text) =>
            client.session.promptAsync({ path: { id }, body: { parts: [{ type: "text", text }] } }),
          warn: (message) =>
            client.tui
              .showToast({ body: { title: "ai-review", message, variant: "warning" } })
              .catch(() =>
                client.app.log({ body: { service: "ai-review-stop-gate", level: "warn", message } }),
              ),
        });
      },
    };
  },
};
