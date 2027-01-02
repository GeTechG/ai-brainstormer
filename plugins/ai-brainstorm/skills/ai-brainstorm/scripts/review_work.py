"""Private respondent state for explicit reviews. Never used to build a prompt."""
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import subprocess

from diff_review import digest, write_record


CAUSE = ("invariant", "owner", "mechanism")
DECISION = ("acceptance", *CAUSE, "attempts", "counterexamples", "false_assumption",
            "alternative", "narrowing", "compatibility", "choice", "evidence",
            "continue_if", "stop_if", "tests", "consultation")
EXTEND_FIELDS = ("authorization", "reason")
EXTEND_LIMITS = ("max_total", "max_rounds")
PLACEHOLDERS = ("n/a", "todo", "tbd", "none", "-", "...")
DEFAULTS = dict(review_at=10, block_at=20, max_total=None)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def string(value):
    require(isinstance(value, str) and value.strip(), "expected nonempty text")
    return " ".join(value.split())


def fields(obj, names):
    require(isinstance(obj, dict), "expected an object")
    return {k: string(obj.get(k)) for k in names}


def number(n, minimum=1):
    require(type(n) is int and n >= minimum, "invalid round or limit")
    return n


def cause_key(obj):
    return key([obj[k].casefold() for k in CAUSE])


def key(value):
    return digest(json.dumps(value, sort_keys=True).encode()).split(":")[1]


@contextmanager
def locked(path):
    # Keep the lock across launch. A killed parent releases it automatically.
    # Contending callers retry the same slot, never wait on a stale snapshot.
    with path.open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("review busy, retry the same slot after checking status")
        yield


def location(root, identity):
    common = subprocess.check_output(
        ["git", "-C", root, "rev-parse", "--git-common-dir"], timeout=20)
    directory = Path(root, common.decode().rstrip("\n"), "ai-review-work")
    directory.mkdir(mode=0o700, exist_ok=True)
    return directory / (key(identity) + ".json")


def initial():
    return dict(version=1, total=0, cycles={}, current=None, issues={}, decisions=[],
                extensions=[], causes={}, policy={}, last=None, rounds=[])


def configure(state, cfg, work):
    policy = state["policy"]
    supplied = work.get("policy", {})
    require(isinstance(supplied, dict) and supplied.keys() <= DEFAULTS.keys(), "invalid policy")
    for name, default in DEFAULTS.items():
        old = policy.get(name)
        value = supplied.get(name, policy.get(name, default))
        if value is not None or name != "max_total":
            number(value)
        require(old is None or value is not None and value <= old, "cannot relax work limits")
        policy[name] = value
    require(policy["review_at"] <= policy["block_at"], "review_at exceeds block_at")
    if "max_rounds" in cfg:
        limit = number(cfg["max_rounds"])
        require(limit <= state.get("max_rounds", limit), "cannot increase max_rounds")
        state["max_rounds"] = limit
    state.setdefault("max_rounds", 10)


def pending(state):
    return [i for i, issue in state["issues"].items() if "cause" not in issue]


def unanswered(state):
    return {f["cause"] for f in state["issues"].values()
            if "cause" in f and "response" not in f and "closure" not in f}


def request(state):
    """Permission for another repair. Never a test for CLEAN."""
    total, policy = state["total"], state["policy"]
    decisions = state["decisions"]
    last = decisions[-1]["total"] if decisions else -1
    repeated = [c for c, cause in state["causes"].items()
                if (cause["failures"] >= 2 and cause["failed_at"] > last)
                or ("reviewed" in cause and cause["reported"] > cause["reviewed"])]
    hard = total >= policy["block_at"]
    if (hard and last < total) or last < policy["review_at"] <= total or repeated:
        kind = "exception" if hard else "architecture"
        required = [*DECISION, "strategy"]
        if hard:
            required.append("authorization")
        return dict(work=state["key"], kind=kind, total=total, repeated=repeated, required=required,
                    conditional={"addresses": "copy repeated when nonempty",
                                 "new_grounds": "required to retain or repeat the previous choice"},
                    resume="Consult the project advisor or user. Supply --work decide --record FILE "
                           "with this ticket, strategy and evidence. Recheck status before edits.")


