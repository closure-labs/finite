# Fedora Nix pilot for Finite Native

This local pilot derives its BlueBuild recipe from the digest-pinned
`finite-native` recipe. The candidate has its own name, OCI profile and
`local-validation` tag. It uses the same `nix.mount`, numeric build identities,
SELinux provisioning and persistent store format. The daemon and its trust
configuration live under `/usr` in the candidate. The former default profile
and seed remain available to the rollback fixture. The first-login service
uses the Fedora client and daemon policy to initialize the normal Finite
Home Manager profile.

## Check the exact image on GitHub Actions

Run [Preflight the Fedora Nix pilot](../../.github/workflows/fedora-nix-pilot.yml)
on `main` or on a dedicated qualification branch at an independently
reviewed commit. The workflow checks out the dispatch commit
and verifies its revision before it builds. It authenticates Bluefin, builds
the pilot on the hosted runner, and checks the RPM in that exact image.
Retrieve the `fedora-nix-pilot-*`
artifact even if the job fails. It records the reviewed revision, OCI archive
checksum, Nix and libcurl RPM versions, executable hashes, and the preflight
receipt with the manifest and configuration digests and transfer results. A
blocked transfer keeps the job red and stops qualification before sealing or
booting.

```bash
gh workflow run fedora-nix-pilot.yml --ref main
```

