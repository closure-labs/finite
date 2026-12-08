{
  foundation,
  receipt ? builtins.fromJSON (builtins.readFile ../sources/foundation.json),
  tackLock ? builtins.fromJSON (builtins.readFile ../.tack/pins.lock.json),
}: let
  inherit (foundation.lib) sourceInfo;
  tag = receipt.releaseTag or null;
  branch = receipt.upstreamBranch or null;
  locked = tackLock.foundation;
  ci = receipt.upstreamCI or {};
  release = receipt.upstreamRelease or {};
  repository = "closure-labs/foundation";
  declared = tackLock."$declared".foundation;
  number = "(0|[1-9][0-9]*)";
  series = builtins.match "(${number}[.]${number})[.]${number}" sourceInfo.version;
  qualifiedCI = workflow:
    (ci.workflow or null)
    == workflow
    && builtins.isInt (ci.runId or null)
    && ci.runId > 0
    && builtins.isInt (ci.runAttempt or null)
    && ci.runAttempt > 0
    && (ci.url or null) == "https://github.com/${repository}/actions/runs/${toString ci.runId}";
  matchesSource =
    locked.rev
    == sourceInfo.rev
    && locked.narHash == sourceInfo.narHash
    && locked.lastModified == sourceInfo.lastModified
    && receipt.rev == sourceInfo.rev
    && receipt.narHash == sourceInfo.narHash
    && receipt.version == sourceInfo.version;
in
  if tag == null && branch == null && declared == "github:${repository}/main"
  then sourceInfo
  else if
    tag
    == null
    && !(receipt ? upstreamRelease)
    && series != null
    && branch == "release-${builtins.head series}"
    && matchesSource
    && declared == "github:${repository}/${branch}"
    && qualifiedCI ".github/workflows/check.yml"
  then
    sourceInfo
    // {
      upstreamBranch = branch;
      upstreamCI = ci;
    }
  else if
    tag
    != null
    && branch == null
    && tag == "v${sourceInfo.version}"
    && matchesSource
    && declared == "github:${repository}/${tag}"
    && qualifiedCI ".github/workflows/release.yml"
    && builtins.isInt (release.id or null)
    && release.id > 0
    && (release.url or null) == "https://github.com/${repository}/releases/tag/${tag}"
  then
    sourceInfo
    // {
      releaseTag = tag;
      upstreamCI = ci;
      upstreamRelease = release;
    }
  else throw "Foundation release selection disagrees with the Finite Tack lock or source receipt"
