# Auren repository rules

These rules apply to every change in this repository. Follow them exactly.

## Version control

1. **Never rewrite shared history.** Do not use `git push --force`, do not rebase pushed branches, and do not amend pushed commits. If a history rewrite seems necessary, stop and ask first.
2. **One logical change per commit.** Do not mix features, fixes, and refactors in one commit.
3. **Clear commit messages.** Use a short imperative subject under 72 characters (for example, "Add diff preview to code workspace writes"). Add a body that explains what changed and why. Call out any change to safety, approval, or payment-blocker code.
4. **Tag releases with semantic versions** (for example v1.1.1, v1.2.0). The tagged commit must describe the release. Never move or delete an existing tag.
5. **Never commit secrets.** Do not commit `.env`, API keys, or local data. Check `git status` and `git diff --staged` before every commit.

## Testing

6. **Run `pytest` before every commit.** Report the result. Do not commit if tests fail without first telling the user.

## Changelog

7. **Keep `CHANGELOG.md` up to date.** Add an entry under "Unreleased" for every user-visible change, grouped as Added / Changed / Fixed / Security.
8. **On tagging,** move the Unreleased entries under the new version heading.

## Session summary

9. **At the end of each session,** list every commit made (hash and subject) and every tag created, so the user can review the history.
