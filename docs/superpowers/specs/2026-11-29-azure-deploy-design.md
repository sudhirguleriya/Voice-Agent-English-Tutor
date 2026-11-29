# Deploy Voice Coach to Azure (free tier, owner-only): design

Date: 2026-11-29 · Status: owner's questions answered; awaiting approval

## Intent and why

Run Voice Coach in the cloud so it can be used from any browser, not only on the laptop, **for one person only**
(sudhir.guleriya@outlook.com). It lives in its **own subscription, `Voicagent_subscription`**
(`1ed4c94a-d658-422a-ac4e-5859fd1d023c`), so its Azure consumption is visible on its own, and it starts on
**free resources only**; later usage decides whether an upgrade (e.g. Basic B1, about $13/month) is needed.
Every push to `main` should test and deploy the app automatically through GitHub Actions.

## Goals

- `https://<app>.azurewebsites.net` works only after a Microsoft sign-in as **sudhir.guleriya@outlook.com**;
  anyone else is refused before the app (and the OpenRouter key behind it) is reached. WebSockets included.
- Push to `main` → tests run → if green, the app is deployed. A manual "Run workflow" button too.
- Data (sessions, mistakes, focus areas, voice profile, speaker model, voice cache) survives restarts and deploys.
- **$0 Azure cost**, with a budget alert so any spend is noticed at once.
- Everything needed to rebuild it from scratch lives in the repo (infrastructure files + setup script).

## Non-goals

Custom domain, more users, scaling, staging slots, containers, Key Vault, Application Insights.

## Anti-goals (failure even if it "works")

- Any secret in the repo or the workflow (the repo is **public**).
- Anyone but the owner able to open the app or spend OpenRouter credit.
- Losing the database on a deploy or restart.
- Any surprise Azure charge.

## Constraints

- **Free F1 Linux plan:** 60 CPU-minutes/day (the app pauses until the next day if exceeded), 1 GB RAM,
  1 GB storage, no "Always On" (sleeps after ~20 idle minutes; first load can take up to a minute), no SLA,
  only one free Linux plan per region per subscription (fine: this subscription is dedicated).
- **Public GitHub repo** `sudhirguleriya/Voice-Agent-English-Tutor`: the workflow may only hold IDs, never secrets.
- **Microphone needs HTTPS:** provided by the default `azurewebsites.net` address.
- **SQLite on App Service:** only `/home` is persistent, and it is network storage, where SQLite's WAL mode is
  unsafe; the journal mode must be switchable (WAL locally, DELETE on Azure).
- In-memory session state (WebSocket sessions, TTS/vocab caches) → exactly **one** worker process.

## Approaches

| | Approach | Trade-off |
|---|---|---|
| **A (picked)** | One-time setup script + infrastructure files (Bicep) create everything; the GitHub workflow only tests and deploys code, through a secret-less OIDC trust limited to this one web app | Most secure for a public repo, repeatable, $0. Infrastructure changes need the script re-run (rare). |
| B | The workflow also creates all Azure resources and sign-in registrations | GitHub would need near-owner rights on the subscription and directory: too much power for a public repo. |
| C | Portal clicks + Azure's auto-generated workflow | Uses a long-lived "publish profile" password stored in GitHub; not repeatable. |

The owner picked **A**.

## Design

### Azure resources (all in `Voicagent_subscription`, region **Central US**)

The owner asked for "a free region, whichever it is": F1 is free in every region, so the closest one to the
owner (US Central time) was chosen.

| # | Resource | Name (proposed) | Tier / setting | Cost |
|---|---|---|---|---|
| 1 | Resource group | `rg-voicecoach` | — | free |
| 2 | App Service plan (Linux) | `asp-voicecoach` | **F1 Free** | $0 |
| 3 | Web App | `app-voicecoach` (globally unique; checked available) | Python 3.13, HTTPS only, TLS 1.2+, FTP off, WebSockets on, 1 worker | $0 (in the plan) |
| 4 | Sign-in app registration + enterprise app | `appreg-voicecoach-web` | single tenant, **"assignment required"**, only the owner assigned | free |
| 5 | GitHub deploy identity (app registration + federated credential) | `appreg-voicecoach-github` | trusts only this repo's `production` environment; role **Website Contributor on the web app only** | free |
| 6 | Budget on the subscription | `budget-voicecoach` | $1/month, email at 50% / 100% actual | free |
| 7 | Logging | App Service file-system logs (log stream) | 3 days, 35 MB | free |

Microsoft.Web (and Microsoft.Consumption for the budget) resource providers get registered (free).
OpenRouter usage stays billed by OpenRouter as today; it is not an Azure cost.

### Access control (owner only)

1. **App Service Authentication ("Easy Auth"), Microsoft identity provider:** every request without a sign-in
   cookie is redirected to Microsoft sign-in, including `/api/*`, `/static/*` and the WebSocket upgrade (the
   browser sends the same cookie on the same-origin WebSocket). Token store on.
2. **"Assignment required" on the enterprise app** with only `sudhir.guleriya@outlook.com` assigned: any other
   Microsoft account is refused by Microsoft itself (error AADSTS50105).
