# Azure Deploy (free tier, owner-only) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deploy Voice Coach to a free Azure Web App in `Voicagent_subscription`, usable only by
sudhir.guleriya@outlook.com, deployed by GitHub Actions on every push to `main`.

**Architecture:** A one-time PowerShell setup script plus a Bicep file create the Azure resources, the
Microsoft sign-in lock (Easy Auth with "assignment required") and a secret-less OIDC trust for GitHub. The
workflow only tests and deploys code. Two small app changes make it cloud-safe: an owner-only middleware
backstop and a configurable SQLite journal mode. Local data is copied once by a separate script.

**Tech Stack:** FastAPI + gunicorn/uvicorn worker, SQLite (SQLAlchemy), Azure App Service Linux F1 (Python 3.13),
Bicep, Azure CLI, GitHub CLI, GitHub Actions (`azure/login@v2` OIDC, `azure/webapps-deploy@v3`), pytest.

**Spec:** `docs/superpowers/specs/2026-11-29-azure-deploy-design.md`

## Global Constraints

- Subscription `Voicagent_subscription` (`1ed4c94a-d658-422a-ac4e-5859fd1d023c`), tenant `81359c12-41a9-43a1-a537-26bde505a754`, region `centralus`.
- Names exactly: `rg-voicecoach`, `asp-voicecoach`, `app-voicecoach`, `appreg-voicecoach-web`, `appreg-voicecoach-github`, `budget-voicecoach`. No personal names.
- Plan **F1** (Free) Linux only; runtime `PYTHON|3.13`; HTTPS only; TLS ≥ 1.2; FTP off; WebSockets on; Always On off (F1).
- Owner: `sudhir.guleriya@outlook.com`; the only assigned user; also the budget alert recipient.
- Budget `$1`/month, alerts at 50 % and 100 % actual.
- Repo is **public**: no secret in git or GitHub; GitHub holds only repo variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_WEBAPP_NAME`.
- Federated credential subject exactly `repo:sudhirguleriya/Voice-Agent-English-Tutor:environment:production`; deploy role **Website Contributor** scoped to `app-voicecoach` only.
- App settings: `DATA_DIR=/home/data`, `SQLITE_JOURNAL_MODE=DELETE`, `ALLOWED_EMAILS=sudhir.guleriya@outlook.com`, `SCM_DO_BUILD_DURING_DEPLOYMENT=true`, `OPENROUTER_API_KEY` (from local `.env`, set by the script only).
- Startup command: `gunicorn -w 1 -k uvicorn.workers.UvicornWorker --bind=0.0.0.0:8000 --timeout 600 app.main:app`.
- Local behaviour unchanged when `ALLOWED_EMAILS` and `SQLITE_JOURNAL_MODE` are unset.

## Review Focus

1. Personal-account sign-in names arrive as `live.com#Sudhir.Guleriya@Outlook.com` → must be allowed (Task 2 test `test_allows_live_prefix_and_case`).
2. A WebSocket upgrade with no or a wrong principal on Azure → must be refused, not just HTTP (Task 2 test `test_websocket_refused_without_owner`).
3. A typo in `SQLITE_JOURNAL_MODE` (e.g. `delete ` or `wal2`) → must not crash the app or silently use WAL on Azure: normalise case/whitespace, unknown values fall back to `DELETE` with a warning (Task 1 test `test_journal_mode_normalised_and_unknown_falls_back`).
4. Running `copy-data.ps1` a second time → must not wipe cloud-only sessions without `-Force` (Task 6 step "Verify refusal").
5. A docs-only push → must not redeploy (Task 3 `paths-ignore`, verified in Task 5).

---

### Task 1: Configurable SQLite journal mode

**Files:**
- Modify: `app/storage/db.py` (the `_sqlite_pragmas` listener)
- Test: `tests/test_storage.py` (create)

**Interfaces:**
- Produces: `journal_mode() -> str` in `app/storage/db.py`, returning one of `WAL|DELETE|TRUNCATE|PERSIST|MEMORY|OFF`, read from env `SQLITE_JOURNAL_MODE` (default `WAL`).

