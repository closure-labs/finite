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
in
  assert resolve {
    receipt = mainReceipt;
    tackLock = mainLock;
  }
  == sourceInfo;
  assert resolve {} == sourceInfo // {inherit (receipt) releaseTag upstreamCI upstreamRelease;};
  assert !badPin.success;
  assert !missingTag.success;
  assert !badHash.success; true
