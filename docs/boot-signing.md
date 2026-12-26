# Native boot signing and recovery

Hosted Native signing and publication have ended. Retain the existing
certificate and recovery material for installed systems. This page records
the Native signing identity and earlier qualification process. Finite GNOME
uses [separate qualification and publication](ci-and-releases.md#finite-release-path).

The production UKI/EFI signer is separate from Cosign image/release signing and
from the existing akmods module-signing MOK. The dedicated GitHub environment
`boot-signing` is restricted to branch `main` and holds only the secret
`FINITE_BOOT_SIGNING_KEY`. No current workflow or SecretSpec scope requests
this key. [UKI qualification](../experiments/dakota-foundation/uki/README.md#hosted-qualification)
uses disposable keys. The released ISO uses Dakota's signed Type 1 boot files.

Public identity:

- Certificate: [finite-boot.pem](../files/system/usr/share/finite/secure-boot/finite-boot.pem).
- DER SHA256: `e545db8651b876da5a0b21782bf47a0f5365652354435e7b2398b00ac0b67db2`.
- Reviewed metadata: [boot-signing.json](../sources/boot-signing.json).
- Algorithm: RSA 3072, digital signature/code signing; ten-year certificate.

Provisioning completed on 2026-11-17 with explicit operator approval. The
provisioner generated a new key, encrypted its recovery tar to the previously
backed-up SSH Ed25519 public key, successfully decrypted that escrow and compared
the recovered key bytes before uploading the signing secret. It verified the
live branch policy and secret inventory, distributed only the public certificate,
and removed the private working key after success. No production private key is
part of the checkout, image, installer, or CI evidence artifact.

The ciphertext recovery file is
`/var/home/dale/Nextcloud/finite-backup/finite-boot-signer-e545db8651b876da.tar.age`.
Nextcloud automatic upload is assumed as instructed. Its private local receipt
is `artifacts/production-boot-signer/provisioned.json`. The existing
passphrase-encrypted configuration backup contains the SSH recovery key. Keep
that backup's passphrase independently of Nextcloud.

## Recovery

Use a trusted rescue system and a private directory with mode 0700. Restore the
SSH private key from the configuration backup and retain its original mode.
Decrypt the signer escrow with `age --decrypt --identity PATH_TO_SSH_KEY`,
extracting the tar only inside that private directory. Do not print the private
key or place it in an installer, image build context, Nix store path or artifact.

Compare the recovered certificate's DER SHA256 with the metadata above. Derive
the public key from both private key and certificate with OpenSSL and compare
them locally. Recreate the dedicated environment's exact main-only branch
restriction before restoring `FINITE_BOOT_SIGNING_KEY` with `gh secret set`
through stdin. Read back only secret metadata and branch restrictions. Remove
the private working copy after verifying a controlled signing/recovery test.
Recovery does not authorize replacing qualified release artifacts.

## Enrollment and rotation

The public certificate is shipped at
`/usr/share/finite/secure-boot/finite-boot.pem` through both profiles' shared
filesystem module. It has not yet been enrolled on the workstation, and its
presence does not qualify the native release architecture.

For rotation, provision a distinct new key and encrypted escrow with a new
public fingerprint. Never silently overwrite the current identity. Enroll and
test the new MOK while retaining Fedora shim, MokManager and the existing module
MOK. Qualify both profiles and a rollback/recovery path with the replacement
signer before removing the previous trust entry. Retain old public certificates
and recovery escrow for retained artifacts. If a key is compromised, revoke its
trust only after a tested replacement/rescue path is available.

`provision-boot-signer.py` refuses existing production identities/environments.
An interrupted provisioning requires inspecting its private state and encrypted
escrow before any retry. The production certificate is currently marked
`qualified: false`: the sealing and journaled EFI-update implementations exist,
but production-key CI sealing, encrypted installation, loader-version changes
and coexistence qualification remain required.

## Protected sealing boundary

The [former Native workflow](https://github.com/closure-labs/finite/blob/0f97b09c5dc0ba010f96e96187815b5935583686/.github/workflows/build.yml)
built an unsigned root, then bound the protected signer to its exact digest
and producer attempt. The signer verified the workflow ref, signed the EFI
binaries and published the sealed digest under a run-specific staging tag.
An independent job checked the digest, signed UKIs, certificate and
composefs root before preparing the installer. Neither Native target can
request a new hosted build.

Run [46076475582](https://github.com/closure-labs/finite/actions/runs/46076475582)
built and imported the unsigned root. GitHub registered a `boot-signing`
deployment for its nested reusable signing job, but the step environment
contained an empty signing credential. The environment metadata confirmed the
named secret had been provisioned before the run. The direct job removed that
workflow boundary and used the existing protected environment.

Run [46092379577](https://github.com/closure-labs/finite/actions/runs/46092379577)
resolved the production credential in the direct job, signed the EFI binaries,
and verified the signed UKI against a fresh canonical import. The subsequent
registry copy hit `chown .../blobs/sha256: operation not permitted` opening the
outer OCI tar. The corrected upload extracted
the content-addressed blobs as the runner user and passed the resulting OCI
layout to Skopeo without changing the manifest, layer bytes or metadata.

The signer prepared the host toolchain and source archive before resolving
credentials. `seal-native.py` strips the key from its environment before any
child process and provides an anonymous, memory-backed key descriptor only
to `faketime` and `sbsign`. The descriptor closes when sealing exits. Pinned
faketime fixes the Authenticode timestamp.

## Exact production candidate qualification

The VM booted the exact ISO and installed it to an isolated qcow2 disk.
A disposable observer checked the running UKI and composefs digest against
the original seal, verified Secure Boot and SELinux and recorded the encrypted
mounts and EFI update. After the recovery-key boot, the VM booted the same
production UKI twice to check graphical unlock and Escape-to-details.
The stable workflow also required a successful upgrade and rollback.
See the [implementation record](v0.9.0-implementation.md) and
[retained ISO verification procedure](native-stable-promotion.md).

The disposable console rehearsal at `96befe78` passed with the production
UKI command line and a temporary signing certificate. The first attempt
reached the installer prompts and timed out before observing a key. The
successful attempt masked the serial getty on the same guest UART as the
debug shell. It exercised the normal encrypted install, entered the
installer-generated recovery key at the graphical prompt, and independently
matched the installed UKI and composefs root to the seal. The guest ran offline
with 2 vCPUs, 3072 MiB memory and a 3072 MiB host reserve. The receipt carries
`validationOnly: true` and records this specific disposable ISO.
[First console attempt](https://github.com/closure-labs/finite/actions/runs/46051724775)
[Console acceptance receipt](https://github.com/closure-labs/finite/actions/runs/46062576108/artifacts/15233010426)

The two-runner importer comparison has been retired. The former
[qualification workflow](https://github.com/closure-labs/finite/blob/0f97b09c5dc0ba010f96e96187815b5935583686/.github/workflows/native-qualification-inputs.yml)
verified the cached importer or rebuilt the locked derivation. The signer
required the reviewed executable hash and version even when the Nix output
path agreed.

Parallel and serial builds of `bootc 1.17.1` both produced different
executable hashes from the same respective Nix derivations. The ELF
differences first pointed to the Varlink streaming code generated by
`zlink-macros`. The importer derivation sorts its streaming response types
before generating Rust code. A second comparison with matching symbol names
isolated a varying order of bundled PCRE2 objects. The host importer now links
against shared PCRE2 from the pinned Nix package set. The Fedora bootc RPM keeps
its existing source and package checks.

Four fresh hosted runners produced identical complete executables with both
fixes. The verifier lock records their exact SHA-256. The signer and its
independent consumer checked it before executing bootc. The disposable
lifecycle jobs verified the same digest before building their first image.
[Serial comparison](https://github.com/closure-labs/finite/actions/runs/46056480996)
[Varlink comparison](https://github.com/closure-labs/finite/actions/runs/46058948884)
[Four-runner importer comparison](https://github.com/closure-labs/finite/actions/runs/46060598229)
[Earlier native media run](https://github.com/closure-labs/finite/actions/runs/45803664314)
[Accepted lifecycle](https://github.com/closure-labs/finite/actions/runs/45918999917)
[Accepted migration rehearsal](https://github.com/closure-labs/finite/actions/runs/45992389140)
