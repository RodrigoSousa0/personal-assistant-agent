## Work package

<!-- e.g. D3.2 WhatsApp read path -->

## What changed and why

## Evidence

<!-- Tests added or run, fixture results, `pa doctor` output, screenshots of
gate checks. Say what was not verified. -->

## Checklist

- [ ] CI is green: `ci-ok` passed (ruff, pyright, pytest on Windows and Ubuntu, pre-commit, plan snapshot)
- [ ] No personal data, tokens or sessions in the diff; fixtures are synthetic
- [ ] New dependencies are in `uv.lock` and `THIRD_PARTY_NOTICES.md`
- [ ] External writes follow the action rules (approval, correlation key, readback)
- [ ] The reviewer can explain this change at the defence
