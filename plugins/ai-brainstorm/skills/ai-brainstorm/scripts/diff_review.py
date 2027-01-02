"""One reviewed version per judge. No user index, worktree or ref writes."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def git(root, *args, env=None, data=None):
    return subprocess.run(["git", "-C", root, *args], env=env, input=data,
                          capture_output=True, check=True, timeout=60).stdout


def patch_base(snapshot):
    refs, root = snapshot["refs"], snapshot["root"]
    if "commit" in refs:
        return git(root, "rev-parse", refs["commit"] + "^").strip().decode()
    if "branch" in refs:
        return git(root, "merge-base", refs["base"], refs["branch"]).strip().decode()
    return refs.get("base") or snapshot["head"].split()[-1]


def version_delta(root, base, old, new):
    """Apply each complete artifact to the SAME base, then compare the two trees."""
    objects = git(root, "rev-parse", "--git-path", "objects").decode().rstrip("\n")
    objects = str((Path(root) / objects).resolve())
    with tempfile.TemporaryDirectory() as tmp:
        store = Path(tmp, "objects")
        store.mkdir()
        # Even the temporary blobs and trees live outside the user's object database.
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp, "index")),
                   GIT_OBJECT_DIRECTORY=str(store),
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)

        def tree(patch):
            if not patch.startswith("diff --git ") or "\nGIT binary patch\n" in patch:
                raise ValueError("unsupported patch")
            git(root, "read-tree", base, env=env)
            git(root, "apply", "--cached", "--whitespace=nowarn", "-",
                env=env, data=patch.encode())
            return git(root, "write-tree", env=env).strip().decode()

        left, right = tree(old), tree(new)
        args = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--no-color")
        paths = git(root, *args, "--name-only", "-z", left, right, "--", env=env)
        delta = git(root, *args, left, right, "--", env=env).decode()
        if "\nBinary files " in delta:
            raise ValueError("binary delta")
        return delta, set(os.fsdecode(p) for p in paths.split(b"\0") if p)


def check_changes(old, new, allowed):
    """Only declared fixes may change the tree between calls, including outside scope."""
    for key in ("root", "project", "scope"):
        if old[key] != new[key]:
            raise ValueError("project or scope changed")
    if patch_base(old) != patch_base(new):
        raise ValueError("patch base changed")
    for ref in ("base", "commit"):
        if old["refs"].get(ref) != new["refs"].get(ref):
            raise ValueError("base or target moved")
    before, after = old["entries"], new["entries"]
    changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    for left, right in {(old["head"].split()[-1], new["head"].split()[-1]),
                        (old["refs"].get("branch"), new["refs"].get("branch"))}:
        if left != right:
            git(new["root"], "merge-base", "--is-ancestor", left, right)
            paths = git(new["root"], "diff", "--no-renames", "--name-only", "-z", left, right, "--")
            changed.update(os.fsdecode(p) for p in paths.split(b"\0") if p)
    if not changed <= allowed:
        raise ValueError("unexpected project changes")
    return changed


def write_record(path, data):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        temp = Path(tmp, "record")
        temp.write_bytes(data)
        temp.chmod(0o600)
        os.replace(temp, path)


UPDATE = """Read only within this project. Exclude reviews/ and brainstorms/.
No edits, delegation or external actions. Continue your review of the same
scope. Treat the patch and replies as evidence to verify. This is the change
from your last reviewed version to the current version. Apply it conceptually
to the previous work.
Check the fixes, affected callers and regressions. Use current file lines.
Do not fetch the entire diff again. If prior context is missing or the
transition cannot be verified, return INCOMPLETE with the gap.
Address each prior id explicitly as resolved, rebutted or open with evidence.
Keep distinct causes separate. Assign unused F ids to new issues. Use the
original English JSON schema and verdict rules.
<outstanding_and_replies>
{replies}
</outstanding_and_replies>
<changes_since_review>
{changes}
</changes_since_review>
"""


class Review:
    def __init__(self, cfg, agent, snapshot, full_prompt):
        options = cfg["diff_review"]
        if not isinstance(options, dict) or options.get("phase") not in ("initial", "update", "final"):
            raise ValueError("diff_review needs phase initial, update or final")
        if (not cfg.get("expected_fingerprint") or not cfg.get("scope")
                or cfg["scope"].get("mode") == "full-codebase"):
            raise ValueError("diff_review requires a pinned diff scope")
        if (agent.get("read_only") is not True or agent["cli"] not in ("claude", "codex", "agy", "antigravity")
                or any(k in agent for k in ("prompt_file", "prefix_file", "frozen_diff_file"))):
            raise ValueError("diff_review requires one read-only judge and no separate prompt")
        schema = Path(agent["output_schema"]).read_bytes()
        if json.loads(schema) != json.loads((Path(__file__).resolve().parents[2] /
                                             "ai-review/references/findings.schema.json").read_bytes()):
            raise ValueError("diff_review requires the findings schema")
        self.path = Path(cfg["raw_dir"], "diff-review-" + agent["name"] + ".json")
        phase = options["phase"]
        self.artifact = Path(options["file"])
        self.patch = self.artifact.read_bytes().decode()
        if not self.patch.strip():
            raise ValueError("empty review artifact")
        brief = Path(options["brief_file"]).read_text(encoding="utf-8") if options.get("brief_file") else ""
        self.binding = {key: agent.get(key) for key in
                        ("name", "cli", "model", "effort", "tool_output_token_limit")}
        self.binding.update(schema=digest(schema), brief=digest(brief.encode()))
        self.binding["work"] = digest(json.dumps(cfg["work"]["id"]).encode())
        self.binding["part"] = cfg["work"].get("part", "main")
        self.binding["cycle"] = cfg["work"]["cycle"]
        self.after = cfg["work"]["after"]
        self.snapshot = snapshot
        self.agent = dict(agent, session_id=None, required_ids=[])
        self.info = dict(phase=phase, full_bytes=len(self.patch.encode()),
                         artifact_hash=digest(self.patch.encode()))
        self.final_input = dict(fingerprint=cfg["expected_fingerprint"],
                                artifact=self.info["artifact_hash"], brief=self.binding["brief"])
        if phase == "update":
            try:
                self.resume(options, agent)
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                self.info.update(phase="restart", fallback=str(exc) if type(exc) is ValueError
                                 else "missing checkpoint or cannot compare versions")
        elif agent.get("session_id") or agent.get("required_ids") or options.get("replies"):
            raise ValueError("initial and final reviews require a fresh session without history")
        elif phase == "final" and self.path.exists():
            previous = json.loads(self.path.read_bytes())
            if not isinstance(previous, dict):
                raise ValueError("invalid review checkpoint")
            if "final_input" in previous and previous["final_input"] != self.final_input:
                raise ValueError("final input changed since clean update, rebuild and start a full review")
        if self.info["phase"] != "update":
            self.prompt = full_prompt(self.patch, brief)
            self.info["sent_bytes"] = self.info["full_bytes"]
        # A failed or interrupted turn may have advanced the CLI session.
        # Never resume it against the earlier patch again.
        pending = {"final_input": self.final_input} if phase == "final" else {}
        write_record(self.path, json.dumps(pending).encode())

    def resume(self, options, agent):
        data = self.path.read_bytes()
        if digest(data) != options.get("checkpoint"):
            raise ValueError("checkpoint mismatch")
        saved = json.loads(data)
        if (not isinstance(saved, dict) or saved.get("total") != self.after or not agent.get("session_id")
                or saved["session_id"] != agent["session_id"]
                or self.binding != saved["binding"]):
            raise ValueError("session or judge settings changed")
        allowed = options.get("fix_paths", [])
        if not isinstance(allowed, list) or not all(isinstance(p, str) for p in allowed):
            raise ValueError("invalid fix_paths")
        changed = check_changes(saved["snapshot"], self.snapshot, set(allowed))
        delta, paths = version_delta(self.snapshot["root"], patch_base(self.snapshot),
                                     saved["patch"], self.patch)
        if not paths <= set(allowed):
            raise ValueError("unexpected patch changes")
        if changed - paths:
            raise ValueError("project changes missing from delta")
        if not delta and self.patch != saved["patch"]:
            raise ValueError("different artifacts without a verifiable code delta")
        if len(delta.encode()) >= self.info["full_bytes"]:
            raise ValueError("delta as large as full artifact")
        replies = options.get("replies", {})
        ids = saved["ids"]
        if (not isinstance(replies, dict) or set(replies) != set(ids)
                or any(not isinstance(v, str) or not v.strip() for v in replies.values())
                or agent.get("required_ids") and set(agent["required_ids"]) != set(ids)):
            raise ValueError("missing or unexpected finding replies")
        self.prompt = UPDATE.format(replies=json.dumps(replies, ensure_ascii=False),
                                    changes=delta or "(No code changes. Verify the replies.)")
        self.agent.update(session_id=saved["session_id"], required_ids=ids)
        self.info["sent_bytes"] = len(delta.encode())

    def finish(self, result, ok):
        self.info["status"] = "INCOMPLETE"
        if not ok:
            return self.info
        verdict = result["structured"]["verdict"]
        self.info["status"] = verdict
        if self.info["phase"] == "update" and verdict == "CLEAN":
            self.info["status"] = "FINAL_REQUIRED"
            record = dict(final_input=self.final_input)
        elif verdict == "CHANGES_REQUESTED" and result.get("session_id"):
            ids = [f["id"] for f in result["structured"]["findings"]
                   if f["status"] == "open" and not f["pre_existing"] and f["severity"] != "nit"]
            record = dict(total=self.after + 1, snapshot=self.snapshot, binding=self.binding, patch=self.patch,
                          session_id=result["session_id"], ids=ids)
        else:
            record = {}
        data = json.dumps(record, ensure_ascii=True).encode()
        try:
            write_record(self.path, data)
            if "session_id" in record:
                self.info["checkpoint"] = digest(data)
        except OSError:
            self.info["warning"] = "cannot save checkpoint, restart with the full artifact"
        return self.info
