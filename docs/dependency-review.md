# Review native dependency updates

Dependabot remains the PR author. The dependency exception authenticates its
native bot identity (`dependabot[bot]`, user ID `49699333`) and both repository
IDs before considering a same-repository, open PR targeting `main`. Labels,
titles, comments and self-reported dependency metadata never grant authority.

The initial supported family is existing GitHub Actions pins in workflow and
composite-action files, including existing reusable-workflow references. Every
changed file must already exist as a regular `100644` blob. Complete immutable
merge-base/head trees and hash-verified bytes must agree with the complete
native PR inventory. Nothing is inferred from a potentially truncated patch.

The trusted worker parses actual `uses` nodes and permits only a full 40-hex
commit change for the same action owner, repository and subpath, plus its
adjacent `# vN`, `# vN.N` or `# vN.N.N` comment. It verifies the new commit against
that exact upstream tag, including bounded annotated-tag dereferencing. A SHA
merely visible through a repository's commit endpoint is insufficient.
Everything outside those spans must remain byte-identical. New actions,
permissions, events, scripts, inputs, environment changes, renames, file modes,
duplicate YAML keys, aliases, tags and multiline lookalikes are rejected.

Unsupported forms or moved/missing upstream tags remain blocked with a precise
diagnostic; there is no bot exemption or automatic reauthoring. Correct the
same PR where possible and review its new head. Lock files are not included:
FINite's paired `flake.lock`/`devenv.lock` and qualified Foundation input need
their own typed source/provenance contract before native Nix ownership changes.

## An action bump is one PR

GitHub's allowed-actions setting names repositories, not commits. Each
third-party action has one `owner/repo@*` pattern in
`actions.selected_actions.patterns_allowed` of
[`automation/github/repository-security.json`](../automation/github/repository-security.json).
A Dependabot bump of an already-allowed action therefore starts its workflows
without a second PR or a settings edit. Dependabot opens two grouped PRs,
`github-owned` (`actions/*`, `github/*`) and `third-party` (everything else).

The exact commit is still enforced, by three independent controls:

- GitHub's `sha_pinning_required` setting and `tests/ci/delivery-policy.py`
  require every `uses:` reference to be a full 40-hex commit.
- The trusted worker verifies each new commit against the upstream published
  tag, as described above.
- A Super Admin approves the exact PR head.

Keep `verified_allowed: false`. Marketplace verification alone must never
authorize an action.

An administrator must keep the live setting (Settings → Actions → General →
"Allow closure-labs, and select non-closure-labs, actions and reusable
workflows") equal to the patterns in that JSON file. The repository security
audit reports any difference as drift on
`actions.selected_actions.patterns_allowed`. Adopting a new action is the only
change that needs a pattern: add it to the JSON file and both
`tests/fixtures/repository-security` snapshots in the PR that introduces the
action, then add it to the live setting. Remove an unused pattern from the same three files
and the live setting once no direct or nested caller requires it.

Saving that settings page can also change two neighbouring toggles, which is
how both were found enabled on 2026-11-28. After every edit, confirm that
"Allow actions created by Marketplace verified creators" and "Allow GitHub
Actions to create and approve pull requests" are still unticked. The policy
file cannot be changed to accept them: the audit rejects a policy with either
enabled as unsafe. No workflow needs them, because every third-party action is
covered by a pattern and every automated pull request is opened with an App or
fine-grained token rather than the workflow token.

Keep `DeterminateSystems/nix-installer-action@*` in the allowlist even though
it has no direct callers under `.github`. The
[Determinate v3.25.0 composite](https://github.com/DeterminateSystems/determinate-nix-action/blob/cd3e3d6d91e9e7ba9b416a3ad5e5ea1fbc2c072f/action.yml)
used by `.github/actions/setup-nix` calls the
[installer](https://github.com/DeterminateSystems/nix-installer-action/blob/c8249a3f7a40404c74628cf4686960563414c544/action.yml)
internally. GitHub also applies the allowlist to these calls. Recheck nested
`uses` entries at the actual pinned revisions before removing any pattern.

## Never use "Update branch" on a Dependabot PR

"Update branch" adds a merge commit authored by the person who clicked it. The
PR is then no longer Dependabot-only, so the dependency exception stops
applying, and Dependabot refuses `@dependabot rebase` because the branch has
foreign commits. The `main` ruleset does not require branches to be up to date
(it is non-strict) and the merge queue tests the merged result, so updating the
branch is never needed. If a Dependabot PR is stale or conflicted, comment
`@dependabot rebase`; if someone already pushed to it, comment
`@dependabot recreate`.

## Human merge approval remains mandatory

After a successful PR build, trusted discovery identifies the exact open,
ready Dependabot PR from the native run. A separate job verifies the pin
changes with read-only credentials. Only then does it mint a short-lived
Decider token with Contents and Pull requests write access. It checks the
same live test merge, the main ruleset and both required App identities,
then requests auto-merge once with the exact head. It cannot write checks.
A changed head, changed merge, draft or prior request stops the operation.
If auto-merge is unavailable, inspect the current PR and enqueue it after
approval. There is no daily bulk queue operation or personal queue token.

The existing App authority check requires an active human member of the pinned
`closure-labs/super-admins` team with maintain/admin access to approve the exact
current head. A push, dismissed/withdrawn approval, unresolved eligible changes
request or lost eligibility blocks authority. The dependency exception does
not change who may submit release or security proposals, and cannot publish a
product. Merge-queue governed content must still match the approved PR head.

The ordinary PR preflight uses standard-library metadata/tree checks only. It
does not grant approval or claim semantic pin validation. The trusted-main App
merge-authority worker performs the strict parser and live review checks.
Execution admission independently performs the same strict pin classification
and live bot/repository/head revalidation without requiring human review. It
resolves a pinned Python/PyYAML tool before App credentials and never loads PR
code with those credentials. Only precisely bound native Actions executions
are approved. PR readiness is unchanged; protected merge review remains
mandatory. The admitted PR jobs receive no secrets or write permissions.

A successful review collector wakes discovery for older blocked runs. Completed
trusted-main authority workflows provide bounded recovery if that event was
missed; they do not dispatch replacement CI or grant approval themselves. A
successful workflow is only a signal to reconcile, never approval evidence.
Cached App results also do not prove perpetual eligibility: scheduled authority
reconciliation refreshes observations aged ten minutes or more. The review
itself does not expire; current-head review and current eligibility are checked
again rather than asking a still-eligible human to repeat an unchanged review.

See [trusted CI admission](ci-execution-admission.md),
[approval recheck](approval-recheck.md) and
[GitHub's Dependabot execution restrictions](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-on-actions).
