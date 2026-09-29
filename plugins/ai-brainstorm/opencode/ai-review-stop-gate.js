// ai-review stop-review gate for opencode (installed by install-opencode.sh).
//
// opencode has no blocking Stop hook, so this plugin runs the shared
// skills/ai-review/scripts/stop_gate.py when a root session goes idle. A BLOCK
// is sent back into the session as a follow-up prompt, so the agent keeps
// working on the judge's findings. The gate itself is a no-op until enabled
// per repo: `python3 <skills>/ai-review/scripts/stop_gate.py --enable`.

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

function lastAssistantText(messages) {
  for (const m of [...(messages ?? [])].reverse()) {
    if (m?.info?.role !== "assistant") continue;
    return (m.parts ?? []).filter((p) => p.type === "text").map((p) => p.text).join("\n");
  }
  return "";
}

export const AiReviewStopGate = async ({ client, directory, worktree }) => {
  const gate = findGate();
  const running = new Set();
  return {
    event: async ({ event }) => {
      if (!gate || event.type !== "session.idle") return;
      if (process.env.AI_REVIEW_JUDGE) return; // headless agent run by run_round.py
      const id = event.properties?.sessionID;
      if (!id || running.has(id)) return;
      running.add(id);
      try {
        const session = await client.session.get({ path: { id } });
        if (session.data?.parentID) return; // subagent sessions are not gated
        const messages = await client.session.messages({ path: { id } });
        const cwd = worktree || directory;
        const result = await runGate(gate, {
          host: "opencode",
          cwd,
          session_id: id,
          last_assistant_message: lastAssistantText(messages.data),
        });
        if (result?.decision === "block") {
          await client.session.promptAsync({
            path: { id },
            body: { parts: [{ type: "text", text: result.reason }] },
          });
        }
        // Mark the tree reviewed only once the verdict reached the session: if
        // opencode exits first (e.g. one-shot `opencode run`), the next session
        // reviews it again instead of silently losing a BLOCK.
        if (result?.fingerprint) {
          await runGate(gate, {}, ["--mark-reviewed", result.fingerprint], cwd);
        }
        if (result?.systemMessage) {
          await client.app.log({
            body: { service: "ai-review-stop-gate", level: "warn", message: result.systemMessage },
          });
        }
      } catch (err) {
        await client.app
          .log({ body: { service: "ai-review-stop-gate", level: "error", message: String(err) } })
          .catch(() => {});
      } finally {
        running.delete(id);
      }
    },
  };
};
