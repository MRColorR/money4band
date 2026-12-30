# Dashboard frontend checks

The dashboard is local-only by default and deliberately remains noindex.
The browser suite uses deterministic mock API responses, not a live Docker
installation or provider account. It checks user journeys, locale detection,
theme persistence, responsive layout and accessibility.

```sh
npm ci --ignore-scripts
npx playwright install chromium
npm run test:browser
npm run test:frontend
```

The quality matrix captures 320, 375, 768, 1024 and 1440 px in English,
German and Simplified Chinese, in light and dark mode. Axe checks run at
320 and 1440 px on the overview and the setup journey at 320 px
(serious/critical issues fail the job). Review the full
reports, including other findings, focus order and actual mobile devices;
automated checks alone do not prove WCAG conformance.

The 30 versioned Linux reference images were reviewed from the
[frontend report](https://github.com/MRColorR/money4band/actions/runs/52846846309)
(artifact 18280981778, commit `088818c03e124cc323eb9a93d7f107907c0bcaac`).
CI uses Ubuntu 24.04 and the locked Playwright Chromium version. It requires
these references and runs with `--update-snapshots=none`, failing on visual
differences beyond Playwright's screenshot comparison tolerance or missing
references. Windows and macOS run functional, accessibility and screenshot
capture checks, without comparing their OS-specific rasterization to Linux.

To intentionally refresh the references, use the matching Linux environment:

```sh
M4B_UPDATE_BASELINES=1 npm run test:frontend -- --update-snapshots
```

Review changes before committing to `tests/frontend-quality.spec.cjs-snapshots/`.
Never approve or refresh baselines automatically to silence a failing check.

## Release gate

Before a new stable release, verify the exact candidate commit through PR
checks and the existing packaged build workflow, including fresh-install
and encrypted-config upgrade smoke tests on every shipped operating system
and architecture. Use a disposable fixture, not a live stack. Verify the
release checksums and the maintainer's signed commit/tag and artifact-signing
policy where applicable. A green local frontend test is not a release gate;
review the CI screenshot references and approve the release separately.
