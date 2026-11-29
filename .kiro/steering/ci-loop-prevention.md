# CI Loop Prevention Steering — GitGazer

When creating or reviewing GitHub Actions workflows for this project:

1. **Any workflow step that commits back to the repo must include `[skip ci]` in the commit message.**
   Required message format: `chore: update README diagram [skip ci]`

2. **The workflow must include a job-level `if` guard** that skips execution when:
   - `github.event.head_commit.message` contains `[skip ci]` (case-insensitive), OR
   - `github.actor` ends with `[bot]`

3. **The commit/push step must be conditional** — only run when `README.md` actually changed:
   ```yaml
   if ! git diff --quiet README.md; then
     git add README.md
     git commit -m "chore: update README diagram [skip ci]"
     git push
   fi
   ```

4. **`should_skip(commit_message, author_login) -> bool`** in `gitgazer/ci_guard.py` is the Python-layer guard. It must be called in any code that processes commit webhooks.

5. Never use `git push --force` in the workflow.
