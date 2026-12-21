# Shared Nix image payload

The four Finite profiles use the same x86_64 Linux Nix payload. The release
workflow evaluates `payload.drvPath` from `lib/ci-payload.nix`, then stages one
archive for all selected native and OSTree images. Native-only qualifications
use the same job. PR and merge-queue validation do
source checks before the protected main build.

By default the materializer looks for an immutable GitHub
Actions artifact named for the evaluated Nix derivation. On a miss it builds
locally. Protected Finite main runs of `build.yml` can make a cold build available for up to 14
days. The producer has read-only repository and Actions API permissions. The
existing Actions artifact service stores the job output. A cache hit or a
failed cache upload still produces a run-bound payload for downstream jobs.
Setting the repository variable `FINITE_PAYLOAD_REUSE=off` disables cross-run reads and writes.

For a hit, GitHub must identify the artifact's producer as a successful payload
step in a protected main run. The reader checks the repository
IDs, event, Git commit, job and attempt, verifies the ZIP digest and checks the
derivation in the enclosed tar. This allows reuse after a rebase or an unrelated
commit. The staging summary records the original producer, immutable artifact
ID and payload tree hash. The current run binds its staged archive to its own
revision and attempt. The archive hash includes this context, while the tree
hash covers the payload files, modes and symlinks.

On an ordinary runner, moving a read-only Nix output to a different parent
requires owner write access on its root directory. The cache restore grants
that access during the move and reapplies the archived root mode before
reporting a hit, preserving the tree hash when the payload is repacked.
The protected stable payload restored as UID 1000 with mode `0555` and kept
its original tree hash after repacking. [Verified payload artifact](https://github.com/closure-labs/finite/actions/runs/47555723338/artifacts/15949096403)

The reader checks archive paths, member types, link targets and sizes before
extracting. Payload files and directories with group or other write access
are rejected. Both cache restore and staging use a private extraction
directory and apply a fixed `022` mask only to tar. A caller with `umask 077`
keeps its own mask and the Nix files retain their read and execute bits.
A schema-1 archive remains usable by its original same-run
consumers. A derived cache hit requires schema 2 with the complete derivation
path. Historical exact-commit queue artifacts retain their original binding
when a consumer explicitly receives their verified outputs.

The payload cache provides build inputs. Each final image has its own OCI
digest, security policy decision and boot qualification. Native boot seals and
signed release manifests remain bound to the exact products they cover.

## Payload contents

The archive preserves modes and symbolic links. It can contain up to 65,536
members and 2 GiB of expanded data. The context record is capped at 16 KiB.
Absolute Nix store links must resolve inside the exported runtime closure.

When `determinate-nix.json` declares a `nativeBackport` object, the payload
must include `nix-runtime/runtime.json`. Older payloads that predate this field
also require the runtime. A null field requires the runtime directory to be
absent. Both packing and staging check this declaration before replacing any
existing staging directory. [Native Nix runtime](native-nix-resume-backport.md)