- [ ] **Step 1: Write the failing tests**

```python
def test_journal_mode_default_is_wal(monkeypatch):
    monkeypatch.delenv("SQLITE_JOURNAL_MODE", raising=False)
    assert db.journal_mode() == "WAL"

def test_journal_mode_normalised_and_unknown_falls_back(monkeypatch):
    monkeypatch.setenv("SQLITE_JOURNAL_MODE", " delete ")
    assert db.journal_mode() == "DELETE"
    monkeypatch.setenv("SQLITE_JOURNAL_MODE", "wal2")
    assert db.journal_mode() == "DELETE"

def test_database_uses_configured_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("SQLITE_JOURNAL_MODE", "DELETE")
    engine = db.init_db(tmp_path / "j.db")
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA journal_mode").scalar().upper() == "DELETE"
```

- [ ] **Step 2: Run** `python -m pytest -q tests/test_storage.py` → Expected: FAIL (`journal_mode` not defined).
- [ ] **Step 3: Implement** `journal_mode()` and use it in the connect listener (`PRAGMA journal_mode=<mode>`). Unknown values log a warning and return `DELETE` (safe on network storage).
- [ ] **Step 4: Run** `python -m pytest -q` → Expected: all pass (31 + 3).
- [ ] **Step 5: Commit** `git commit -m "Make SQLite journal mode configurable (DELETE on Azure)"`

### Task 2: Owner-only middleware backstop

**Files:**
- Create: `app/auth.py`
- Modify: `app/main.py` (add the middleware right after `app = FastAPI(...)`)
- Test: `tests/test_auth.py` (create)

**Interfaces:**
- Produces: `allowed_emails() -> set[str]` (lower-case, from comma-separated env `ALLOWED_EMAILS`; empty set = off);
  `principal_allowed(name: str | None, allowed: set[str]) -> bool` (strips a leading `live.com#`, case-insensitive);
  class `OwnerOnlyMiddleware` (pure ASGI: `__init__(self, app)`, `async __call__(self, scope, receive, send)`),
  reads header `x-ms-client-principal-name`; HTTP → 403 JSON `{"detail": "Not allowed"}`; WebSocket → close code 1008 before accept.

- [ ] **Step 1: Write the failing tests**

```python
def test_off_when_no_allowlist(monkeypatch):            # local use unchanged
    monkeypatch.delenv("ALLOWED_EMAILS", raising=False)
    assert TestClient(make_app()).get("/api/health").status_code == 200

def test_allows_live_prefix_and_case():
    assert principal_allowed("live.com#Sudhir.Guleriya@Outlook.com", {"sudhir.guleriya@outlook.com"})
    assert not principal_allowed("someone@outlook.com", {"sudhir.guleriya@outlook.com"})
    assert not principal_allowed(None, {"sudhir.guleriya@outlook.com"})

def test_http_refused_without_owner(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "sudhir.guleriya@outlook.com")
    c = TestClient(make_app())
    assert c.get("/api/health").status_code == 403
    assert c.get("/api/health", headers={"X-MS-CLIENT-PRINCIPAL-NAME": "other@x.com"}).status_code == 403
    assert c.get("/api/health", headers={"X-MS-CLIENT-PRINCIPAL-NAME": "sudhir.guleriya@outlook.com"}).status_code == 200

def test_websocket_refused_without_owner(monkeypatch):
    monkeypatch.setenv("ALLOWED_EMAILS", "sudhir.guleriya@outlook.com")
    with pytest.raises(WebSocketDisconnect) as e:
        with TestClient(make_app()).websocket_connect("/ws/instant"):
            pass
    assert e.value.code == 1008
```

`make_app()` is a test helper wrapping `app.main.app` in `OwnerOnlyMiddleware` so the env is read per test
(the middleware reads `allowed_emails()` on each request).

- [ ] **Step 2: Run** `python -m pytest -q tests/test_auth.py` → Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `app/auth.py` with the interfaces above; register with `app.add_middleware(OwnerOnlyMiddleware)` in `app/main.py`.
- [ ] **Step 4: Run** `python -m pytest -q` → Expected: all pass.
- [ ] **Step 5: Commit** `git commit -m "Add owner-only middleware backstop for Azure"`