def budget_request(state):
    """Owner-only ticket for extending budget limits. Never relaxes review_at or block_at."""
    return dict(work=state["key"], kind="budget", total=state["total"],
                max_total=state["policy"]["max_total"], max_rounds=state["max_rounds"],
                extensions=len(state.get("extensions", [])), required=list(EXTEND_FIELDS),
                limits=list(EXTEND_LIMITS),
                resume="Obtain explicit owner approval. Supply --work extend --record FILE "
                       "with this ticket, new max_total and/or max_rounds, authorization "
                       "and reason. Recheck status before edits.")


def used_authorizations(state):
    return {item["authorization"].casefold()
            for group in (state.get("decisions", ()), state.get("extensions", ()))
            for item in group if "authorization" in item}


def status(state, fp):
    slot = state["current"]
    last = state["last"] or {}
    same = last.get("fingerprint") == fp
    if slot:
        action = "resume" if slot["fingerprint"] == fp else "drift"
    elif pending(state):
        action = "classify"
    elif same and last["status"] in ("CLEAN", "CLOSED"):
        action = last["status"]
    elif state["policy"]["max_total"] and state["total"] >= state["policy"]["max_total"]:
        action = "limit"
    elif same and last["status"] == "FINAL_REQUIRED":
        action = "FINAL_REQUIRED"
    elif last.get("status") == "CLOSED":
        action = "reopen_full"
    elif request(state):
        action = "decide"
    else:
        action = "continue"
    result = dict(total=state["total"], action=action, pending=pending(state),
                  open=[i for i, f in state["issues"].items() if "closure" not in f],
                  policy=state["policy"], max_rounds=state["max_rounds"])
    result["unanswered"] = sorted(unanswered(state))
    if state["cycles"]:
        result["cycle"] = state["active"]
        result["round"] = state["cycles"][state["active"]]
    if action == "decide":
        result["request"] = request(state)
    elif action == "limit":
        result["request"] = budget_request(state)
    return result


def classify(state, record):
    ids = pending(state)
    require(ids and isinstance(record, dict) and set(record) == set(ids),
            "classify every pending observation by its local key")
    for i in ids:
        issue = state["issues"][i]
        triple = fields(record[i], CAUSE)
        code = cause_key(triple)
        cause = state["causes"].setdefault(code, dict(**triple, failures=0))
        cause["reported"] = issue["round"]
        issue["cause"] = code
        # A fix remains falsifiable even after a clean pass and cleanup.
        if "fix" in cause and issue["round"] > cause["fix"]["after"]:
            issue["failed_fix"] = cause.pop("fix")
            cause["failures"] += 1
            cause["failed_at"] = issue["round"]


def decide(state, record):
    ticket = request(state)
    require(ticket and isinstance(record, dict) and record.get("ticket") == ticket,
            "missing or stale architecture ticket")
    data = fields(record, ticket["required"])
    require(not any(v.casefold() in PLACEHOLDERS for v in data.values()),
            "incomplete architecture record")
    code = cause_key(data)
    if ticket["repeated"]:
        require(code in ticket["repeated"], "decision must address the repeated mechanism")
        require(record.get("addresses") == ticket["repeated"], "address every repeated mechanism")
    current = unanswered(state)
    if not ticket["repeated"] and current:
        require(code in current, "decision must address a current mechanism")
    data["addresses"] = ticket["repeated"] or ([code] if code in state["causes"] else [])
    strategy = data["strategy"]
    require(strategy in ("redesign", "narrow", "retain"), "unknown strategy")
    require(data["choice"].casefold() != data["alternative"].casefold(),
            "need a distinct alternative")
    if strategy == "retain" or any(d["choice"].casefold() == data["choice"].casefold()
                                   for d in state["decisions"]):
        data.update(fields(record, ["new_grounds"]))
        require(data["new_grounds"].casefold() not in PLACEHOLDERS,
                "retain requires new grounds")
    for previous in state["decisions"]:
        for name in ("evidence", "new_grounds", "authorization"):
            if name in data:
                require(data[name].casefold() != previous.get(name, "").casefold(),
                        "reused decision grounds")
    if "authorization" in data:
        require(data["authorization"].casefold() not in used_authorizations(state),
                "reused decision grounds")
    for c in data["addresses"]:
        state["causes"][c]["reviewed"] = state["total"]
    state["decisions"].append(dict(**data, total=state["total"], kind=ticket["kind"]))


