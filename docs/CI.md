# Continuous integration

Every pull request, and every push to `main`, runs `.github/workflows/ci.yml`. The jobs run in
parallel, only for the areas a change touches, and end in one job, **CI gate**: that is the check to
require on `main`. A pull request also gets two comments: the test report and the recordings of the
browser specs.

```
changes ──┬─ backend-lint ────── ruff, import contracts, Django checks, model drift
          ├─ backend-test ─────── pytest + coverage on Python 3.13 / PostgreSQL 16 and 3.14 / 18
          ├─ frontend ─────────── TypeScript, ESLint, Jest + coverage, production build, Worker tests
          ├─ e2e ──────────────── Playwright specs against the seeded stack
          ├─ workflows ────────── actionlint, zizmor
          ├─ backend-security ─── pip-audit, bandit
          └─ frontend-security ── pnpm audit of the packages that ship
secrets ───── gitleaks over the commits of the change
dependency-review ── what the pull request adds (pull requests only)
report ────── one test-report comment on the pull request
previews ──── an animated image of every browser-spec recording (no write token, ffmpeg)
recordings ── one comment: the link to the report and the videos, the images shown inline
gate ──────── passes when every job above passed or was skipped on purpose
deploy ────── releases the live demo (pushes to main only, after the gate, once DEPLOY_ENABLED is set)
```

Besides `ci.yml`: `codeql.yml` (code scanning, results under *Security*), `security-audit.yml`
(the dependency audits again every Monday, new advisories do not wait for a code change) and
`dependabot.yml` (weekly grouped update pull requests, 7 days after a release).

## What each job guarantees

| Job | Fails when | Run it locally |
|---|---|---|
| Backend lint and contracts | ruff finds a bug pattern (`F E9 E7 B UP C4 SIM S`, see `backend/ruff.toml`), a module or class has no docstring (`D100`, `D101`), `django.http` is imported outside the HTTP adapters (`TID251`), a slice imports upwards or the domain imports DRF (`lint-imports`), `manage.py check` fails, a model changed without a migration, `manage.py check --deploy --fail-level WARNING` fails under `config.settings.prod` | `cd backend && ruff check apps config tests && lint-imports && python manage.py makemigrations --check --dry-run` |
| Backend tests | a test fails (that includes the route table and the OpenAPI contract of v1: `tests/routes.expected.txt`, `tests/openapi.v1.yaml`), coverage drops under 90 % (`backend/.coveragerc`), the lines the pull request changes are covered under 85 % (diff coverage), `seed_dev` / `--reset` break on PostgreSQL 18 | `cd backend && python -m pytest --cov` (`TEST_DB_ENGINE=postgres` for PostgreSQL) |
| Frontend | `tsc` reports a type error (strict, the tests included), ESLint reports anything (module boundaries, "screens use hooks, not `api.ts`", `no-console`, `any` and `@ts-ignore` included, no warnings allowed), a Jest test fails, coverage drops under the floor in `package.json`, the production build has a warning, a test of the Cloudflare Worker fails (`frontend/worker`) | `cd frontend && pnpm run typecheck && pnpm run lint && pnpm run test:ci && pnpm run build && cd worker && node --test` |
| Browser specs | a spec in `e2e/specs` fails twice (one retry; a spec that only passes on the retry is reported as *flaky*) | see below |
| Workflow lint and security | `actionlint` / shellcheck find an error, `zizmor` finds a medium or worse issue (injection, over-broad permissions, an action not pinned by SHA) | `actionlint` and `zizmor --min-severity medium .` |
| Secret scan | gitleaks finds a credential in the commits of the change (`.gitleaks.toml`) | `gitleaks git --redact .` |
| Backend security | `pip-audit` finds a known vulnerability in `requirements.txt`, `bandit` finds a medium or worse issue | `cd backend && pip-audit -r requirements.txt && bandit -r apps config -ll -x apps/seeding` |
| Frontend security | a package that ships to the browser has a high or critical advisory (the build toolchain is summarised, not gated) | `cd frontend && node ../.github/scripts/audit-runtime-dependencies.mjs` |
| Dependency review | the pull request adds a dependency with a high advisory | – |

