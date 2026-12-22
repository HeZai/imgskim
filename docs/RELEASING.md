# Releasing & Branch Protection Guide / 发布与分支保护说明

## Release Process / 发布流程

Releases are triggered **only** by pushing an explicit semantic version tag matching `v*` (e.g., `v0.2.0`).

1. Update `VERSION` in `lib/imgskim_core.py` (e.g., `VERSION = "0.2.0"`).
2. Ensure all local checks pass:
   ```bash
   python3 -m unittest discover -s tests -v
   ruff check . bin/imgskim
   ruff format --check . bin/imgskim
   bash -n scripts/install.sh
   ```
3. Merge the version-bump PR to `main`.
4. Create and push an annotated tag matching `v<VERSION>`:
   ```bash
   git tag -a v0.2.0 -m "Release v0.2.0"
   git push origin v0.2.0
   ```
5. `.github/workflows/release.yml` automatically:
   - Verifies the tag name matches `lib/imgskim_core.py`'s `VERSION`.
   - Runs `unittest`, `ruff`, and `bash -n` with `cwebp` installed.
   - Builds `imgskim-<tag>.tar.gz` and `SHA256SUMS.txt` and verifies the checksum.
   - Publishes the GitHub Release using minimal job-level `contents: write` permission.

## Recommended Branch Protection for `main` / 建议的 `main` 分支保护规则

Configure the following rules in GitHub Repository Settings → Branches (or Rulesets):

- **Require a pull request before merging** (with at least 1 approving review for team repos).
- **Require status checks to pass before merging**:
  - `Test (ubuntu-latest, Python 3.9)`
  - `Test (ubuntu-latest, Python 3.12)`
  - `Test (macos-latest, Python 3.9)`
  - `Test (macos-latest, Python 3.12)`
  - `Ruff Lint & Format`
- **Require branches to be up to date before merging**.
- **Disallow force pushes** and **disallow branch deletion** on `main`.
- **Protect version tags (`v*`)** so only maintainers can create or delete release tags.