def extend(state, record):
    """Explicit owner budget extension. Preserves all history and review thresholds."""
    require(not state["current"], "finish or abandon the active round before extending budget")
    ticket = budget_request(state)
    allowed = {"ticket", *EXTEND_FIELDS, *EXTEND_LIMITS}
    require(isinstance(record, dict) and record.keys() <= allowed,
            "invalid budget extension record")
    require(record.get("ticket") == ticket, "missing or stale budget ticket")
    data = fields(record, EXTEND_FIELDS)
    require(not any(v.casefold() in PLACEHOLDERS for v in data.values()),
            "incomplete budget extension record")
    require(data["authorization"].casefold() not in used_authorizations(state),
            "reused authorization")
    before, after = {}, {}
    if "max_total" in record:
        old = state["policy"]["max_total"]
        require(old is not None, "max_total is not set; tighten via config instead")
        value = number(record["max_total"])
        require(value > old and value > state["total"],
                "max_total must exceed current limit and completed rounds")
        before["max_total"], after["max_total"] = old, value
    if "max_rounds" in record:
        old = state["max_rounds"]
        value = number(record["max_rounds"])
        require(value > old, "max_rounds must exceed current limit")
        before["max_rounds"], after["max_rounds"] = old, value
    require(after, "specify a higher max_total or max_rounds")
    if "max_total" in after:
        state["policy"]["max_total"] = after["max_total"]
    if "max_rounds" in after:
        state["max_rounds"] = after["max_rounds"]
    entry = dict(total=state["total"], before=before, after=after, **data)
    if state["cycles"]:
        entry["cycle"] = state["active"]
        entry["round"] = state["cycles"][state["active"]]
    state.setdefault("extensions", []).append(entry)


def close(state, record, info):
    require(info["action"] == "CLEAN", "current independent full CLEAN required")
    evidence = fields(record, ["coverage"])
    resolutions = record.get("resolutions", {})
    require(isinstance(resolutions, dict) and set(resolutions) == set(info["open"]),
            "reconcile every material issue")
    for i, item in resolutions.items():
        resolution = fields(item, ["status", "evidence"])
        require(resolution["status"] in ("resolved", "rebutted"), "invalid closure")
        state["issues"][i]["closure"] = dict(**resolution, round=state["total"])
    state["last"].update(status="CLOSED", **evidence)


def migrate(state, record):
    """Explicit, one-time import. Legacy round numbers alone are ambiguous."""
    require(isinstance(record, dict) and not state["cycles"] and not state["total"]
            and not state["current"], "import requires unused identity")
    state["total"] = number(record["total"])
    state["baseline"] = string(record["source"])
    require(isinstance(record["issues"], list), "expected legacy issues")
    for i, row in enumerate(record["issues"], 1):
        issue = fields(row, ["id", "file", "line", "evidence", "status"])
        require(issue["status"] in ("open", "resolved", "rebutted"), "invalid legacy status")
        issue["round"] = number(row["round"])
        require(issue["round"] <= state["total"], "invalid legacy round")
        if issue["status"] != "open":
            issue["closure"] = dict(status=issue["status"], evidence=issue["evidence"])
        state["issues"][str(i)] = issue
        classify(state, {str(i): row})
        cause = state["causes"][issue["cause"]]
        cause["failures"] = max(cause["failures"], number(row["failures"], 0))
        cause["failed_at"] = state["total"]
        if "last_fix" in row:
            cause["fix"] = dict(after=state["total"], evidence=string(row["last_fix"]))