3. **App-side backstop:** a small middleware in the app, active only when `ALLOWED_EMAILS` is set (on Azure),
   checks the `X-MS-CLIENT-PRINCIPAL-NAME` header that Easy Auth adds (and strips from client requests) against
   `ALLOWED_EMAILS`, for HTTP and WebSocket; anything else gets 403 / close. Locally (`ALLOWED_EMAILS` unset)
   nothing changes. Comparison is case-insensitive and accepts the `live.com#` prefix that personal Microsoft
   accounts carry in a directory (e.g. `live.com#sudhir.guleriya@outlook.com`). *(builder's call)*

### App configuration (App Settings, set by the setup script)

| Setting | Value | Note |
|---|---|---|
| `OPENROUTER_API_KEY` | read from the local `.env` by the script | encrypted at rest in Azure; never in git or GitHub |
| `DATA_DIR` | `/home/data` | persistent storage |
| `SQLITE_JOURNAL_MODE` | `DELETE` | WAL is unsafe on network storage |
| `ALLOWED_EMAILS` | `sudhir.guleriya@outlook.com` | app-side backstop |
| `SCM_DO_BUILD_DURING_DEPLOYMENT` | `true` | Azure installs `requirements.txt` on deploy |
| Startup command | `gunicorn -w 1 -k uvicorn.workers.UvicornWorker --bind=0.0.0.0:8000 --timeout 600 app.main:app` | one worker; long timeout for WebSockets |

### Code changes

- `app/storage/db.py`: journal mode from `SQLITE_JOURNAL_MODE` (default `WAL`, unchanged locally).
- `app/auth.py` + `app/main.py`: the owner-only middleware above (pure ASGI, covers WebSockets), with tests.
- `requirements.txt`: add `gunicorn`; move test-only packages (`pytest`, `httpx`) to `requirements-dev.txt`
  so the Azure build installs less.
- README: "Deploy to Azure" section.

### Repository files

- `infra/main.bicep`: plan, web app (site config, app settings except the key), log settings, budget.
- `infra/setup.ps1`: idempotent one-time setup, run locally with the owner's Azure + GitHub sign-ins:
  select subscription → register providers → deploy Bicep → create/reuse the sign-in app, set "assignment
  required", assign the owner, turn on Easy Auth → set `OPENROUTER_API_KEY` from `.env` → create/reuse the deploy
  identity, federated credential (`repo:sudhirguleriya/Voice-Agent-English-Tutor:environment:production`) and its
  role on the web app → create the GitHub `production` environment and repo **variables** `AZURE_CLIENT_ID`,
  `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_WEBAPP_NAME` (IDs, not secrets) → print the URL.
- `.github/workflows/deploy.yml`:
  - triggers: push to `main` (ignoring `docs/**` and `*.md`), manual run.
  - `permissions: { contents: read, id-token: write }`; `concurrency` so deploys never overlap.
  - job **test** (ubuntu, Python 3.13): install deps, `pytest -q`.
  - job **deploy** (needs test, environment `production`): package the app (no `data/`, `.env`, `.venv`,
    `tests/`, `docs/`), `azure/login` with OIDC using the repo variables, `azure/webapps-deploy` the zip,
    then a **smoke check**: unauthenticated `GET /` must answer 302/401 to Microsoft sign-in (proves the lock is on).

### One-time copy of the local data (separate step, after the first deploy)

The owner wants their local history in the cloud, copied once, **separately** from setup and deploy.

- `infra/copy-data.ps1`, run by hand once after the first successful deploy (never by the workflow):
  1. Make a clean, self-contained copy of the local `data/voice_coach.db` with SQLite's backup API (folds the
     WAL file in, so nothing is lost) into a temporary file.
  2. Stop the web app (so nothing writes during the copy), upload the copy to `/home/data/voice_coach.db`, start
     the app again.
  3. Check: `/api/sessions` (signed in) lists the same number of sessions as locally.
- It refuses to overwrite a cloud database that already has sessions unless run with `-Force`, so a second run
  can't wipe cloud-only history.
- Only the database is copied. The speaker model downloads itself on first use; the voice cache rebuilds itself.

## Acceptance checks

1. Workflow run on `main`: tests pass, deploy succeeds, smoke check passes.
2. Private/incognito window → redirected to Microsoft sign-in; another Microsoft account → refused (AADSTS50105).
3. Signed in as the owner → app loads, mic works, a Live, Instant and Practice session each work end to end.
4. Data survives a restart and a redeploy.
5. Cost Management for `Voicagent_subscription` shows $0; the budget alert exists.
6. `git grep` finds no key or secret in the repo or workflow.
7. After `copy-data.ps1`, the cloud app shows the same sessions as the laptop.

## Left to the builder

Exact gunicorn timeouts, Bicep API versions, how the zip is assembled, retry/idempotency details in
`setup.ps1`, wording in the README.

## Decisions

- Region: **West US 2**. Central US was the first choice, but this new subscription had a free (F1) quota of 0 there (also East US, East US 2, South/North Central US, Canada Central, North Europe, UK South, Southeast Asia); F1 validated in West US 2, West US 3, West Central US and Central India. *(owner: "a free region, whichever")* The resource group g-voicecoach stays in Central US (it only stores metadata).
- Budget alert: **$1/month**. *(owner: yes)*
- Local data: **copied once, as a separate step after deploy** (`infra/copy-data.ps1`). *(owner)*
- Names: standard Azure type prefixes + workload, no personal names: `rg-voicecoach`, `asp-voicecoach`,
  `app-voicecoach`, `appreg-voicecoach-web`, `appreg-voicecoach-github`, `budget-voicecoach`. *(owner)*
- Calls made by Claude (correct if wrong): Python 3.13; one gunicorn worker; test packages
  moved to `requirements-dev.txt`; sign-in redirect for every unauthenticated request; the `live.com#` handling.
