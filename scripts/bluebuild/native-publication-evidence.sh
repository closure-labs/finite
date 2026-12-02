#!/usr/bin/env bash
# Load only the current run attempt's digest-bound native publication receipts.
set -euo pipefail
profile=finite-native-dev
[[ $DIGEST =~ ^sha256:[0-9a-f]{64}$ ]]
[[ $SEALED_EVIDENCE == "image-$profile-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" ]]
python3 scripts/bluebuild/qualification-preflight.py --revision "$GITHUB_SHA"
gh run download "$GITHUB_RUN_ID" --name "$SEALED_EVIDENCE" --dir .bluebuild
gh run download "$GITHUB_RUN_ID" --name "security-$profile-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" \
  --dir ".bluebuild/security-$profile"
gh run download "$GITHUB_RUN_ID" --name "native-production-evidence-$profile-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" \
  --dir .bluebuild/native-production-evidence
[[ $(cat ".bluebuild/$profile-image-ref.txt") == "ghcr.io/closure-labs/finite@$DIGEST" ]]
