# Review security findings

For Finite GNOME, [check the pilot inventory](gnome-inventory.md) against
the signed origin and [review the installed packages](gnome-closure-verification.md).
The [critical findings review](gnome-critical-triage.md) shows how to check
which components and code paths an advisory affects.

## Find a waiting decision

The four [frozen Vintage and Native channels](ci-and-releases.md#vintage-and-native-scope)
still receive daily audits. These scans no longer open decision PRs.
Check **Audit published image security** and **Maintainer decision pipeline
health** for failures. Closing an obsolete PR does not accept its findings.
Use [the GNOME migration guide](gnome-transition.md) to move off a frozen
channel.

## Change a decision

Use **Revoke a legacy security decision** on protected `main`. Supply the
full `decision_hash` of a current acceptance and a rationale. Verify the
target's scope, affected profiles and prior decision on the resulting PR.
A current Super Admin with maintain or admin access must review its exact
head. The [decision contracts](automation/security-decisions.md) describe
the independent authority checks. Revoking an acceptance prevents its
future use. It does not withdraw an installer or approve another image.
