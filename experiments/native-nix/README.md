# Fedora Nix pilot for Finite Native

This local pilot derives its BlueBuild recipe from the digest-pinned
`finite-native` recipe. The candidate has its own name, OCI profile and
`local-validation` tag. It uses the same `nix.mount`, numeric build identities,
SELinux provisioning and persistent store format. The daemon and its trust
configuration live under `/usr` in the candidate. The former default profile
and seed remain available to the rollback fixture. Automatic first-login
profile initialization is paused during the pilot.

## Produce the local root archive

Use a separate disposable export of the reviewed revision. Run the existing
locked BlueBuild setup and authenticated Bluefin verification. Keep the
container build and VM sequential with the usual memory reserve. Set
`FINITE_PILOT_WORK_ROOT` to a dedicated directory owned by your effective user
on a disk-backed filesystem. Allow room for the build cache, OCI archives,
sealing work, and stopped VM copies. Use the native qualification runner's
110 GB free-space check as the starting budget. The build below exports a
local archive and uses no release signer or registry push.

```bash
: "${FINITE_PILOT_WORK_ROOT:?Set a dedicated disk-backed pilot directory}"
[[ -d $FINITE_PILOT_WORK_ROOT && -O $FINITE_PILOT_WORK_ROOT && -w $FINITE_PILOT_WORK_ROOT ]]
[[ $(stat -f -c %T -- "$FINITE_PILOT_WORK_ROOT") != tmpfs ]]
df -h -- "$FINITE_PILOT_WORK_ROOT"
revision=$(git rev-parse HEAD)
pilot=$(mktemp -d "$FINITE_PILOT_WORK_ROOT/finite-fedora-nix-pilot.XXXXXXXX")
mkdir "$pilot/context"
git archive "$revision" | tar -xf - -C "$pilot/context"
cd "$pilot/context"
recipe=$(python3 experiments/native-nix/prepare.py "$PWD")
python3 scripts/ci/bluefin-upstream.py verify --include-native
bluebuild validate "$recipe"
export NIX_CONFIG="${NIX_CONFIG:-}"$'\nmax-jobs = 1\ncores = 2'
nice -n 19 bash scripts/bluebuild/stage.sh finite-native
unset SOURCE_DATE_EPOCH GITHUB_TOKEN GH_TOKEN BB_USERNAME BB_PASSWORD
unset BB_BUILD_PUSH COSIGN_PRIVATE_KEY FINITE_BOOT_SIGNING_KEY
GITHUB_SHA="$revision" nice -n 19 bluebuild build --build-driver docker --run-driver docker \
  --registry localhost --no-sign "$recipe"
mapfile -t images < <(docker image ls --filter label=io.finite.profile=finite-native-fedora-nix-pilot \
  --format '{{.ID}}' | sort -u)
[[ ${#images[@]} == 1 ]]
image=localhost/finite-native-fedora-nix-pilot:local-validation
docker tag "${images[0]}" "$image"
skopeo copy "docker-daemon:$image" "oci-archive:$pilot/root.oci.tar"
sha256sum "$pilot/root.oci.tar"
```

Check the exported OCI identity with Skopeo. Require
`io.finite.profile=finite-native-fedora-nix-pilot`,
`io.finite.validation-only=true`, and the reviewed revision. Keep the source
revision, OCI manifest digest and archive checksum with the test evidence.

## Check the exact RPM before sealing

Run the preflight while the candidate still exists in the local Docker
daemon. It resolves the image by the archive's OCI config digest, verifies
the pilot labels and reviewed source revision, and invokes the packaged Nix
from `/usr/bin`. Both fixtures get only loopback, a read-only root and a
temporary store. The signed NAR cases run after download resume passes.

```bash
set -o pipefail
python3 experiments/native-nix/preflight.py "$pilot/root.oci.tar" "$revision" \
  | tee "$pilot/nix-preflight.json"
```

Require `status=pass` before proceeding to the VM. A local Fedora 45 Nix
2.35.6 RPM test on December 5, 2026 reproduced the completed-download failure.
It requested `bytes=262144-` and produced no store output when the fixture
server returned HTTP 416. Recheck the exact candidate because its installed
RPM may differ. [Upstream Nix fix](https://github.com/NixOS/nix/pull/16722)

## Seal for the disposable VM

Use the [disposable composefs VM](../../scripts/vm-composefs/README.md) for a
boot test. The [generic UKI diagnostic](../../scripts/vm-composefs/seal-oci.py)
accepts explicit `localhost` tags for candidates that already have the split
kernel and `ukify` in the image. For the standard Finite root layout, use the
[native sealer](../../scripts/bluebuild/seal-native.py) in validation mode. It
also prepares the signed EFI payload used by Finite. Set `tools` to the locked
`native-boot-tools` output, put the reviewed canonical importer first on
`PATH`, and set `vm_state` to the existing disposable VM state containing its
test certificate and key. Use the same VM trust for the Determinate and pilot
archives.

```bash
python3 scripts/bluebuild/seal-native.py --validation-only \
  --source "$pilot/root.oci.tar" --output "$pilot/sealed.oci.tar" --work "$pilot/seal" \
  --tools "$tools" --revision "$revision" --epoch "$(date +%s)" --profile finite-native \
  --validation-key "$vm_state/db.key" --validation-certificate "$vm_state/db.pem"
jq -e '.validationOnly == true' "$pilot/seal/sealed.json"
```

The sealer's profile argument selects the native validation fixture. The OCI
profile stays `finite-native-fedora-nix-pilot`, and the validation report
records the disposable certificate. Production tagging and native ISO
workflows admit the production profiles only.

## Qualify the provider and rollback

Use a disposable, encrypted VM and a copy of its persistent store. Before
switching, record the predecessor image, Nix database schema, registered
fixture paths, default profile and Home Manager generation links, GC roots,
and the effective build user IDs. Snapshot the powered-off VM and its store
so a failed rollback is recoverable.

After booting the sealed pilot, require Secure Boot, strict composefs and the
expected image digest. Run the probe as root with an unprivileged guest account
to test socket activation and the actual Fedora daemon executable. Pass a
fresh scratch store to the upstream signed-NAR test to keep its temporary
cache trust out of the persistent pilot daemon.

```bash
sudo bash experiments/native-nix/probe.sh pilot-user
export NIX_CONF_DIR=/usr/lib/finite/fedora-nix-pilot NIX_USER_CONF_FILES=
unset NIX_CONFIG
fixture=$(mktemp -d /tmp/finite-fedora-nix-nar.XXXXXXXX)
python3 scripts/bluebuild/check-native-nix-nars.py --runtime /usr --isolated-selftest "$fixture"
python3 tests/nix/completed-resume-416.py /usr/bin
```

Record a successful build from the unprivileged account with daemon sandboxing
enabled. Require signed NAR acceptance plus wrong-key, missing-signature, and
bad-content rejection. The resumed signed transfer must complete after the
HTTP 416 response. Boot back into the exact Determinate predecessor and verify
its daemon can still read the same database and use the original profile, GC
roots, and Home Manager generations. Repeat from a fresh pilot store. Treat a
database or profile incompatibility as a failed test and restore the VM copy.

The local fixture suite checks the recipe and configuration contracts. A
passing Secure Boot VM round trip and store compatibility record still have
to be produced before considering adoption.
