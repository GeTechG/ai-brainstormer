#!/usr/bin/env python3
"""Check joint-research report citations against evidence.json, entirely offline."""

import argparse
import json
from pathlib import Path
import re


TAG = re.compile(r"\[(C\d+)(?::([^\]]+))?\]")
URL = re.compile(r"https?://[^\s`<>\"|]+", re.I)
LOCAL = re.compile(r"([^:\n]+):(\d+)(?:-(\d+))?")
LOCATION = re.compile(r"`([^`\n]+:\d+(?:-\d+)?)`|(?<![\w/])([\w./-]+:\d+(?:-\d+)?)(?![\w-])")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def index_claims(evidence):
    if (not isinstance(evidence, dict) or evidence.get("version") != 1
            or not isinstance(evidence.get("claims"), list)):
        raise ValueError("expected evidence version 1 and a claims array")
    claims = {}
    for item in evidence["claims"]:
        if not isinstance(item, dict) or not all(_text(item.get(k)) for k in
                                                ("id", "author", "claim", "scope", "status")):
            raise ValueError("each claim needs id, author, claim, scope and status")
        cid, status = item["id"], item["status"]
        if not re.fullmatch(r"C[1-9]\d*", cid) or cid in claims:
            raise ValueError(f"invalid or duplicate claim id: {cid}")
        sources, check = item.get("sources"), item.get("verification")
        if not isinstance(sources, list) or not all(map(_text, sources)):
            raise ValueError(f"{cid}: expected an array of source locators")
        if status == "unchecked" and check is None:
            claims[cid] = (status, set(sources))
            continue
        if (status not in ("supported", "contradicted", "unresolved")
                or not isinstance(check, dict) or check.get("verdict") != status
                or not _text(check.get("reviewer")) or check["reviewer"] == item["author"]
                or not _text(check.get("reason")) or check.get("source") not in sources):
            raise ValueError(f"{cid}: inconsistent status or missing independent verification")
        # An original source may be wrong. Only the actual check's locator
        # substantiates the reported verdict.
        claims[cid] = (status, {check["source"]})
    return claims


def _sources(line):
    found = set()

    def collect(match):
        url = match.group().rstrip(".,;:!?")
        for left, right in (("(", ")"), ("[", "]")):
            while url.endswith(right) and url.count(right) > url.count(left):
                url = url[:-1].rstrip(".,;:!?")
        found.add(url)
        return " "

    rest = URL.sub(collect, line)
    for quoted, bare in LOCATION.findall(rest):
        if quoted or not bare.split(":")[0].isdigit():
            found.add(quoted or bare)
    return found


def _check_local(source, root):
    match = LOCAL.fullmatch(source)
    if not match:
        raise ValueError("expected a project path with line numbers")
    path, start, end = match.groups()
    file = (root / path).resolve()
    if Path(path).is_absolute() or root not in file.parents or not file.is_file():
        raise ValueError("missing or outside the project")
    start, end = int(start), int(end or start)
    if 1 <= start <= end:
        with file.open("rb") as stream:
            for number, _ in enumerate(stream, 1):
                if number == end:
                    return
    raise ValueError("invalid or missing line range")


def check_report(report, evidence, root):
    claims = index_claims(evidence)
    errors, cited = [], {}
    fence = None
    for n, line in enumerate(report.splitlines(), 1):
        if fence:
            if re.fullmatch(fence[0] + "{%d,}" % len(fence), line.strip()):
                fence = None
            continue
        opening = FENCE.match(line)
        if opening:
            fence = opening.group(1)
            continue
        sources = _sources(line)
        allowed = set()
        for cid, label in TAG.findall(line):
            if cid not in claims:
                errors.append(f"line {n}: unknown claim {cid}")
                continue
            status, locators = claims[cid]
            cited[cid] = status
            if (label or "supported") != status:
                errors.append(f"line {n}: {cid} requires status {status}")
            if locators and not sources.intersection(locators):
                errors.append(f"line {n}: missing matching source for {cid}")
            allowed.update(locators)
        for source in sorted(sources - allowed):
            errors.append(f"line {n}: unattributed or mismatched source {source}")
        for source in sorted(sources & allowed):
            if not URL.fullmatch(source):
                try:
                    _check_local(source, root)
                except (OSError, ValueError, RuntimeError) as exc:
                    errors.append(f"line {n}: {source}: {exc}")
    if fence:
        errors.append("unterminated code fence")
    if not cited:
        errors.append("no tagged claims in report")
    return {"ok": not errors, "errors": errors, "cited": cited,
            "uncited": sorted(claims.keys() - cited.keys())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="brainstorms/<slug>")
    parser.add_argument("--project-dir", type=Path, help="defaults to the parent of brainstorms/")
    args = parser.parse_args()
    try:
        directory = args.run_dir.resolve()
        root = (args.project_dir or directory.parent.parent).resolve()
        evidence = json.loads((directory / "evidence.json").read_text(encoding="utf-8"))
        report = (directory / "final-plan.md").read_text(encoding="utf-8")
        result = check_report(report, evidence, root)
    except (ValueError, OSError, RuntimeError) as exc:
        result = {"ok": False, "errors": [str(exc)]}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
