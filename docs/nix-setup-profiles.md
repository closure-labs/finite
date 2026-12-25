# Nix cache selection

Every call to `setup-nix` declares one `cache-mode`. The action rejects
unknown or missing values before installation.

| Mode | Caller | Restored data |
| --- | --- | --- |
| `checks` | Build Finite runtime checks | Bounded store snapshot, falling back to sources on schema mismatch |
| `sources` | Cache maintenance | Source downloads only |
| `none` | Other jobs | No GitHub Actions cache |

Only trusted main pushes, schedules and manual runs can save caches.
Resource limits are selected independently with `resource-mode`.