def responses(state, work, fp):
    """One response per newly reported mechanism, even for several chunks."""
    supplied = work.get("responses", {})
    require(isinstance(supplied, dict) and set(supplied) == unanswered(state),
            "supply work.responses for each unanswered cause (see --work status)")
    for code, reply in supplied.items():
        item = fields(reply, ["action", "evidence"])
        require(item["action"] in ("fixed", "rebutted"), "invalid response")
        if item["action"] == "fixed":
            require((state["last"] or {}).get("fingerprint") != fp, "fix requires changed snapshot")
            state["causes"][code]["fix"] = dict(after=state["total"], evidence=item["evidence"])
        for issue in state["issues"].values():
            if issue["cause"] == code and "closure" not in issue and "response" not in issue:
                issue["response"] = item


def inputs(cfg):
    """Bind the final check to the actual artifact, including across raw directories."""
    if "diff_review" in cfg:
        options = cfg["diff_review"]
        return [digest(Path(options[k]).read_bytes()) if options.get(k) else None
                for k in ("file", "brief_file")]
    return [digest(Path(a["frozen_diff_file"]).read_bytes())
            for a in cfg["agents"] if "frozen_diff_file" in a]


def prepare(state, cfg, work, fp):
    cycle = string(work.get("cycle"))
    rnd = number(cfg.get("round"))
    after = number(work.get("after"), 0)
    parts = work.get("parts", ["main"])
    part = string(work.get("part", "main"))
    require(isinstance(parts, list) and all(string(p) == p for p in parts)
            and len(set(parts)) == len(parts) and part in parts, "invalid part manifest")
    require(rnd <= state["max_rounds"], "max_rounds exhausted")
    require(isinstance(cfg.get("diff_review", {}), dict), "invalid diff_review")
    phase = cfg.get("diff_review", {}).get("phase")
    fresh = phase != "update" and not any(a.get("session_id") for a in cfg["agents"])
    require(fresh or rnd < state["max_rounds"], "reserve last round for a fresh full pass")
    require(fresh or after + 1 != state["policy"]["max_total"], "reserve final user round")
    slot = state["current"]
    if not slot:
        last = state["last"]
        repartition = last and parts != last["parts"]
        if repartition:
            string(work.get("repartition"))
        require(after == state["total"], "stale work.after, check --work status")
        cycles = state["cycles"]
        new_cycle = cycle not in cycles
        if new_cycle:
            require(rnd == 1 and fresh, "new cycle requires a fresh first round")
        else:
            require(cycle == state["active"] and rnd == cycles[cycle] + 1,
                    "cycle retired or round already recorded")
        info = status(state, fp)
        action = info["action"]
        require(action in ("continue", "reopen_full", "FINAL_REQUIRED"),
                "review paused: " + action)
        final = action == "FINAL_REQUIRED"
        if final:
            require(fresh and parts == state["last"]["parts"], "independent full final required")
        full = bool(new_cycle or final or repartition or last and last["status"] in
                    ("ABANDONED", "CLEAN", "CLOSED", "FINAL_REQUIRED"))
        require(fresh or not full, "fresh full review required")
        responses(state, work, fp)
        cycles[cycle] = rnd
        state["active"] = cycle
        state["current"] = slot = dict(cycle=cycle, round=rnd, after=after, parts=parts,
                                       fingerprint=fp, done={}, final=final, attempts=0,
                                       full=full, fixes=bool(work.get("responses")),
                                       provisional={}, retries={})
    maximum = state["policy"]["max_total"]
    require(maximum is None or after < maximum, "user round limit reached")
    require((cycle, rnd, after, parts) == (slot["cycle"], slot["round"], slot["after"], slot["parts"]),
            "resume the unfinished round with its original manifest")
    require(slot["fingerprint"] == fp, "snapshot drift, abandon incomplete coverage first")
    require(fresh or not slot["full"], "fresh full review required for every part")
    if "in_flight" in slot:
        slot["retries"][slot.pop("in_flight")] = "interrupted"
    if part in slot["retries"]:
        require(fresh or "diff_review" in cfg, "retry interrupted judge in a fresh session")
        if phase == "update":
            # Never resume a possibly advanced provider thread, even with a restored checkpoint.
            cfg["diff_review"]["checkpoint"] = None
    require(part not in slot["done"], "part already recorded")
    artifact = inputs(cfg)
    if slot["final"]:
        require(fresh and artifact == state["last"]["done"][part]["input"],
                "final input changed or session resumed")
    slot["attempts"] += 1
    slot["in_flight"] = part
    return part, artifact


