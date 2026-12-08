{pkgs}:
pkgs.writeShellApplication {
  name = "finite-ci-validate-locks";
  runtimeInputs = [pkgs.jq pkgs.python3];
  text = ''
    set -euo pipefail
    repo_root="''${FINITE_SOURCE_ROOT:-$PWD}"
    cd "''${repo_root}"
    for lock in flake.lock devenv.lock; do
      [[ -f "''${lock}" ]] || {
        echo "Missing ''${lock}" >&2
        exit 2
      }
      jq -e '.version >= 7 and .nodes.root.inputs.nixpkgs and .nodes.root.inputs.devenv' \
        "''${lock}" >/dev/null
    done

    locked_rev() {
      local lock=$1 input=$2 node
      node="$(jq -er --arg input "''${input}" '.nodes.root.inputs[$input]' "''${lock}")"
      jq -er --arg node "''${node}" '.nodes[$node].locked.rev' "''${lock}"
    }
    original_url() {
      local lock=$1 input=$2 node
      node="$(jq -er --arg input "''${input}" '.nodes.root.inputs[$input]' "''${lock}")"
      jq -er --arg node "''${node}" '.nodes[$node].original.url' "''${lock}"
    }

    jq -e '.nodes[.root].inputs | has("foundation") | not' flake.lock >/dev/null
    python3 - <<'PY'
    import json
    import re
    import tomllib
    from pathlib import Path

    source = json.loads(Path("sources/foundation.json").read_text())
    tag = source.get("releaseTag")
    branch = source.get("upstreamBranch")
    ci = source.get("upstreamCI")
    ref = "main"

    def positive_int(value):
        return type(value) is int and value > 0

    def qualified_ci(workflow):
        return (isinstance(ci, dict) and ci.get("workflow") == workflow
                and positive_int(ci.get("runId")) and positive_int(ci.get("runAttempt"))
                and ci.get("url") == f"https://github.com/closure-labs/foundation/actions/runs/{ci['runId']}")

    if tag is not None:
        release = source.get("upstreamRelease")
        if (branch is not None or not isinstance(tag, str)
                or not re.fullmatch(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", tag)
                or tag[1:] != source.get("version")
                or not isinstance(release, dict) or not positive_int(release.get("id"))
                or release.get("url") != f"https://github.com/closure-labs/foundation/releases/tag/{tag}"
                or not qualified_ci(".github/workflows/release.yml")):
            raise SystemExit("Unexpected Foundation release receipt")
        ref = tag
    elif branch is not None:
        number = r"(?:0|[1-9][0-9]*)"
        version = re.fullmatch(rf"({number}\.{number})\.{number}", source.get("version", ""))
        if (version is None or branch != "release-" + version[1] or "upstreamRelease" in source
                or not qualified_ci(".github/workflows/check.yml")):
            raise SystemExit("Unexpected Foundation branch receipt")
        ref = branch
    url = "github:closure-labs/foundation/" + ref
    declarations = tomllib.loads(Path(".tack/pins.toml").read_text())
    if declarations != {"inputs": {"foundation": {"url": url}}}:
        raise SystemExit("Unexpected Foundation Tack declaration")
    lock = json.loads(Path(".tack/pins.lock.json").read_text())
    pin = lock["foundation"]
    if (set(lock) != {"$declared", "foundation"} or lock["$declared"] != {"foundation": url}
            or set(pin) != {"type", "owner", "repo", "rev", "narHash", "lastModified"}
            or (pin["type"], pin["owner"], pin["repo"]) != ("github", "closure-labs", "foundation")
            or type(pin["lastModified"]) is not int or pin["lastModified"] <= 0
            or not re.fullmatch(r"[0-9a-f]{40}", pin["rev"])
            or not re.fullmatch(r"sha256-[A-Za-z0-9+/]{43}=", pin["narHash"])
            or any(pin[key] != source[key] for key in ("rev", "narHash"))):
        raise SystemExit("Foundation Tack lock differs from its qualified source")
    PY

    [[ "$(original_url flake.lock nixpkgs)" == \
      'https://flakehub.com/f/DeterminateSystems/nixpkgs-26.05-chilled/0.1' ]]
    [[ "$(original_url flake.lock nixpkgs-weekly)" == \
      'https://flakehub.com/f/DeterminateSystems/nixpkgs-weekly/0.1' ]]
    [[ "$(original_url devenv.lock nixpkgs)" == \
      'https://flakehub.com/f/DeterminateSystems/nixpkgs-weekly/0' ]]

    for input_pair in nixpkgs-weekly:nixpkgs devenv:devenv; do
      flake_input="''${input_pair%%:*}"
      devenv_input="''${input_pair#*:}"
      flake_rev="$(locked_rev flake.lock "''${flake_input}")"
      devenv_rev="$(locked_rev devenv.lock "''${devenv_input}")"
      [[ "''${flake_rev}" == "''${devenv_rev}" ]] || {
        printf '%s/%s lock revisions differ: flake.lock=%s devenv.lock=%s\n' \
          "''${flake_input}" "''${devenv_input}" "''${flake_rev}" "''${devenv_rev}" >&2
        exit 1
      }
    done
  '';
}
