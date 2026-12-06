{
  foundation,
  receipt ? builtins.fromJSON (builtins.readFile ../sources/foundation.json),
  tackLock ? builtins.fromJSON (builtins.readFile ../.tack/pins.lock.json),
}: let
  inherit (foundation.lib) sourceInfo;
  tag = receipt.releaseTag or null;
  locked = tackLock.foundation;
  ci = receipt.upstreamCI;
  release = receipt.upstreamRelease;
  repository = "closure-labs/foundation";
  declared = tackLock."$declared".foundation;
  matchesSource =
    locked.rev
    == sourceInfo.rev
    && locked.narHash == sourceInfo.narHash
    && locked.lastModified == sourceInfo.lastModified
    && receipt.rev == sourceInfo.rev
    && receipt.narHash == sourceInfo.narHash
    && receipt.version == sourceInfo.version;
in
  if tag == null && declared == "github:${repository}/main"
  then sourceInfo
  else if
    tag
    != null
    && tag == "v${sourceInfo.version}"
    && matchesSource
    && declared == "github:${repository}/${tag}"
    && ci.workflow == ".github/workflows/release.yml"
    && builtins.isInt ci.runId
    && ci.runId > 0
    && builtins.isInt ci.runAttempt
    && ci.runAttempt > 0
    && ci.url == "https://github.com/${repository}/actions/runs/${toString ci.runId}"
    && builtins.isInt release.id
    && release.id > 0
    && release.url == "https://github.com/${repository}/releases/tag/${tag}"
  then
    sourceInfo
    // {
      releaseTag = tag;
      upstreamCI = ci;
      upstreamRelease = release;
    }
  else throw "Foundation release selection disagrees with the Finite Tack lock or source receipt"