def finish(state, cfg, part, artifact, out):
    slot = state["current"]
    slot.pop("in_flight")
    results = out["results"]
    failure = None
    if not out["ok"]:
        failure = "timeout" if any(r.get("timed_out") for r in results) else "error"
        slot["retries"][part] = failure
        if out["git_guard"].get("fingerprint") != slot["fingerprint"]:
            return
    require(inputs(cfg) == artifact, "artifact changed during review")
    # Keep material reports from valid judges even if another specialist fails.
    # An incomplete batch cannot establish closure or consume a second round.
    reports = slot["provisional"].setdefault(part, {})
    confirmations = []
    for result in results:
        if not result["ok"]:
            continue
        if result["structured"]["verdict"] == "INCOMPLETE":
            failure = failure or "INCOMPLETE"
        for f in result["structured"]["findings"]:
            if f["severity"] == "nit" or f["pre_existing"]:
                continue
            if f["status"] != "open":
                confirmations.append(dict(judge=result["name"], id=f["id"],
                                          status=f["status"], evidence=f["evidence"]))
                continue
            obs = {k: f[k] for k in ("id", "file", "line", "claim", "evidence", "status")}
            obs.update(judge=result["name"], part=part)
            reports.setdefault(key(obs), obs)
    if failure:
        slot["retries"][part] = failure
        return
    slot["retries"].pop(part, None)
    if not slot["done"]:
        state["total"] += 1
    changes = bool(reports)
    publish_reports(state, slot["provisional"].pop(part))
    incremental = out.get("diff_review", {})
    update = incremental.get("phase") == "update" or (
        not incremental and any(a.get("session_id") for a in cfg["agents"]))
    verdict = "CHANGES_REQUESTED" if changes else "FINAL_REQUIRED" if update else "CLEAN"
    slot["done"][part] = dict(input=artifact, status=verdict, confirmations=confirmations,
                              phase=incremental.get("phase", "update" if update else "full"))
    if len(slot["done"]) == len(slot["parts"]):
        statuses = {p["status"] for p in slot["done"].values()}
        slot["status"] = next(s for s in ("CHANGES_REQUESTED", "FINAL_REQUIRED", "CLEAN")
                              if s in statuses)
        archive(state, slot)


def publish_reports(state, reports):
    for obs in reports.values():
        state["issues"][str(len(state["issues"]) + 1)] = dict(**obs, round=state["total"])


def archive(state, slot):
    if any(slot["provisional"].values()):
        # Abandoning a partial snapshot with substantive findings still counts.
        if not slot["done"]:
            state["total"] += 1
        for reports in slot["provisional"].values():
            publish_reports(state, reports)
    slot.pop("provisional")
    summary = {k: slot[k] for k in ("cycle", "round", "fingerprint", "attempts", "status")}
    summary["kind"] = "final" if slot["final"] else "verification" if slot["fixes"] else "full"
    summary["phases"] = {k: v["phase"] for k, v in slot["done"].items()}
    summary["confirmations"] = [c for p in slot["done"].values() for c in p["confirmations"]]
    state["rounds"].append(dict(**summary, total=state["total"]))
    state["last"], state["current"] = slot, None


