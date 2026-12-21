# Maintainer decision App

CL Decider creates human decision PRs and verifies Super Admin authority.
closure-labs owns the App. It runs through GitHub Actions.
Start with [security review](security-review.md) to approve a proposal.

## Register or configure the App

For another installation, GitHub requires an interactive owner registration before its manifest conversion
API can create an App; a normal authenticated REST request cannot register one
without that browser step. Use
https://github.com/organizations/closure-labs/settings/apps/new and these settings:

- Name: Finite Maintainer Decisions (or another available name).
- Homepage: https://github.com/closure-labs/finite.
- Webhook: inactive; no webhook receiver or hosted service is needed.
- Repository permissions: Administration **read**, Actions **write**, Checks
  **write**, Contents **write**, Issues **write**, Pull requests **write**.
- Organization permissions: Members **read**. Subscribe to no webhook events.
- Installation: **Only on this account**, select **only finite**.

The reviewed machine-readable manifest is
`automation/github/apps/maintainer-decisions.json`. Administration read permits
checking each reviewer's current effective repository role. Organization Members read
permits live verification of the private `closure-labs/super-admins` team.
The [CI execution admission worker](ci-execution-admission.md) needs Actions
write to approve eligible runs. The decision workflow requests only Actions
read and cannot dispatch builds. Checks write provides the required check's distinct
App identity. Contents/PR write creates bot-authored proposals; Issues write maintains
the single health issue. No Workflows write, secrets access, or signing key access.
Keep cl-sec-audit read-only; its repository settings audit uses a separate App.

CL Decider is now installed (App ID `5384448`, bot `cl-decider[bot]`). Its
organization values are `DECIDER_CLIENT` (client ID, variable or secret) and
`DECIDER_KEY` (PEM secret). Workflows map these into SecretSpec's canonical
`FINITE_REVIEW_CLIENT_ID` and `FINITE_REVIEW_PRIVATE_KEY` keys, with no duplicate
private key storage. Repository-scoped tokens select only finite.

For another installation, generate a key and store it directly with:

```sh
gh secret set DECIDER_KEY --repo closure-labs/finite < /path/to/app-key.pem
gh variable set DECIDER_CLIENT --repo closure-labs/finite --body CLIENT_ID
gh variable set FINITE_REVIEW_APP_ID --repo closure-labs/finite --body NUMERIC_APP_ID
gh variable set FINITE_REVIEW_BOT_LOGIN --repo closure-labs/finite --body 'app-slug[bot]'
```

Do not paste the private key into chat or commit it. SecretSpec's standalone
`review-app` scope resolves the key only for token generation. Tokens must be
short-lived and restricted to this one repository. The App does not approve PRs.
Only a current human member of `closure-labs/super-admins` (team ID `20196962`)
with maintain/admin repository access can authorize the exact bot PR head.
Other repository or organization administrators cannot substitute for membership.
Membership removal invalidates approval at the next publication boundary.

The pinned team identity is trusted code, not a PR field or environment switch.
A recreated or renamed team, hidden membership, incomplete API response or API
failure stops authorization. Existing release and package-cleanup environment
reviewers are restricted to the Super Admins team; release's repeated review is
removed only after the separately reviewed decision-policy cutover.

To update an existing installation, open
https://github.com/organizations/closure-labs/settings/apps/cl-decider/permissions,
set Organization permissions **Members: Read-only**, save, and approve the
installation's updated permission request. This is a free GitHub permission.
Every authority token explicitly requests Members read while selecting only this
repository. Image signers, promotion and resumed security verification use a
separate read-only App token; registry access retains the workflow token. Raw
scanner jobs receive no App private key or organization-membership token.

Before cutover, verify the App's check on an ordinary PR, a proposed decision,
a changes-requested review, a new head push, and the merge queue. Bind the required
`Maintainer decision authority` check to **this App's numeric integration ID**,
not GitHub Actions. Keep existing enforcement and the release environment's human
reviewer until this check is healthy and the initial human baseline is merged.
Never change a policy file or repository variable to simulate that approval.

## StepSecurity Community settings

Use Harden Runner on GitHub-hosted runners with `egress-policy: audit`.
Community remediation PRs are optional suggestions reviewed through the normal
PR process. Keep the dashboard on Community: GitHub Checks, workflow run policies
and Actions governance belong to the paid offering. CL Decider supplies the
required human decision check.

Audit mode does not impose a repository egress allowlist. StepSecurity's global
blocklist still blocks known malicious destinations even in audit mode; this is
an upstream runtime protection, separate from human decisions on CVE findings.
See the [Harden Runner feature documentation](https://github.com/step-security/harden-runner#community-free).
No policy-store, API-key, Enterprise checks, or trial settings are configured.
