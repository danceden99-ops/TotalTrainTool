---
trigger: always_on
description: Always pull from GitHub before committing/pushing to avoid stale local state.
---

# GitHub Sync Rule: Always Pull Before Push

Before pushing any commits or tags to GitHub (`git push`):
1. Run `git fetch origin` and `git pull --rebase` (or `git pull --ff-only` when the working tree is clean, or stash/commit cleanly and pull) so the local branch has the latest commits and tags from `origin`.
2. If there are merge/rebase conflicts or unexpected remote commits, stop and report them to the user before pushing.
