#!/usr/bin/env python3
"""Propose an immutable, CI-qualified Foundation main commit, never deploy it."""
import argparse
import json
import os
import re
import stat
import subprocess
import tempfile
import tomllib
from pathlib import Path

from github_api import get_json

REPOSITORY = "closure-labs/foundation"
WORKFLOW = ".github/workflows/check.yml"
ORIGIN = {"type": "github", "owner": "closure-labs", "repo": "foundation"}
MAIN = "github:" + REPOSITORY + "/main"
PINS = Path(".tack/pins.toml")
LOCK = Path(".tack/pins.lock.json")
RECEIPT = Path("sources/foundation.json")


def capture(command, **kwargs):
    return subprocess.run(command, check=True, text=True, capture_output=True,
                          timeout=600, **kwargs).stdout


def api(path):
    return get_json("repos/" + REPOSITORY + "/" + path,
                    public=os.environ.get("FINITE_FOUNDATION_PUBLIC_API") == "1")


def main_revision():
    value = api("git/ref/heads/main")
    obj = value.get("object", {})
    if value.get("ref") != "refs/heads/main" or obj.get("type") != "commit" or not re.fullmatch(r"[a-f0-9]{40}", obj.get("sha", "")):
        raise ValueError("Foundation main is not an immutable commit")
    return obj["sha"]


