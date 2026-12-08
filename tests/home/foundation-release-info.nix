let
  sourceInfo = {
    schema = 1;
    compatibility = 1;
    version = "0.5.1";
    rev = "b72d5abfb1199baca777fdb34c16d30ec0b4747a";
    narHash = "sha256-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=";
    lastModified = 1;
  };
  foundation.lib = {inherit sourceInfo;};
  receipt = {
    inherit (sourceInfo) rev narHash version;
    releaseTag = "v0.5.1";
    upstreamCI = {
      workflow = ".github/workflows/release.yml";
      runId = 1;
      runAttempt = 1;
      url = "https://github.com/closure-labs/foundation/actions/runs/1";
    };
    upstreamRelease = {
      id = 5;
      url = "https://github.com/closure-labs/foundation/releases/tag/v0.5.1";
    };
  };
  tackLock = {
    "$declared".foundation = "github:closure-labs/foundation/v0.5.1";
    foundation = {inherit (sourceInfo) rev narHash lastModified;};
  };
  resolve = args: import ../../lib/foundation-release-info.nix ({inherit foundation receipt tackLock;} // args);
  mainReceipt = builtins.removeAttrs receipt ["releaseTag"];
  mainLock = tackLock // {"$declared".foundation = "github:closure-labs/foundation/main";};
  badPin = builtins.tryEval (resolve {tackLock = mainLock;});
  missingTag = builtins.tryEval (resolve {receipt = mainReceipt;});
  badHash = builtins.tryEval (resolve {receipt = receipt // {narHash = "invalid";};});
  branchSource = sourceInfo // {version = "0.6.1";};
  branchReceipt = {
    inherit (branchSource) rev narHash version;
    upstreamBranch = "release-0.6";
    upstreamCI = receipt.upstreamCI // {workflow = ".github/workflows/check.yml";};
  };
  branchArgs = {
    foundation.lib.sourceInfo = branchSource;
    receipt = branchReceipt;
    tackLock = tackLock // {"$declared".foundation = "github:closure-labs/foundation/release-0.6";};
  };
  rejectsBranch = overrides: !(builtins.tryEval (resolve (branchArgs // overrides))).success;
in
  assert resolve {
    receipt = mainReceipt;
    tackLock = mainLock;
  }
  == sourceInfo;
  assert resolve {} == sourceInfo // {inherit (receipt) releaseTag upstreamCI upstreamRelease;};
  assert resolve branchArgs == branchSource // {inherit (branchReceipt) upstreamBranch upstreamCI;};
  assert rejectsBranch {tackLock = mainLock;};
  assert rejectsBranch {receipt = branchReceipt // {version = "0.7.1";};};
  assert rejectsBranch {receipt = branchReceipt // {inherit (receipt) upstreamCI;};};
  assert rejectsBranch {receipt = branchReceipt // {inherit (receipt) releaseTag;};};
  assert !badPin.success;
  assert !missingTag.success;
  assert !badHash.success; true
