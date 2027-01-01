# Deployment

The live demo is two services behind one address:

```
visitor ── https://learning-platform.<account>.workers.dev     a Cloudflare Worker (frontend/worker)
              ├─ /api/*, /ws/*     the Heroku app coursera-lms: Daphne + Django ── Heroku Postgres
              ├─ /media/*          the Cloudflare R2 bucket learning-platform-media
              └─ everything else   the React build
```

* **One address**, because the session lives in `SameSite=Lax` cookies: a browser sends them only to the site
  that set them. An app on `workers.dev` that called `herokuapp.com` itself could not stay signed in, so the
  Worker passes the calls on.
* **A bucket**, because Heroku empties the disk of an app at least once a day. Django writes the uploads to R2
  (`R2_*`), the Worker reads them from there. What students hand in is never served below `/media`: the API
  gives those files out, after checking who is asking.
* **A shared secret** (`EDGE_SECRET`), because the Heroku address is open to everybody. Django refuses whatever
  does not come through the Worker, and takes the visitor's address from it: the sign-in limits count per
  visitor and nobody gets around them.
* **Closed sign-up**, because every visitor can open the demo's administrator and read the list of users. Who
  wants to start from nothing gets a new student with a made-up name (**Explore as New student**).

## What it costs

| | Per month |
|---|---|
| Heroku Basic dyno (always on, 512 MB) | $7 |
| Heroku Postgres Essential-0 (1 GB, 20 connections) | $5 |
| Cloudflare Worker, static files and R2 | $0 within the free plan (100,000 requests to the Worker a day, 10 GB) |

## Settings

**Heroku** (`heroku config:set NAME=value -a coursera-lms`). `<site>` is the host name of the Worker.

| Variable | Value | Why |
|---|---|---|
| `DJANGO_SETTINGS_MODULE` | `config.settings.prod` | `manage.py` takes the development settings otherwise |
| `ALLOWED_HOSTS` | `<site>` | the Worker reports the address the visitor asked for |
| `FRONTEND_URL`, `CORS_ALLOWED_ORIGINS` | `https://<site>` | addresses of uploads, the way back from Stripe, who may open a socket |
| `DEMO_MODE`, `SIGNUP_OPEN` | `True`, `False` | the demo sign-in and the seeding tools; no real names in the user list |
| `CHANNEL_LAYER` | `memory` | one process, so no Redis |
| `BEHIND_TLS_PROXY` | `True` | Heroku ends the TLS connection |
| `MAX_CONCURRENT_REQUESTS` | `12` | every request has a database connection, and the plan allows 20 |
| `UPLOAD_MEMORY_MB` | `2` | larger uploads wait on the disk, not in the 512 MB |
| `THROTTLE_UPLOADS` | `20/hour` | per user |
| `AUTH_LEGACY_TOKEN_TRANSPORT`, `API_LEGACY_ALIASES` | `False` | nobody uses an older client |
| `R2_BUCKET`, `R2_ACCOUNT_ID` | `learning-platform-media`, the id of the Cloudflare account | where the uploads are |
| `DISABLE_COLLECTSTATIC` | `1` | Django serves no static files here |
| `DATABASE_URL` | set by Heroku | |
| `SECRET_KEY`, `SEED_PASSWORD` | secret | signs the sessions; the password of the seeded accounts |
| `EDGE_SECRET` | secret, the same as in the Worker | |
| `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | secret | a key for this one bucket |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | secret, **test mode only** | optional: without them the checkout says that it is not available |

**The Worker**: everything but `EDGE_SECRET` is in [`frontend/worker/wrangler.jsonc`](../frontend/worker/wrangler.jsonc).

**The build**: `.python-version`, `requirements.txt`, `Procfile` and `.slugignore` in the root are for Heroku
only, which looks for them there.

## The first deployment

Needs the [Heroku CLI](https://devcenter.heroku.com/articles/heroku-cli), signed in, and an app of the name in
`wrangler.jsonc` (`BACKEND_ORIGIN`). The commands run in the root of an up-to-date `main`.

1. **The services.**

   ```bash
   (cd frontend/worker && pnpm install && pnpm exec wrangler login)
   (cd frontend/worker && pnpm exec wrangler r2 bucket create learning-platform-media --location enam)
   heroku buildpacks:set heroku/python -a coursera-lms
   heroku addons:create heroku-postgresql:essential-0 -a coursera-lms -- --version=18
   ```

   `enam` is eastern North America, where Heroku's US region is. Without it the bucket is made near the person
   who runs the command, and every upload travels there.

2. **The app and the Worker.** The output names the address of the site. Nobody can sign in there until the API
   runs (step 5).

   ```bash
   (cd frontend && pnpm install && pnpm run build)
   (cd frontend/worker && pnpm run deploy)
   ```

3. **The settings** of the table above, then the secrets. Made on the spot, so that nobody ever sees them:

   ```bash
   new() { python -c "import secrets; print(secrets.token_urlsafe(48))"; }
   edge=$(new)
   (cd frontend/worker && echo "$edge" | pnpm exec wrangler secret put EDGE_SECRET)
   heroku config:set EDGE_SECRET="$edge" SECRET_KEY="$(new)" SEED_PASSWORD="$(new)" -a coursera-lms > /dev/null
   ```

   The key of the bucket comes from the Cloudflare dashboard (*R2, Manage API tokens*: **Object Read & Write**,
   for **this bucket only**). Secrets that come from a web page are best pasted into another one: the config
   vars on the *Settings* tab of the Heroku app.

4. **Stripe, in test mode** (optional). Add a webhook for `https://<site>/api/payments/stripe/webhook/` with the
   events `checkout.session.completed`, `invoice.payment_succeeded`, `invoice.payment_failed`,
   `customer.subscription.updated` and `customer.subscription.deleted`, in the payload style **Snapshot**: the
   style *Thin*, which Stripe suggests, leaves out the object that the API reads. Set `STRIPE_WEBHOOK_SECRET`
   first and `STRIPE_SECRET_KEY` second: with a key but no webhook secret the API refuses to start.