def qualification(rev):
    """No stale-success fallback: the latest canonical run/attempt must pass."""
    workflow = api("actions/workflows/check.yml")
    if (type(workflow.get("id")) is not int or workflow["id"] <= 0
            or workflow.get("path") != WORKFLOW or workflow.get("state") != "active"):
        raise ValueError("Foundation CI workflow identity differs")
    result = api(f"actions/workflows/{workflow['id']}/runs?branch=main&event=push&head_sha={rev}&per_page=100")
    runs = result.get("workflow_runs")
    if not isinstance(runs, list) or type(result.get("total_count")) is not int or result["total_count"] != len(runs):
        raise ValueError("Foundation CI run inventory is incomplete")
    if not runs:
        return None
    for run in runs:
        if type(run.get("run_number")) is not int or type(run.get("id")) is not int:
            raise ValueError("Foundation CI run identity is malformed")
    selected = max(runs, key=lambda run: (run["run_number"], run["id"]))
    run = api(f"actions/runs/{selected['id']}")
    if (run.get("id") != selected["id"] or run.get("workflow_id") != workflow["id"]
            or run.get("path") != WORKFLOW or run.get("head_sha") != rev
            or run.get("head_branch") != "main" or run.get("event") != "push"
            or run.get("repository", {}).get("full_name") != REPOSITORY
            or run.get("head_repository", {}).get("full_name") != REPOSITORY
            or type(run.get("run_attempt")) is not int or run["run_attempt"] <= 0):
        raise ValueError("Foundation CI run is not the canonical main push")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        return None
    jobs = api(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    if not isinstance(jobs.get("jobs"), list) or jobs.get("total_count") != len(jobs["jobs"]):
        raise ValueError("Foundation CI job inventory is incomplete")
    gates = [job for job in jobs["jobs"] if job.get("name") == "CI gate"]
    if (len(gates) != 1 or gates[0].get("status") != "completed"
            or gates[0].get("conclusion") != "success" or gates[0].get("head_sha") != rev):
        raise ValueError("Foundation CI gate did not qualify this revision")
    # Reruns can begin while attempt-specific jobs are fetched. Never certify
    # an old attempt using a run snapshot from before that read.
    if api(f"actions/runs/{run['id']}") != run:
        return None
    return {"workflow": WORKFLOW, "runId": run["id"], "runAttempt": run["run_attempt"],
            "url": f"https://github.com/{REPOSITORY}/actions/runs/{run['id']}"}


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def validate_metadata(metadata):
    if (not isinstance(metadata, dict)
            or type(metadata.get("schema")) is not int or metadata["schema"] != 1
            or type(metadata.get("compatibility")) is not int or metadata["compatibility"] != 1
            or not matches(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", metadata.get("version"))):
        raise ValueError("Foundation source metadata or compatibility is unsupported")


def validate_pin(pin, rev):
    if (not isinstance(pin, dict) or pin.keys() != ORIGIN.keys() | {"rev", "narHash", "lastModified"}
            or any(pin.get(key) != value for key, value in ORIGIN.items())
            or not matches(r"[0-9a-f]{40}", rev) or pin.get("rev") != rev
            or not matches(r"sha256-[A-Za-z0-9+/]{43}=", pin.get("narHash"))
            or type(pin.get("lastModified")) is not int or pin["lastModified"] <= 0):
        raise ValueError("Foundation Tack pin differs from its immutable source")


def snapshot(root):
    before = {path: (root / path).read_bytes() for path in (PINS, LOCK, RECEIPT)}
    pins = tomllib.loads(before[PINS].decode())
    if (pins["inputs"].get("foundation") != {"url": MAIN}
            or pins.get("tack", {}).get("type", "flake") != "flake"):
        raise ValueError("Expected the Foundation main flake pin in the Tack manifest")
    lock = json.loads(before[LOCK])
    current = json.loads(before[RECEIPT])
    validate_metadata(current)
    validate_pin(lock["foundation"], current.get("rev"))
    if lock["$declared"].get("foundation") != MAIN or lock["foundation"]["narHash"] != current.get("narHash"):
        raise ValueError("Foundation Tack lock differs from its manifest or CI receipt")
    return before, lock, current


def exact_source(rev):
    if not matches(r"[0-9a-f]{40}", rev):
        raise ValueError("Foundation revision must be a full commit")
    # Resolve the source without evaluating its outputs or resolving a moving ref.
    expression = ("let source = builtins.fetchTree { type = \"github\"; owner = \"closure-labs\"; "
                  f"repo = \"foundation\"; rev = \"{rev}\"; }}; in {{ "
                  "pin = { inherit (source) rev narHash lastModified; }; "
                  "metadata = builtins.fromJSON (builtins.readFile (source.outPath + \"/foundation.json\")); }")
    source = json.loads(capture(["nix", "eval", "--extra-experimental-features", "fetch-tree",
                                 "--json", "--expr", expression]))
    locked = {**ORIGIN, **source["pin"]}
    validate_pin(locked, rev)
    metadata = source["metadata"]
    validate_metadata(metadata)
    return locked, {**metadata, "rev": rev, "narHash": locked["narHash"]}


def replace(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), stat.S_IMODE(path.stat().st_mode))
            stream.write(content)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def update(root, rev, evidence, *, check=False):
    before, lock, current = snapshot(root)
    locked, metadata = exact_source(rev)
    if tuple(map(int, metadata["version"].split("."))) < tuple(map(int, current["version"].split("."))):
        raise ValueError("Foundation milestone version would move backwards")
    comparison = api(f"compare/{current['rev']}...{rev}")
    if (comparison.get("status") != "ahead"
            or comparison.get("base_commit", {}).get("sha") != current["rev"]
            or comparison.get("merge_base_commit", {}).get("sha") != current["rev"]):
        raise ValueError("Foundation update is not a forward main descendant")
    lock["foundation"] = locked
    after = {path: (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
             for path, value in ((LOCK, lock), (RECEIPT, {**metadata, "upstreamCI": evidence}))}
    if main_revision() != rev or qualification(rev) != evidence:
        raise ValueError("Foundation qualification changed while preparing the proposal")
    if any((root / path).read_bytes() != data for path, data in before.items()):
        raise ValueError("Foundation pins or CI receipt changed while preparing the proposal")
    if check:
        return metadata

    written = []
    try:
        for path, data in after.items():
            if (root / path).read_bytes() != before[path]:
                raise ValueError(f"{path} changed while writing the Foundation proposal")
            written.append(path)
            replace(root / path, data)
    except BaseException:
        for path in reversed(written):
            if (root / path).read_bytes() == after[path]:
                replace(root / path, before[path])
        raise
    return metadata


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report a qualified candidate without changing pins")
    parser.add_argument("output", type=Path, nargs="?", help="append results to a GitHub Actions output file")
    args = parser.parse_args(argv)
    root = Path(os.environ.get("FINITE_SOURCE_ROOT", Path.cwd()))
    _, _, current = snapshot(root)
    rev = main_revision()
    changed = False
    status = "current"
    if rev != current["rev"]:
        evidence = qualification(rev)
        status = "waiting-for-main-ci"
        if evidence is not None:
            current = update(root, rev, evidence, check=args.check)
            changed = not args.check
            status = "qualified-main" if changed else "update-available"
    output = (f"changed={str(changed).lower()}\nrelease={current['version']}\n"
              f"revision={current['rev']}\nstatus={status}\n")
    if args.output is not None:
        with args.output.open("a") as stream:
            stream.write(output)
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
