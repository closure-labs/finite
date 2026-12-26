# Nix setup and cache selection

The [shared setup action](../.github/actions/setup-nix/action.yml) sizes Nix
for the runner, verifies its settings and configures the public substituters.
Only two callers request an Actions cache.

| Cache mode | Caller | Restores | Saves |
| --- | --- | --- | --- |
| `none` (default) | Controllers, builders and clean verification jobs | Nothing | Never |
| `checks` | Build Finite aggregate | Store snapshot, or downloads alone if SQLite schemas differ | Successful canonical main pushes and manual main builds |
| `sources` | Optional Cachix writer | Source downloads only | Never |

The cache selection also controls the aggregate's setup observations.
The [cache tests](../tests/ci/cache-sqlite.py) validate inputs across every
workflow and check both the fallback and writer conditions.

Use `resource-mode: native-qualification` for the tighter builder budget.
Jobs that mint App tokens request `credential-resolver: 'true'` so setup
prepares the pinned SecretSpec wrapper before a key is supplied. Neither
option grants cache write access.