Coverage is a floor, not a goal: the backend sits at ~96 %, the frontend at ~85 %. Raise
`fail_under` in `backend/.coveragerc` and `coverageThreshold` in `frontend/package.json` when the
numbers grow; never lower them to make a pull request pass.

A new advisory fails every branch at once, because nothing in the code changed. One that has no
fixed release and does not reach the application is ignored **by id** in both `pip-audit` calls
(`ci.yml` and `security-audit.yml`, `--ignore-vuln`), with the reason written next to it; the ignore
is removed when a fix ships. Today there are two: `CVE-2026-106454`, a ReDoS in the IMAP server of
Twisted (`twisted.mail`), which nothing here serves (Daphne uses Twisted for HTTP and WebSockets;
the fix is in `twisted/twisted#12788` and not released yet), and `CVE-2026-137940`, a crash in
Pillow's `ImageMath`, which nothing here calls (uploads are only opened and verified). Anything else
that appears is fixed by upgrading the pinned requirement.

## The test report

Every test job writes a [CTRF](https://ctrf.io) JSON report (`pytest-json-ctrf`,
`jest-ctrf-json-reporter`, `playwright-ctrf-json-reporter`). The `report` job gathers them into
one sticky comment on the pull request (summary, per-file results, failures with their stack
trace, flaky and slowest tests) and into the job summary. The comment is updated in place; the job
holds the only write token of the pipeline and runs no repository code. Pull requests from forks
only get the job summary.

## The recordings

CI films every browser spec, not only the failures, and puts the recordings on the pull request in
a second sticky comment that is updated in place:

* **The verdict and the link.** The *Browser specs* job writes a short text
  (`.github/scripts/e2e-recordings.mjs`): how many specs passed, failed or passed only on the retry,
  how many recordings there are, the commit they belong to, and a link to the `playwright-evidence`
  artifact with the HTML report and the video of every spec. Unzip it and open
  `playwright-report/index.html`; the videos are also plain files in `test-results/`. They are kept
  for 14 days and need a GitHub sign-in to download.
* **The previews.** GitHub plays no video that a workflow could upload, but it shows an animated
  image. The `previews` job turns each recording into an animated WebP with ffmpeg
  (`.github/scripts/e2e-previews.mjs`: up to 1280 px wide, 10 frames a second, about 100 KB each; failed
  and flaky specs first, at most 40). The `recordings` job publishes them and shows them in the
  comment, one folded group per spec file. **A click on a preview opens it, at full size, in a
  browser tab.** The videos themselves, with controls, are in the artifact.

**Why WebP, and why a branch.** What a click does depends on how the file is served, not on the
comment. GitHub serves release assets and artifacts as downloads, so a click on an image hosted there
saves a file; it serves MP4 and WebM from a repository as `application/octet-stream` and has no
player for them. `raw.githubusercontent.com` serves images as images. An animated WebP of a recording at 1280 px is
less than half the size of its GIF at 800 px, in full colour, and every current browser plays it.

**Where the images live.** On the branch `ci-recordings-pr-<number>`, one per pull request: a single
commit, replaced by force on every run, with the images in a folder named after the tested commit
(so that no cache shows an old one). The history does not grow. After it has updated the comment, a
run deletes the branches of pull requests that are closed. The images are public, like the
repository: anyone with a link sees them, while the artifact needs a sign-in. The recordings show the
seeded development data only. If the repository becomes private the images break; the link in the
comment still works.

**Trust and failure.** `previews` has no write token and is the only job that decodes files the pull
request produced. `recordings` has `contents: write` (the branch) and `pull-requests: write`, checks
nothing out, runs no repository code, and checks the names, sizes and headers of the images before it
publishes them. Neither is part of the **CI gate**: when something goes wrong the comment only has
the link, the pull request never turns red for it. A run for a commit that is no longer the head of
the pull request posts nothing, and a push that touches no browser spec leaves the previous comment
standing (it names the commit it describes). Forks and Dependabot get a read-only token and no
comment: the text is in the summary of the *Browser specs* job.

## The live demo