### Task 3: Deploy workflow and requirements split

**Files:**
- Create: `.github/workflows/deploy.yml`, `requirements-dev.txt`
- Modify: `requirements.txt` (add `gunicorn>=22`; remove `pytest`, `httpx`)

**Interfaces:**
- Consumes: repo variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID`, `AZURE_WEBAPP_NAME` (created in Task 4); GitHub environment `production`.

- [ ] **Step 1: Split requirements:** `requirements-dev.txt` = `-r requirements.txt` + `pytest>=8.0` + `httpx>=0.27`.
- [ ] **Step 2: Write `deploy.yml`:** `on: push: branches [main], paths-ignore ['docs/**', '**/*.md']` + `workflow_dispatch`; `permissions: {contents: read, id-token: write}`; `concurrency: {group: deploy-prod, cancel-in-progress: false}`.
  Job `test` (ubuntu-latest, `actions/setup-python@v5` 3.13, pip cache): `pip install -r requirements-dev.txt`, `python -m pytest -q`.
  Job `deploy` (`needs: test`, `environment: production`): checkout → zip with `git archive --format=zip -o app.zip HEAD -- app frontend requirements.txt` (only what runs; `data/`, `.env`, `tests/`, `docs/` excluded by construction) → `azure/login@v2` (client-id/tenant-id/subscription-id from `vars.*`) → `azure/webapps-deploy@v3` (`app-name: ${{ vars.AZURE_WEBAPP_NAME }}`, `package: app.zip`) → smoke check step: `curl -s -o /dev/null -w '%{http_code}' https://${{ vars.AZURE_WEBAPP_NAME }}.azurewebsites.net/` must be `302` or `401` (retry 10× with 15 s sleeps for the cold start).
