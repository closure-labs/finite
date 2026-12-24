# Review security findings

For Finite GNOME, [check the pilot inventory](gnome-inventory.md) against
the signed origin and [review the installed packages](gnome-closure-verification.md).
The [critical findings review](gnome-critical-triage.md) shows how to check
which components and code paths an advisory affects.

## Find a waiting decision

Vintage and Native are retiring. Their four published channels still receive
daily audits during the transition. These scans no longer open decision PRs.
Check **Audit published image security** and **Maintainer decision pipeline
health** for failures. Any retained candidate must still pass its admission
checks. Missing coverage blocks publication. Closing an obsolete PR does
not accept its findings.

## Change a decision

Use **Revoke a legacy security decision** on protected `main`. Supply the
full `decision_hash` of a current acceptance and a rationale. Verify the
target's scope, affected profiles and prior decision on the resulting PR.
A current Super Admin with maintain or admin access must review its exact
head. The [decision contracts](automation/security-decisions.md) describe
the independent authority checks. Revoking an acceptance prevents its
future use. It does not withdraw an installer or approve another image.
