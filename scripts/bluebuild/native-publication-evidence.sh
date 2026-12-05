#!/usr/bin/env bash
# Load the successful dependency's exact artifact, including on failed-job retries.
set -euo pipefail
profile=${PROFILE:?Native profile is required}
[[ $profile == finite-native || $profile == finite-native-dev ]]
[[ $DIGEST =~ ^sha256:[0-9a-f]{64}$ ]]
python3 scripts/native-installer/artifact-attempt.py "$SEALED_EVIDENCE" "image-$profile" >/dev/null
[[ $VM_ATTEMPT =~ ^[1-9][0-9]*$ && $SECURITY_ATTEMPT =~ ^[1-9][0-9]*$ ]]
(( VM_ATTEMPT <= GITHUB_RUN_ATTEMPT && SECURITY_ATTEMPT <= GITHUB_RUN_ATTEMPT ))
python3 scripts/bluebuild/qualification-preflight.py --revision "$GITHUB_SHA"
gh run download "$GITHUB_RUN_ID" --name "$SEALED_EVIDENCE" --dir .bluebuild
gh run download "$GITHUB_RUN_ID" --name "security-$profile-$GITHUB_RUN_ID-$SECURITY_ATTEMPT" \
  --dir ".bluebuild/security-$profile"
gh run download "$GITHUB_RUN_ID" --name "native-production-evidence-$profile-$GITHUB_RUN_ID-$VM_ATTEMPT" \
  --dir .bluebuild/native-production-evidence
[[ $(cat ".bluebuild/$profile-image-ref.txt") == "ghcr.io/closure-labs/finite@$DIGEST" ]]