- [ ] **Step 3: Verify locally:** `python -m pip install -r requirements-dev.txt` then `python -m pytest -q` → all pass; `python -c "import gunicorn"` → no error; `git archive ... | unzip -l` lists only `app/`, `frontend/`, `requirements.txt`.
- [ ] **Step 4: Commit** `git commit -m "Add GitHub Actions deploy workflow; split dev requirements"` (no push yet; the workflow needs Task 4's variables).

### Task 4: Azure infrastructure (Bicep + one-time setup script)

**Files:**
- Create: `infra/main.bicep`, `infra/setup.ps1`
- Modify: `README.md` (section "Deploy to Azure (free tier, owner-only)")

**Interfaces:**
- Produces (Azure): the resources in Global Constraints; Easy Auth v2 on `app-voicecoach` (Microsoft provider, client id of `appreg-voicecoach-web`, `unauthenticatedClientAction: RedirectToLoginPage`, token store on, issuer `https://login.microsoftonline.com/<tenant>/v2.0`).
- Produces (GitHub): environment `production`; repo variables listed in Global Constraints.

- [ ] **Step 1: Write `infra/main.bicep`** (resource-group scope, params `location='centralus'`, `appName='app-voicecoach'`, `planName='asp-voicecoach'`, `ownerEmail`): plan `F1` Linux (`kind: linux`, `reserved: true`); site with `linuxFxVersion: 'PYTHON|3.13'`, `appCommandLine` = the startup command, `webSocketsEnabled: true`, `httpsOnly: true`, `minTlsVersion: '1.2'`, `ftpsState: 'Disabled'`, `alwaysOn: false`, app settings except `OPENROUTER_API_KEY`; `config/logs` with file-system application logging (retention 3 days, 35 MB). Output `defaultHostName`.
- [ ] **Step 2: Verify** `az bicep build --file infra/main.bicep` → no errors.
- [ ] **Step 3: Write `infra/setup.ps1`** (idempotent: every step "get or create"): `az account set` → register `Microsoft.Web`, `Microsoft.Consumption` → create `rg-voicecoach` → `az deployment group create` with the Bicep → sign-in app `appreg-voicecoach-web` (redirect URI `https://app-voicecoach.azurewebsites.net/.auth/login/aad/callback`, ID tokens on) + its service principal with `appRoleAssignmentRequired=true` + assign the owner (default access role) → `az webapp auth microsoft update` / `az webapp auth update --enabled true --action RedirectToLoginPage` → set `OPENROUTER_API_KEY` read from `.env` (never echoed) → deploy identity `appreg-voicecoach-github` + federated credential (subject from Global Constraints, audience `api://AzureADTokenExchange`) + role assignment → `gh api` create environment `production` + `gh variable set` ×4 → budget `budget-voicecoach` via `az consumption budget create` (or `az rest` if unavailable) → print the URL.
- [ ] **Step 4: Run it** `pwsh -File infra/setup.ps1` (or Windows PowerShell) → Expected: ends printing `https://app-voicecoach.azurewebsites.net`; re-running changes nothing and still succeeds.
- [ ] **Step 5: Verify Azure state:** `az webapp show -g rg-voicecoach -n app-voicecoach --query "{sku:...,state:state,httpsOnly:httpsOnly}"` → F1, Running, true; `az webapp auth show` → enabled, redirect to login; `gh variable list` → 4 variables, `gh secret list` → none.
- [ ] **Step 6: Commit** `git commit -m "Add Azure infrastructure (Bicep) and one-time setup script"`

### Task 5: First deploy and acceptance checks

**Files:** none new (fixes only if a check fails).

- [ ] **Step 1: Push `main`** (owner's go-ahead) → workflow runs: `gh run watch` → test ✓, deploy ✓, smoke check ✓ (302/401).
- [ ] **Step 2: Lock check:** `curl -sI https://app-voicecoach.azurewebsites.net/` → `302` with `Location` on `login.microsoftonline.com`; `/api/health` the same (no JSON leaks).
- [ ] **Step 3: Owner check (owner in a browser):** sign in → app loads; mic prompt appears; one Live, one Instant, one Practice session work; refresh after a restart (`az webapp restart`) and the sessions are still there.
- [ ] **Step 4: Other-account check (owner):** private window + another Microsoft account → refused (AADSTS50105).
- [ ] **Step 5: Cost + secrets check:** Cost Management for the subscription shows $0 and `budget-voicecoach`; `git grep -nE "sk-or-v1-[0-9a-f]{20}"` → nothing.
- [ ] **Step 6: Docs-only push check:** push a README-only change → no workflow run starts.

### Task 6: One-time copy of local data (separate step)

**Files:**
- Create: `infra/copy-data.ps1`
- Modify: `README.md` (one paragraph under the deploy section)

- [ ] **Step 1: Write `infra/copy-data.ps1`** (params `-Force` switch): make a clean copy of `data/voice_coach.db` with Python's `sqlite3` backup API into a temp file → ask the cloud for its session count (`az webapp ssh` is unavailable on F1, so use `az rest` to the Kudu VFS API `GET /api/vfs/data/voice_coach.db` existence + size, and treat an existing file larger than the empty-schema size as "has data") → refuse unless `-Force` → `az webapp stop` → upload with `az webapp deploy --type static --src-path <copy> --target-path /home/data/voice_coach.db` → `az webapp start`.
- [ ] **Step 2: Verify refusal** (Review Focus 4): run once (copies), then run again → Expected: "Cloud database already has data; use -Force to overwrite" and no upload.
- [ ] **Step 3: Owner check:** the cloud Sessions page lists the same sessions as the local app.
- [ ] **Step 4: Commit** `git commit -m "Add one-time local data copy script"`; push (docs/infra-only change → no redeploy).

---

## Self-review notes

- Spec coverage: resources/settings (Task 4), access control layers 1–2 (Task 4) and 3 (Task 2), SQLite mode (Task 1), requirements/gunicorn and workflow (Task 3), acceptance checks 1–6 (Task 5), data copy and check 7 (Task 6), README (Tasks 4, 6).
- Owner steps that need a person: browser sign-in and the other-account test (Task 5 steps 3–4) and the go-ahead to push (Task 5 step 1).