def bind_directory(cfg, identity):
    # Exclusive creation prevents two identities racing to own one checkpoint.
    marker = Path(cfg["raw_dir"], ".review-work")
    try:
        with marker.open("x") as f:
            f.write(identity)
    except FileExistsError:
        require(marker.read_text() == identity, "raw directory belongs to another work.id")


def stop_reason(root, identity):
    """Stop hooks can yield to a pending explicit review, never authorize repairs."""
    path = location(root, string(identity))
    if not path.exists():
        return None
    with locked(path.with_suffix(".lock")):
        state = json.loads(path.read_bytes())
        last = state["last"] or {}
        action = status(state, last.get("fingerprint", ""))["action"]
        if action in ("resume", "classify", "decide", "limit", "FINAL_REQUIRED"):
            return ("Explicit ai-review requires %s. Stop allowed. Check --work status "
                    "before any more repairs." % action)


def validate_extend_config(state, work):
    supplied = work.get("policy", {})
    require(isinstance(supplied, dict) and supplied.keys() <= DEFAULTS.keys(), "invalid policy")
    for name in ("review_at", "block_at"):
        if name in supplied:
            value = number(supplied[name])
            require(value <= state["policy"][name], "cannot relax work limits")


def run(cfg, guard, launch, action=None, record=None):
    work = cfg.get("work")
    require(isinstance(work, dict) and work.get("id"), "explicit review requires work.id")
    identity = string(work["id"])
    require(identity == work["id"], "use a canonical work.id")
    fp = guard["fingerprint"]
    path = location(guard["git_root"], identity)
    with locked(path.with_suffix(".lock")):
        exists = path.exists()
        state = json.loads(path.read_bytes()) if exists else initial()
        require(isinstance(state, dict) and state.get("version") == 1, "unsupported work history version")
        require(state.setdefault("key", path.stem) == path.stem, "work identity mismatch")
        state.setdefault("extensions", [])
        if action == "extend":
            require(exists, "no existing work history to extend")
            validate_extend_config(state, work)
        elif action != "status" or not exists:
            configure(state, cfg, work)
        info = status(state, fp)

        def save():
            write_record(path, json.dumps(state).encode())

        try:
            if action == "status":
                out = dict(ok=True, work=info, history=state)
                if exists and not state["current"]:
                    out["budget_request"] = budget_request(state)
                return out
            require(cfg.get("expected_fingerprint") == fp, "pin expected_fingerprint")
            if action:
                if action == "import":
                    migrate(state, record)
                elif action == "extend":
                    extend(state, record)
                elif action == "abandon":
                    require(info["action"] == "drift", "only abandon coverage on snapshot drift")
                    slot = state["current"]
                    slot.update(status="ABANDONED", reason=fields(record, ["reason"])["reason"])
                    archive(state, slot)
                elif action == "close":
                    part = work.get("part", "main")
                    require(info["action"] == "CLEAN" and inputs(cfg) == state["last"]["done"][part]["input"],
                            "current independent full CLEAN with matching input required")
                    close(state, record, info)
                else:
                    require(action == info["action"], "unexpected work transition")
                    if action == "classify":
                        classify(state, record)
                    elif action == "decide":
                        decide(state, record)
                    else:
                        raise ValueError("unknown work action")
                out = dict(ok=True)
            else:
                part, artifact = prepare(state, cfg, work, fp)
                bind_directory(cfg, path.stem)
                save()
                out = launch()
                finish(state, cfg, part, artifact, out)
            save()
            out["work"] = status(state, fp)
            return out
        except ValueError as exc:
            return dict(ok=False, results=[], error=str(exc), work=info)