[The December 5 hosted run](https://github.com/closure-labs/finite/actions/runs/47501207500)
recorded Fedora Nix `2.35.6-1.fc45` and libcurl `8.21.0-9.fc45`. It stopped
before either transfer fixture when the Docker lookup used the normalized OCI
config digest. The current workflow tests the preserved OCI export directly.

[The qualification rerun](https://github.com/closure-labs/finite/actions/runs/47554745182)
verified both image digests and recorded the same RPM versions. The transfer
fixture stopped before its first HTTP request when root tried to change
ownership of the temporary Nix store with no capabilities. The fixture now
starts as an unprivileged user that owns its temporary store.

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

Run the preflight with local Podman and Skopeo. The preflight imports the OCI
archive with its manifest preserved, verifies both image digests and pilot
labels against the archive and reviewed revision, and runs the packaged Nix
from `/usr/bin`. The RPM inventory comes from that same imported image. Both
fixtures run unprivileged with only loopback, a read-only root and a temporary
store. The signed NAR cases run after download resume passes.

```bash
set -o pipefail
python3 experiments/native-nix/preflight.py "$pilot/root.oci.tar" "$revision" \
  | tee "$pilot/nix-preflight.json"
```

Require `status=pass` before proceeding to the VM. The December 5 hosted run
verified the OCI manifest and configuration, then tested Fedora Nix
`2.35.6-1.fc45` with libcurl `8.21.0-9.fc45` as UID 1000. Nix requested
`bytes=262144-` and exited 1 after HTTP 416. The receipt records
`status=blocked` at download resume, before the signed-NAR fixture and VM
qualification. Rerun stock preflight against the exact image when its Fedora Nix
RPM contains the upstream recovery fix.
[Hosted receipt](https://github.com/closure-labs/finite/actions/runs/47563050804/artifacts/15952268278)
[Upstream Nix fix](https://github.com/NixOS/nix/pull/16722)

### Qualify the rebuilt Fedora RPMs

The optional backport rebuilds Fedora's signed `nix-2.35.6-1.fc45` source
RPM with the completed-download fix. The seven runtime RPMs upgrade together
before BlueBuild installs Finite's Nix units and policy. The hosted receipt
includes the RPMs, their checksums, the builder's dependency versions, and the
hash and package identity of the installed `libnixstore`.

```bash
gh workflow run fedora-nix-pilot.yml --ref main -f backport=true
```

For a local build, export the rebuilt RPMs with Docker Buildx and pass the
directory to `prepare.py --backport-rpms` when generating the recipe.

```bash
packages="$pilot/fedora-nix-backport"
docker buildx build --platform linux/amd64 \
  --file experiments/native-nix/backport.Containerfile \
  --output "type=local,dest=$packages" experiments/native-nix
recipe=$(python3 experiments/native-nix/prepare.py "$PWD" --backport-rpms "$packages")
```

Pass `--backport` to `preflight.py` for the rebuilt image. It verifies the
backport label and installed RPM release before running the same transfer and
signed-NAR fixtures. For the encrypted round trip, use the exact rebuilt image
that passed preflight.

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

## Run the encrypted disposable round trip

On the independently reviewed qualification branch, dispatch both inputs to
run the encrypted test on GitHub Actions.

```bash
gh workflow run fedora-nix-pilot.yml --ref qualification/fedora-nix-pilot \
  -f backport=true -f roundtrip=true
```

The first-login qualification uses its own independently reviewed branch.

```bash
gh workflow run fedora-nix-pilot.yml --ref qualification/fedora-nix-first-login \
  -f backport=true -f roundtrip=true
```

The guest starts the packaged first-login user unit and uses its Fedora RPM
client and immutable daemon policy to read the seeded store path. It invokes
the bundled Home Manager capability check and uses an offline provisioning
fixture for the final initializer call. The guest runs without networking or
a graphical session. Full Home Manager activation and a switch from the
signed public Determinate predecessor require a separate qualification on a
reviewed production-shaped candidate.

The workflow adds the guest observer before transfer and signed-NAR
preflight, then seals the same checked archive with a disposable Secure Boot
key. It builds the Determinate baseline from the same revision and retains
both seal receipts, the installer manifest, and the VM logs and report.

Use the [round-trip driver](qualify-roundtrip.py) to exercise the provider
switch and rollback on a fresh 64 GiB virtual disk. The commands below run on
the disposable validation runner when assembling the fixtures manually. Set
`baseline_image` and `pilot_image` to
two local unsigned roots from the same reviewed source revision. Build both
observer overlays before sealing. The tags below belong to the local runner.

```bash
observer="$pilot/observer"
python3 experiments/native-nix/qualify-roundtrip.py context "$observer"
docker image inspect "$baseline_image" "$pilot_image" >/dev/null
docker build --pull=false -f "$observer/Roundtrip.Containerfile" \
  --build-arg "NATIVE_ROOT=$baseline_image" -t localhost/finite-nix-roundtrip:baseline "$observer"
docker build --pull=false -f "$observer/Roundtrip.Containerfile" \
  --build-arg "NATIVE_ROOT=$pilot_image" -t localhost/finite-nix-roundtrip:pilot "$observer"
```

Export both overlay images as OCI archives and seal each with the same
disposable certificate using the validation-only command above. Build the
baseline ISO from the sealed `finite-native` overlay through the existing
guarded [native validation ISO path](../../scripts/native-installer/build-iso.sh).
Retain its manifest, checksum inventory, and baseline seal receipt. The
pilot stays an archive and is attached read-only during the first installed
boot. Set `FINITE_VM_FIRMWARE_DIR` to the reviewed OVMF tool output and run
from the checkout with two fresh directories on the pilot work disk.

```bash
python3 experiments/native-nix/qualify-roundtrip.py run \
  --iso "$baseline_iso" --baseline-seal "$baseline_seal" \
  --pilot-archive "$pilot_archive" --pilot-seal "$pilot_seal" \
  --certificate "$vm_state/db.pem" --module-certificate "$module_certificate" \
  --state "$pilot/roundtrip" --evidence "$pilot/roundtrip-evidence"
```

The report binds both artifact identities to distinct Secure Boot boots on
the encrypted guest. It compares the store database schema, registered path,
default profile, GC root and fixture generation through switch and rollback.
The guest runs the signed NAR test as its unprivileged fixture account in a
private scratch store. It still rolls back if the test fails and keeps that
failure in the evidence.

### Verified result on December 6, 2026

The [encrypted qualification run](https://github.com/closure-labs/finite/actions/runs/47688910512)
passed at reviewed revision `faf072af48f69044fac7772717e7960ed0f3ac80`.
The [receipt](https://github.com/closure-labs/finite/actions/runs/47688910512/artifacts/16010301657)
has SHA-256 `6bdbb31c3e327a1ee086c45542493bad44fc15bbcbe844fe90bff3dcc891ea17`.
Preflight confirmed Fedora Nix `2.35.6-1.fc45.finite.1` resumed the interrupted
transfer. It accepted both signed NAR controls and rejected the unsigned,
wrong-key and bad-hash controls without changing persistent trust.

The VM booted the Determinate baseline, switched to the sealed Fedora Nix
pilot, then rolled back to the exact baseline image and verity root. Secure
Boot, SELinux enforcing, encrypted root and strict composefs verity held on
all three boots. The Nix database schema, registered NAR hash, default
profile and store path, GC root and Home Manager fixture generation matched
across the three boots. This receipt qualifies the disposable pilot VM.

[The earlier run](https://github.com/closure-labs/finite/actions/runs/47620318734)
passed preflight and stopped before boot when Skopeo tried to restore owners
from the pilot OCI archive. The [round-trip fix](https://github.com/closure-labs/finite/pull/555)
checks the archive identity and labels directly without extracting it and
orders the guest observer after the Nix daemon socket.

## Qualify the provider and rollback

Use a disposable, encrypted VM and a copy of its persistent store. Before
switching, record the predecessor image, Nix database schema, registered
fixture paths, default profile and Home Manager generation links, GC roots,
and the effective build user IDs. Snapshot the powered-off VM and its store
so a failed rollback is recoverable.

After booting the sealed pilot, require Secure Boot, strict composefs and the
expected image digest. Run the probe as root with an unprivileged guest account
to test socket activation and the actual Fedora daemon executable. Run the
remaining commands as the unprivileged account and give the signed NAR test a
fresh scratch store so its temporary cache trust stays out of the pilot daemon.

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