5. **The API and its data.** Every release migrates the database before it goes live (`Procfile`).

   ```bash
   git push heroku main                       # once: heroku git:remote -a coursera-lms
   heroku ps:scale web=1:basic -a coursera-lms
   heroku run --exit-code -a coursera-lms -- "cd backend && python manage.py seed_dev --force"
   ```

6. **The daily reset**, which undoes what visitors changed and removes their accounts. It runs in one
   transaction: nobody sees an empty site, and a reset that fails changes nothing. In the half minute it takes
   the site can be read; what writes, a demo button for example, waits for the end. Whoever was signed in signs
   in again. Jobs can only be added on the page that the second command opens.

   ```bash
   heroku addons:create scheduler:standard -a coursera-lms
   heroku addons:open scheduler -a coursera-lms       # add a job, daily at 02:00 UTC:
   ```

   ```
   cd backend && python manage.py seed_dev --reset --force && python manage.py flushexpiredtokens
   ```

7. **The clean-up of videos.** The reset deletes the files of what it removes. This rule gets those that a visitor
   replaced or deleted before that, which no row points at any more. The seeded courses keep nothing in this folder.

   ```bash
   cd frontend/worker
   pnpm exec wrangler r2 bucket lifecycle add learning-platform-media expire-demo-uploads media/lectures/ --expire-days 2
   ```

## Releasing a change

**Automatically.** A push to `main` that passes the **CI gate** is released by the job *Deploy the live demo*
(`.github/workflows/ci.yml`): the API first, then the app, so that a new page never talks to an old API. It is
switched on once, on GitHub:

1. *Settings, Environments*: an environment `production`, with `main` as the only deployment branch and the
   secrets `HEROKU_API_KEY` (from `heroku authorizations:create`; the scope `write-protected` is not enough to
   push), `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` (an account token with *Workers Scripts: Edit*).
   Both tokens reach more than this project, which is why only `main` gets them.
2. *Settings, Secrets and variables, Actions, Variables*: `SITE_URL` (`https://<site>`) and `DEPLOY_ENABLED`
   (`true`; anything else stops the releases).

**By hand**, from an up-to-date `main`:

```bash
git push heroku main
(cd frontend && pnpm run build && cd worker && pnpm run deploy)
```

## Checking a release

| What | Expected |
|---|---|
| The site, and a deep link such as `/student/courses` after signing in | the page, also after a reload |
| The four demo buttons of the login page | sign in |
| `https://<app>.herokuapp.com/api/v1/auth/demo/` | 403, `edge_only` |
| The catalogue | the course pictures load from `/media/` |
| Messages, in two browsers (the demo student and the demo instructor) | a message appears at once |
| The checkout of a new student, with the card `4242 4242 4242 4242` | the membership is active |
| `heroku logs -a coursera-lms`, `pnpm exec wrangler tail` in `frontend/worker` | no errors, no `R14` (memory) |

## When something goes wrong

* **The app or the Worker**: `pnpm exec wrangler rollback` in `frontend/worker` brings the previous version back.
* **The API**: `heroku rollback -a coursera-lms` does, settings included. Migrations are not undone.
* **The data**: run the command of the daily reset (`heroku run ...`). Nothing in the database is worth keeping.
* **A failed release**: when a migration fails, Heroku keeps the old version running and the job turns red.
* A rollback lasts until the next push to `main`. Set `DEPLOY_ENABLED` to `false` to hold it.

## Limits

* **One dyno.** Messages, rate limits and the request limit live in the memory of one process. A second dyno
  needs Redis (`REDIS_URL`) first.
* **A restart a day.** Heroku restarts a dyno about every 24 hours; open chats reconnect by themselves.
* **Memory.** The API holds a hand-in in memory while it is downloaded, about 125 MB for the largest ones (50 MB).
  Three of those at once reach the limit of the dyno, which makes it slow, not unavailable.
* **The free plan of Cloudflare** counts all Workers and buckets of the account together.

## An address of its own

A domain whose DNS is managed by Cloudflare can replace the `workers.dev` address: add
`"routes": [{ "pattern": "courses.example.com", "custom_domain": true }]` to `wrangler.jsonc` and release, then
change `ALLOWED_HOSTS`, `FRONTEND_URL` and `CORS_ALLOWED_ORIGINS` on Heroku, the webhook address in Stripe and
`SITE_URL` on GitHub.

## Trying the Worker locally

```bash
cd frontend && pnpm run build
cd worker && pnpm install
echo "BACKEND_ORIGIN=http://localhost:8000" > .dev.vars
pnpm run dev                    # http://localhost:8787, with an empty bucket of its own
```

The API has to accept the address: `CORS_ALLOWED_ORIGINS=http://localhost:3000,http://localhost:8787` in
`backend/.env`. Course pictures are missing, because a local API keeps its uploads in `backend/media`.
`pnpm test` runs the tests of the Worker.