The `deploy` job releases a push to `main` once the **CI gate** has passed: the API on Heroku, then the
app and its Worker on Cloudflare, then it asks the site whether it answers. It is skipped unless the
repository variable `DEPLOY_ENABLED` is `true`, takes its tokens from the environment `production`
(which only `main` may use), and builds everything before it releases anything. A new run on `main`
waits for the one before it instead of cancelling it, so a release is never cut in half. The set-up,
and what to do when a release goes wrong, is in [DEPLOYMENT.md](DEPLOYMENT.md).

## Browser specs

`e2e/` holds Playwright specs that run against the real stack with the development data:
`seed_dev` creates the accounts the specs sign in as (`demo.student@…`, `james.okafor@…`,
`demo.admin@…`, `mei.lin@…`, `noah.bennett@…` and the others listed by `seed_dev --list`).

```bash
# once: the specs use the production build, here with the address of the API in terminal 1
cd frontend && pnpm install --frozen-lockfile && REACT_APP_API_URL=http://localhost:8000/api/v1 pnpm run build
cd ../e2e && pnpm install --frozen-lockfile && pnpm exec playwright install chromium

# a freshly seeded database (the specs change data, e.g. approve a course)
cd ../backend && python manage.py migrate && python manage.py seed_dev --reset
THROTTLE_LOGIN=1000/min python manage.py runserver 8000   # terminal 1: the specs sign in dozens of
                                                          # times a minute, the default is 10/min (429)
cd ../e2e && pnpm run serve                     # terminal 2: serves frontend/build on :3000
SEED_PASSWORD=<the seeded password> pnpm test   # terminal 3 (SEED_PASSWORD is in backend/.env)
pnpm run report                                 # open the HTML report of the last run
```

Rules the specs follow:

* **Few, and about user-visible flows.** Logic belongs in pytest / Jest; a browser spec exists for
  what only a browser proves (sign in, role guards, a page shows the numbers of the seeded world,
  an action changes what the next page shows).
* **They describe the seed.** Expected numbers come from `apps/seeding/data`; a change there that
  moves a number is a change to the spec in the same pull request.
* **Order matters, data is shared.** One worker, files in alphabetical order, one seeded database.
  A spec that changes data (approving a course) says so and picks data no other spec reads. To run
  the suite again locally, reseed first (`seed_dev --reset`).
* **No assumption about list order.** PostgreSQL and SQLite order NULLs differently (a course that
  was never visited comes first on PostgreSQL), and CI runs on PostgreSQL: find a card by its title,
  not by its position.
* **Evidence on every run.** CI keeps the HTML report, a video of every spec and a trace of every
  failed spec as the `playwright-evidence` artifact for 14 days (see *The recordings*). The videos
  are as large as the viewport and each action is followed by a 250 ms pause, so that they can be
  followed. Locally only a failed spec keeps a video; set `CI=1` to record everything as CI does.

## Reading a red pull request

1. Open the **CI gate** job summary: it lists every job and its result.
2. The failed job's own summary has the coverage table or the audit result; the test report comment
   has the failing test with its stack trace.
3. For a browser spec follow the link in the recordings comment (or download `playwright-evidence`
   from the run): the report shows the video and the steps of the failed spec, and
   `pnpm exec playwright show-trace <trace.zip>` in `e2e/` replays its trace.

## Pipeline rules

* Workflow permissions are `contents: read`; a job asks for more only where it needs it.
* Third-party actions are pinned by commit SHA with the version in a comment; Dependabot moves both.
* Untrusted values (`github.event.*`, matrix values in shell) reach scripts through `env:`, never
  through `${{ }}` inside `run:`.
* Every job has a `timeout-minutes`; a new pull request run cancels the previous one (on `main` it
  waits, see *The live demo*).
* Changing `ci.yml`, its actions or scripts runs every area, so the pipeline is tested by itself.

## Settings only an admin can change

On GitHub (*Settings → Branches → Branch protection rule for `main`*): require a pull request,
require the status check **CI gate** (and nothing else: job names may change, the gate stays),
require branches to be up to date. Optionally require the **CodeQL** checks as well.

*Settings → Security*: switch on the **dependency graph** (the *Dependency review* job warns and
skips itself until it is on) and Dependabot alerts.
