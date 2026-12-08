#!/usr/bin/env python3
"""Propose a Tack pin for a qualified Foundation commit or maintenance release."""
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
RELEASE_WORKFLOW = ".github/workflows/release.yml"
ORIGIN = {"type": "github", "owner": "closure-labs", "repo": "foundation"}
REFERENCE = "github:" + REPOSITORY + "/"
MAIN = REFERENCE + "main"
NUMBER = r"(?:0|[1-9][0-9]*)"
SERIES = rf"{NUMBER}\.{NUMBER}"
VERSION = rf"{SERIES}\.{NUMBER}"
TAG = "v" + VERSION
RELEASE_LINE = "release-" + SERIES
PINS = Path(".tack/pins.toml")
LOCK = Path(".tack/pins.lock.json")
RECEIPT = Path("sources/foundation.json")
TRACK = Path("sources/foundation-release-line")


def capture(command, **kwargs):
    return subprocess.run(command, check=True, text=True, capture_output=True,
                          timeout=600, **kwargs).stdout


def api(path, *, missing=False):
    return get_json("repos/" + REPOSITORY + "/" + path,
                    missing=missing,
                    public=os.environ.get("FINITE_FOUNDATION_PUBLIC_API") == "1")


def branch_revision(branch, *, missing=False):
    ref = f"refs/heads/{branch}"
    value = api(f"git/ref/heads/{branch}", missing=missing)
    if value is None and missing:
        return None
    obj = value.get("object") if isinstance(value, dict) else None
    if (not isinstance(obj, dict) or value.get("ref") != ref
            or obj.get("type") != "commit" or not matches(r"[a-f0-9]{40}", obj.get("sha"))):
        raise ValueError(f"Unexpected Foundation branch ref for {branch}")
    return obj["sha"]


def main_revision():
    return branch_revision("main")


def qualification(rev, *, tag=None):
    """No stale-success fallback: the latest canonical run/attempt must pass."""
    path, ref, gate_name = ((RELEASE_WORKFLOW, tag, "Release validation / CI gate")
                            if tag else (WORKFLOW, "main", "CI gate"))
    workflow = api("actions/workflows/" + path.rsplit("/", 1)[-1])
    if (type(workflow.get("id")) is not int or workflow["id"] <= 0
            or workflow.get("path") != path or workflow.get("state") != "active"):
        raise ValueError("Foundation CI workflow identity differs")
    result = api(f"actions/workflows/{workflow['id']}/runs?branch={ref}&event=push&head_sha={rev}&per_page=100")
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
            or run.get("path") != path or run.get("head_sha") != rev
            or run.get("head_branch") != ref or run.get("event") != "push"
            or run.get("repository", {}).get("full_name") != REPOSITORY
            or run.get("head_repository", {}).get("full_name") != REPOSITORY
            or type(run.get("run_attempt")) is not int or run["run_attempt"] <= 0):
        raise ValueError(f"Foundation CI run is not the canonical push for {ref}")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        return None
    jobs = api(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100")
    if not isinstance(jobs.get("jobs"), list) or jobs.get("total_count") != len(jobs["jobs"]):
        raise ValueError("Foundation CI job inventory is incomplete")
    gates = [job for job in jobs["jobs"] if job.get("name") == gate_name]
    if (len(gates) != 1 or gates[0].get("status") != "completed"
            or gates[0].get("conclusion") != "success" or gates[0].get("head_sha") != rev):
        raise ValueError("Foundation CI gate did not qualify this revision")
    # Reruns can begin while attempt-specific jobs are fetched. Never certify
    # an old attempt using a run snapshot from before that read.
    if api(f"actions/runs/{run['id']}") != run:
        return None
    return {"workflow": path, "runId": run["id"], "runAttempt": run["run_attempt"],
            "url": f"https://github.com/{REPOSITORY}/actions/runs/{run['id']}"}


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def positive_int(value):
    return type(value) is int and value > 0


def release_url(tag):
    return f"https://github.com/{REPOSITORY}/releases/tag/{tag}"


def release_selection(tag, *, discover=False):
    path = f"releases/tags/{tag}"
    release = api(path, missing=True) if discover else api(path)
    if discover and (release is None or isinstance(release, dict) and (
            release.get("draft") is True or release.get("prerelease") is True or release.get("immutable") is False)):
        return None
    if (not isinstance(release, dict) or release.get("tag_name") != tag or not positive_int(release.get("id"))
            or release.get("draft") is not False or release.get("prerelease") is not False
            or release.get("immutable") is not True
            or not matches(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", release.get("published_at"))
            or release.get("html_url") != release_url(tag)):
        raise ValueError(f"Foundation {tag} is not a published immutable stable release")
    reference = api(f"git/ref/tags/{tag}")
    target = reference.get("object")
    if (reference.get("ref") != f"refs/tags/{tag}" or not isinstance(target, dict)
            or not matches(r"[a-f0-9]{40}", target.get("sha"))):
        raise ValueError(f"Unexpected Foundation release tag ref for {tag}")
    if target.get("type") == "tag":
        annotated = api(f"git/tags/{target['sha']}")
        if annotated.get("sha") != target["sha"] or annotated.get("tag") != tag:
            raise ValueError(f"Unexpected Foundation annotated tag for {tag}")
        target = annotated.get("object")
    if not isinstance(target, dict) or target.get("type") != "commit" or not matches(r"[a-f0-9]{40}", target.get("sha")):
        raise ValueError(f"Foundation release tag {tag} must resolve to a commit")
    return {"tag": tag, "rev": target["sha"], "id": release["id"], "url": release["html_url"]}


def version_key(version):
    return tuple(map(int, version.split(".")))


def line_tag_prefix(line):
    return "v" + line.removeprefix("release-") + "."


def is_forward_descendant(base, rev):
    comparison = api(f"compare/{base}...{rev}")
    return (comparison.get("status") == "ahead"
            and comparison.get("base_commit", {}).get("sha") == base
            and comparison.get("merge_base_commit", {}).get("sha") == base)


def check_line_membership(line, rev, tip):
    if tip is None or (tip != rev and not is_forward_descendant(rev, tip)):
        raise ValueError(f"Foundation release is not on {line}")


def tracked_release(line, current):
    tip = branch_revision(line, missing=True)
    if tip is None:
        return None
    prefix = line_tag_prefix(line)
    refs = api(f"git/matching-refs/tags/{prefix}")
    if not isinstance(refs, list) or any(not isinstance(ref, dict) or not isinstance(ref.get("ref"), str) for ref in refs):
        raise ValueError(f"Unexpected Foundation tag inventory for {line}")
    tags = {ref["ref"].removeprefix("refs/tags/") for ref in refs if ref["ref"].startswith("refs/tags/" + prefix)}
    versions = sorted((tag[1:] for tag in tags if matches(TAG, tag)), key=version_key, reverse=True)
    for version in versions:
        tag = "v" + version
        if version_key(version) < version_key(current["version"]) or tag == current.get("releaseTag"):
            break
        release = release_selection(tag, discover=True)
        if release is not None:
            check_line_membership(line, release["rev"], tip)
            return release
    return None


def validate_metadata(metadata):
    if (not isinstance(metadata, dict)
            or type(metadata.get("schema")) is not int or metadata["schema"] != 1
            or type(metadata.get("compatibility")) is not int or metadata["compatibility"] != 1
            or not matches(VERSION, metadata.get("version"))):
        raise ValueError("Foundation source metadata or compatibility is unsupported")


def validate_pin(pin, rev):
    if (not isinstance(pin, dict) or pin.keys() != ORIGIN.keys() | {"rev", "narHash", "lastModified"}
            or any(pin.get(key) != value for key, value in ORIGIN.items())
            or not matches(r"[0-9a-f]{40}", rev) or pin.get("rev") != rev
            or not matches(r"sha256-[A-Za-z0-9+/]{43}=", pin.get("narHash"))
            or type(pin.get("lastModified")) is not int or pin["lastModified"] <= 0):
        raise ValueError("Foundation Tack pin differs from its immutable source")


def snapshot(root):
    before = {path: (root / path).read_bytes() for path in (PINS, LOCK, RECEIPT, TRACK)}
    pins = tomllib.loads(before[PINS].decode())
    current = json.loads(before[RECEIPT])
    validate_metadata(current)
    tag = current.get("releaseTag")
    url = MAIN
    if tag is not None:
        release = current.get("upstreamRelease", {})
        ci = current.get("upstreamCI", {})
        if (tag != "v" + current["version"] or not isinstance(release, dict) or not isinstance(ci, dict)
                or not positive_int(release.get("id")) or release.get("url") != release_url(tag)
                or ci.get("workflow") != RELEASE_WORKFLOW or not positive_int(ci.get("runId"))
                or not positive_int(ci.get("runAttempt"))
                or ci.get("url") != f"https://github.com/{REPOSITORY}/actions/runs/{ci.get('runId')}"):
            raise ValueError("Foundation release receipt differs from its selected version")
        url = REFERENCE + tag
    if (pins["inputs"].get("foundation") != {"url": url}
            or pins.get("tack", {}).get("type", "flake") != "flake"):
        raise ValueError("Expected the Foundation flake pin declared by its receipt in the Tack manifest")
    lock = json.loads(before[LOCK])
    validate_pin(lock["foundation"], current.get("rev"))
    if lock["$declared"].get("foundation") != url or lock["foundation"]["narHash"] != current.get("narHash"):
        raise ValueError("Foundation Tack lock differs from its manifest or CI receipt")
    return before, lock, current


def configured_track(before):
    line = before[TRACK].decode().strip()
    if line != "main" and not matches(RELEASE_LINE, line):
        raise ValueError(f"{TRACK} must contain main or release-MAJOR.MINOR")
    return line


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


def update(root, rev, evidence, *, check=False, release=None, track=None):
    before, lock, current = snapshot(root)
    line = configured_track(before)
    if (track is not None and track != line) or (release is None and line != "main"):
        raise ValueError("Foundation update policy changed while selecting the candidate")
    locked, metadata = exact_source(rev)
    if version_key(metadata["version"]) < version_key(current["version"]):
        raise ValueError("Foundation milestone version would move backwards")
    if current["rev"] != rev:
        if not is_forward_descendant(current["rev"], rev):
            raise ValueError("Foundation update is not a forward descendant of the current pin")
    elif locked != lock["foundation"]:
        raise ValueError("Foundation source identity changed for the current commit")
    lock["foundation"] = locked
    after = {}
    if release is not None:
        tag = release["tag"]
        if tag != "v" + metadata["version"]:
            raise ValueError(f"Foundation sources at {tag} declare version {metadata['version']}")
        old_url = lock["$declared"]["foundation"]
        new_url = REFERENCE + tag
        declaration, count = re.subn(
            rb"""(^[ \t]*url[ \t]*=[ \t]*)(["'])""" + re.escape(old_url.encode()) + rb"\2",
            lambda match: match[1] + match[2] + new_url.encode() + match[2],
            before[PINS], flags=re.MULTILINE,
        )
        if count != 1:
            raise ValueError("Cannot update the Foundation URL in the Tack manifest")
        after[PINS] = declaration
        lock["$declared"]["foundation"] = new_url
        metadata = {**metadata, "releaseTag": tag,
                    "upstreamRelease": {"id": release["id"], "url": release["url"]}}
        if track is not None:
            check_line_membership(track, rev, branch_revision(track, missing=True))
        still_qualified = release_selection(tag) == release and qualification(rev, tag=tag) == evidence
    else:
        still_qualified = main_revision() == rev and qualification(rev) == evidence
    if not still_qualified:
        raise ValueError("Foundation qualification changed while preparing the proposal")
    for path, value in ((LOCK, lock), (RECEIPT, {**metadata, "upstreamCI": evidence})):
        after[path] = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()
    if any((root / path).read_bytes() != data for path, data in before.items()):
        raise ValueError("Foundation pins, CI receipt or update policy changed while preparing the proposal")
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
    parser.add_argument("--version", metavar="vX.Y.Z", help="select an exact published Foundation release")
    parser.add_argument("output", type=Path, nargs="?", help="append results to a GitHub Actions output file")
    args = parser.parse_args(argv)
    if args.version is not None and not matches(TAG, args.version):
        parser.error("--version must be an exact Foundation tag in vX.Y.Z form")
    root = Path(os.environ.get("FINITE_SOURCE_ROOT", Path.cwd()))
    before, _, current = snapshot(root)
    policy = configured_track(before)
    changed = False
    status = "current"
    tag = current.get("releaseTag")
    release = None
    track = None
    if args.version:
        release = release_selection(args.version)
    elif policy != "main":
        track = policy
        release = tracked_release(track, current)
        if tag is None or not tag.startswith(line_tag_prefix(track)):
            status = "waiting-for-release"
    if release is not None:
        candidate = release["tag"]
        rev = release["rev"]
        if candidate == tag:
            if rev != current["rev"] or release["id"] != current["upstreamRelease"]["id"]:
                raise ValueError(f"Published Foundation release {tag} differs from the selected receipt")
        else:
            evidence = qualification(rev, tag=candidate)
            if evidence is not None:
                current = update(root, rev, evidence, check=args.check, release=release, track=track)
                changed = not args.check
                status = "qualified-release-line" if track else "qualified-release"
                if args.check:
                    status = "update-available"
            elif args.version:
                raise ValueError(f"Foundation {candidate} has no successful canonical release validation")
            else:
                status = "waiting-for-release-ci"
    elif policy == "main" and tag is None:
        rev = main_revision()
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
    try:
        main()
    except ValueError as error:
        raise SystemExit(str(error)) from error
