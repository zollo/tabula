# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Tabula is a social media archiver. Users pick accounts on **X, Bluesky or Reddit** and a scan frequency; Tabula backfills each account's history, keeps scanning for new posts, and lets users browse, search and export (JSON / PDF) the archive. Admins manage users and system settings. It shares its stack and conventions with `zollo/trove` and `zollo/azuregos` (red/black theme instead of theirs).

## Commands

Full stack (Docker; `docker-compose.override.yml` is auto-merged for hot reload):
```bash
make up                      # creates .env from .env.example if missing, then compose up --build
docker compose -f docker-compose.yml up --build   # prod-like, no dev override
```

Backend (`cd backend`):
```bash
pip install ".[dev]"
ruff check .
pytest -q                                        # SQLite; no services needed (no Redis either)
TABULA_TEST_DATABASE_URL=postgresql+asyncpg://tabula:tabula@localhost:5432/tabula pytest -q   # same suite on Postgres
pytest tests/test_tracking.py::test_add_tracking_backfills_history
alembic upgrade head && alembic check            # migrations apply and match the models
python -m app.openapi_export ../docs/openapi.json --mcp-tools ../docs/mcp-tools.json   # or `make openapi`
uvicorn app.main:app --reload
celery -A app.workers.celery_app.celery_app beat --loglevel=info              # scheduler (one)
celery -A app.workers.celery_app.celery_app worker -Q default --loglevel=info   # API scans
celery -A app.workers.celery_app.celery_app worker -Q browser --loglevel=info   # needs ".[browser]"
```

Frontend (`cd frontend`):
```bash
npm install
npm run dev          # Vite on :5173; set VITE_API_BASE_URL=http://localhost:8000
npm run build        # tsc (strict, noUnused*) + vite build
npm test             # vitest
```

## Architecture

**Services:** `backend` (FastAPI, REST at `/api`, MCP at `/mcp`), `beat` (the scheduler, exactly one), `worker` (backend image, Celery on the `default` queue), `browser-worker` (`browser` Dockerfile target / `tabula-browser` image with Playwright + Chromium, Celery on the `browser` queue), `frontend` (React/Vite SPA served by nginx), Postgres, Redis (Celery broker only, no durable data).

**Shared code** comes from the `zollo-platform` package (zollo/platform `python/`, installed from its GitHub release wheel): errors, the DB session (and the per-task Celery engine), model helpers, passwords/JWT/API keys, the bearer-auth dependencies, health routes, the at-rest `SecretBox`, JSON logging with request ids + Prometheus `/metrics` (`install_observability`; the Celery worker and beat log JSON too, via `setup_logging`), the OpenAPI-generated MCP server (`OpenAPIMCP`) and the OpenAPI export CLI. Tabula's modules (`core/errors.py`, `db.py`, `core/security.py`, `api/deps.py`, `mcp_server.py`, `openapi_export.py`) are thin wrappers that keep the old names; fix shared behaviour in zollo/platform and bump the wheel version here.

**Service layer.** `app/services/*` hold all logic and permission checks and raise `core/errors.TabulaError` subclasses; routes (`app/api/routes/*`) stay thin and the platform's error handler maps errors to HTTP. `docs/openapi.json` and `docs/mcp-tools.json` are the published contract (CI fails if stale; `make openapi`).

**Data model.** `SocialAccount` (platform + `external_id`, unique) is **shared**: posts belong to the account, not to a user. `Tracking` is a user's subscription with their `scan_interval_minutes` and `is_paused`. The account's effective `scan_interval_minutes` is the shortest among active trackings (`tracking_service.refresh_schedule`); `None` means nobody is tracking and it isn't scanned. Stopping tracking keeps the archive. `Post` is unique on (account, `external_id`), keeps `raw` (deferred) plus parsed `text`, `kind`, `media` URLs and `metrics`.

**Visibility.** A user sees a social account and its posts only while they track it (`tracking_service.get_account` returns 404 otherwise); admins see everything.

**Roles & approval** (`models/user.py`): `user` and `admin`. `is_active=False` blocks sign-in. `is_enabled` gates tracking: self-registered and Google sign-ups start disabled and can only browse until an admin enables them (`User.can_track`); admin-created users start enabled; admins always can. The last active admin can't be demoted, deactivated or deleted.

**Platforms** (`app/platforms/`): each client implements `resolve(handle) -> ProfileInfo` and `fetch_page(profile, cursor) -> Page` with posts **newest first**; `next_cursor` walks back in time. Bluesky uses the public AppView (no creds). Reddit uses app-only OAuth and lists only ~1,000 items per user. X uses API v2 with a bearer token (paid tier; 3,200 most recent posts). `PlatformError.retryable` (429/5xx/network) decides whether a failure is retried or marks a backfill `failed`. Always build clients with `platforms.get_client(platform, settings_service.platform_credentials(row))` (call it via the module so tests can monkeypatch it).

**Scanning** (`services/scan_service.py`, `workers/tasks.py`): beat runs `schedule_due_work` every `SCHEDULER_TICK_SECONDS`. It claims due accounts with a conditional `UPDATE … WHERE next_scan_at = <seen>` (so a scan is queued once per slot) and re-queues backfills by `backfill_touched_at`: `pending` ones untouched for 5 min, `running` ones for 30 min (claiming bumps it, so each is re-queued once). "Scan now" just sets `next_scan_at` to now (works while paused); the next tick picks it up. `scan` pages from newest until a page contains a known post (max 5 pages). `backfill` resumes from `backfill_cursor`, does `BACKFILL_PAGES_PER_RUN` pages per task, commits after each page (touching `backfill_touched_at`), re-queues itself, and stops at the end of history or `backfill_max_posts`. Each new post is inserted in a savepoint, so a scan and a backfill storing the same post concurrently skip the duplicate instead of failing. The API only queues backfills directly (`workers/dispatch.py`), best-effort: if Redis is down the request still succeeds and the scheduler catches up.

**Browser collection** (`platforms/browser/`, `services/scraper_session_service.py`): `SystemSettings.platform_sources` picks `api`, `browser` (X and Reddit only), `public`, `archive` or `scrapfly` (below) per platform (`settings_service.platform_source`). `scan_service.client_for` builds the matching client; browser clients implement the same `resolve`/`fetch_page` contract, lease a `ScraperSession` (saved Playwright storage state, Fernet-encrypted) through a `Broker`, pace page loads (`browser_page_interval_seconds`, max 300 s so it stays inside the 10-minute lease), call `Broker.start_page` before every load (re-checks the lease is still theirs, takes one page of `browser_daily_page_cap`, renews the lease; raises retryable otherwise), and release with an outcome (`ok`, `rate_limited` → 15 min cooldown, `challenged` → `needs_attention`, `error`). Always `scan_service.close(client)` when done. They never parse HTML: `PlaywrightDriver.collect` captures JSON responses matching a URL fragment while scrolling (X `SearchTimeline`/`UserByScreenName`), `get_json` loads Reddit `.json` URLs. X pages with `max_id:<oldest-1>` search cursors. Leasing re-checks every eligibility condition inside the conditional UPDATE. Browser clients only end a backfill on a recognized empty result (X `instructions`, Reddit `Listing`); errors or unknown shapes are retryable. Queues: `dispatch.queue_for(source)`; the scheduler and backfill re-queue route by the account's platform source, and a scan/backfill delivered to the wrong queue (source switched after queueing) republishes itself to the right one. Switching a platform's source restarts its unfinished backfills from the newest post (API and browser cursors don't mix), and a running backfill stops if the source changes under it. The API has no browser, so adding an account on a browser platform runs `resolve_profile` on the browser worker and waits for the result (`dispatch.resolve_in_browser`, Redis result backend, 120 s timeout). `app/tools/capture_session.py` is a standalone script users run on their own machine. Never add anti-bot evasion (CAPTCHA solving, fingerprint spoofing, proxy rotation) to Tabula's own code: a challenged login is parked for an admin. The one exception (Joe, 2026-12-07) is Scrapfly's Unblocker and residential proxies (below): Scrapfly runs them, and an admin opts in; they stay off by default.

**Public collection** (`platforms/reddit_public.py`, `services/pacer_service.py`): a third source, `public` (Reddit only, `settings_service.PUBLIC_PLATFORMS`), reads Reddit's signed-out `.json` pages with httpx on the `default` queue: no credentials, no browser. Build it via `scan_service.client_for` (→ `platforms.get_public_client`, monkeypatchable). Every request first calls `Pacer.wait`, which claims the next slot in the `request_pacers` row with a conditional UPDATE (`public_request_interval_seconds` apart, shared by all workers and the API) and commits; a slot further than `max_wait` raises `Throttled(retry_at)`, which `scan` turns into `next_scan_at = retry_at` and `backfill` into `pending` (re-queued by the scheduler) rather than an error. Reddit's `x-ratelimit-*` headers, 429s and HTML 403s call `Pacer.hold` to pause everyone. Reddit has 403'd signed-out `.json` since mid-2026, so this source is effectively dead.

**Archive collection** (`platforms/reddit_archive.py`): a fourth source, `archive` (Reddit only, `settings_service.ARCHIVE_PLATFORMS`), reads a user's posts and comments from the Arctic Shift API (`/api/posts/search`, `/api/comments/search` by `author`, `sort=desc`) on the `default` queue, paced by a `Pacer` keyed `reddit-archive` at a fixed `REQUEST_INTERVAL_SECONDS` (2). Records are Reddit's own objects, parsed by `reddit.to_post`; `resolve` takes `author_fullname` (`t2_…`, same id as the API) from the newest post or comment. A page merges both lists newest first and cuts at the newer of the full lists' oldest timestamps; the cursor is that epoch second and the next page reads it inclusively (`before=cursor+1`), so pages neither skip nor overlap (a scan stops at the first known post). No ~1,000-item cap. Every error is retryable; 429s hold the pacer. Build it via `scan_service.client_for` (→ `platforms.get_archive_client`, monkeypatchable).

**Scrapfly collection** (`platforms/scrapfly.py`, `services/scrapfly_budget.py`): a fifth source, `scrapfly` (X only, `settings_service.SCRAPFLY_PLATFORMS`), renders `x.com/<handle>` through the Scrapfly API (`render_js`, `wait_for_selector=xhr:<op>`) on the `default` queue and parses the returned `browser_data.xhr_call` bodies with the browser source's `parse_user`/`parse_timeline`. Signed out only: `fetch_page` returns the latest timeline page with no cursor (any cursor → empty page, so a backfill is one page); a scan whose page overlaps at most one known post sets a "Possible gap" `last_error`, and switching away from `scrapfly` restarts even `complete` backfills. Billed outcomes (no XHR, X errors) aren't retryable, so backfills don't re-render every 30 min. Every request first `CreditBudget.reserve`s its worst-case cost (`scrapfly.estimate_cost`: 1 or 25 for datacenter/residential + 5 render, or `scrapfly_max_request_cost` with the Unblocker) against `scrapfly_monthly_credit_budget` in the `scrapfly_usage` row for the UTC month (conditional UPDATE), then `settle`s to `X-Scrapfly-Api-Cost` (a connect error refunds; other transport errors keep the reservation). A spent budget or account raises `BudgetExhausted` (a `Throttled`), so scans defer and set `last_error`, rechecked every 6 h. Paced by a `Pacer` keyed `scrapfly` (5 s). `scrapfly_unblocker` (`asp` + `cost_budget`) and `scrapfly_residential` are admin opt-ins, off by default (the agreed exception to the no-evasion rule). `GET /api/settings/scrapfly-account` reads Scrapfly's free `/account`. Build it via `scan_service.client_for` (→ `platforms.get_scrapfly_client`, monkeypatchable). Keep live tests minimal: the free plan is 1,000 credits a month.

**System settings** (`models/system_settings.py`, singleton row id=1, created on first read): sign-up on/off (initial value from `ALLOW_REGISTRATION`), enabled platforms, platform sources, browser pacing and the Scrapfly budget/options, min/default scan interval, trackings per user, backfill cap, and platform credentials. Credentials default to env vars; an admin-saved value (Fernet-encrypted with a key derived from `SECRET_KEY`) wins per key; the API only ever reports each key's source (`saved`/`environment`/`unset`), never secret values. Rotating `SECRET_KEY` makes saved credentials unreadable (logged, env used instead).

**Auth:** `Authorization: Bearer` with a session JWT (`/api/auth/login`, stored in localStorage by the SPA) or a personal **API key** (`models/api_key.py`, `services/api_key_service.py`, `/api/api-keys`: `tabula_` + random, SHA-256 at rest, shown once, 25 per user); `user_service.resolve_token` accepts both. Routes a key must not reach (key management, `update_me`, Google link/unlink) use `deps.get_session_user`. **Google sign-in** (`services/google_auth.py`, on only when `GOOGLE_CLIENT_ID`/`_SECRET` are set) is a stateless OIDC code flow with PKCE: `POST /api/auth/google/authorize` returns Google's URL plus a signed `state` JWT and the verifier, the SPA keeps them in sessionStorage, Google redirects to the SPA route `/auth/google/callback`, which posts the code to `google_login` or `google_link`. Accounts match on `users.google_sub` only, never by email; Google-only users have `hashed_password = NULL`. A bootstrap admin is created on startup from `BOOTSTRAP_ADMIN_*`.

**MCP** (`app/mcp_server.py`, mounted at `/mcp`, streamable HTTP, stateless JSON): tools are **generated from `app.openapi()`** by `zollo_platform.mcp`, one per `operationId`, and a call runs the real route in-process with the caller's bearer, so a new route is a new tool; give it an `operation_id` and a docstring (the tool description). Anything that shouldn't be a tool goes in `EXCLUDED` with a reason (sign-in flows, API keys, `update_me`, file export, user management, system settings, browser sessions). Auth is checked up front (401 + `WWW-Authenticate`); `?key=` is accepted for URL-only clients (nginx logs `/mcp` without the query). `docs/mcp-tools.json` is the published tool list (`tests/test_mcp.py` fails if stale). The SPA's setup page is `pages/Integrations.tsx` at `/integrations`, linked from Account (snippets in `lib/mcp.ts`).

**Exports** (`core/export.py`): `GET /api/accounts/{id}/export?format=json|pdf` with the same filters as `list_posts`. PDF via fpdf2 with DejaVu from `fonts-dejavu-core` (characters outside the BMP, i.e. emoji, are dropped), falling back to Latin-1 Helvetica.

**Enums** are stored as VARCHAR (`models/base.str_enum`, `native_enum=False`), so adding a platform or post kind needs no migration, just the enum and the frontend's `lib/format.ts` labels.

**Frontend ↔ API is same-origin:** the SPA calls relative `/api`; nginx proxies `/api`, `/mcp` (unbuffered), `/docs`, `/redoc`, `/openapi.json` to `backend:8000` via Docker's resolver so nginx boots even when the backend is down. In k8s the ingress routes those paths instead. Mobile-first CSS: a bottom tab bar under 760px, 44px touch targets, 16px inputs. Theme tokens live at the top of `index.css` (red `--primary`, `--brand-gradient` from the logo for buttons/active nav/wordmark, black top bar in both modes). The logo (faceted eye with a speech-bubble iris, Navi's visual language in red/black) and every favicon/app-icon size plus `site.webmanifest` are generated by `scripts/make_icons.py` (Pillow); edit the script and re-run it rather than editing the PNGs. `components/Logo.tsx` renders it in the app.

**Build info:** `APP_VERSION`/`GIT_COMMIT`/`BUILD_TIME` build-args are baked into both images (backend `TABULA_*` env, frontend `VITE_*`), surfaced by `GET /api/build-info` and the About page. Keep these ARGs late in the Dockerfiles.

## Gotchas

- **Tests** run the real app on SQLite with `NullPool` (`DB_NULL_POOL`). They never touch Redis, a browser or a real platform: the `queued` fixture captures `dispatch.enqueue_backfill` (`("backfill@browser", id)` for the browser queue), `fake_platform` replaces `platforms.get_client` with a `FakeClient`, and `tests/test_browser.py` drives browser clients with a `FakeDriver` replaying captured JSON. Worker logic is tested by calling `scan_service` directly.
- **Celery tasks** run each invocation in a fresh `asyncio.run`; use `db.create_worker_engine()` (NullPool, disposed per run), never the shared engine.
- SQLite returns naive datetimes; compare through `tracking_service._aware` or keep comparisons in SQL.
- Relationships use `lazy="raise"` except `Tracking.social_account` and `ApiKey.user` (`selectin`): load what you need explicitly in async code.
- After `commit()`, `await db.refresh(obj)` before returning ORM rows: `updated_at` is server-side.
- Don't annotate 204 routes with `-> None`; return `Response(status_code=204)`.
- bcrypt ≥ 5 raises on passwords > 72 bytes; `zollo_platform.security` truncates explicitly.
- SQLAlchemy relationship forward refs stay quoted with `TYPE_CHECKING` imports; ruff `UP037` is intentionally ignored.
- **TypeScript:** import `type FormEvent` / `type ReactNode` from `react`; don't use the `React.*` namespace.
- **Healthchecks:** the worker reuses the backend image, so any compose that runs it must override the HTTP healthcheck (`celery inspect ping`). Frontend checks must hit `127.0.0.1`, not `localhost`.
- Run exactly **one** `beat`. Workers (`-Q default`) and browser workers (`-Q browser`) scale freely; browser throughput is bounded by saved logins × pacing.
- Playwright is only in the `browser` image (`pip install ".[browser]"`); import it lazily (see `driver.py`). Locally, point `TABULA_CHROMIUM_PATH` at a Chromium binary if `playwright install` isn't possible.

## CI, releases & conventions

`.github/workflows/ci.yml` is assembled from the zollo/platform reusable workflows (`@main`): backend (`python-ci`: ruff, pytest on SQLite, the `docs/` drift check, pip-audit, plus a Postgres job with migrations + `alembic check` + pytest), frontend (`frontend-ci`: build, vitest, npm audit), smoke (`compose-smoke`: the base compose boots the whole stack; tabula's checks cover health, the nginx proxy, SPA fallback, `/openapi.json`, that `/api/trackings` and `/mcp` need auth, that both workers answer a ping, that the browser worker can start Chromium, and that beat runs), chart-lint and security (gitleaks, CodeQL; a release needs it green). Audits are advisory for now. **Only on push to `main`:** `version` (`release`) computes the next semver and creates a GitHub release; `api-spec` (tabula's own job) attaches the versioned OpenAPI spec and MCP tool list; `images` builds `ghcr.io/zollo/tabula-backend`/`-browser`/`-frontend` (Dockerfile targets `prod`/`browser`), scans them with Grype, signs them with cosign, attests provenance and attaches SBOMs, then tags `latest`/`X.Y.Z`/`X.Y` (`sha-<short>` first); `chart` (`chart-publish`) publishes the Helm chart. Change shared CI behaviour in zollo/platform, not here.

The repo is **squash-merge only**, with the squash commit title = PR title. The PR title must be a Conventional Commit (enforced by `.github/workflows/pr-title.yml`): `feat:` → minor, `fix:`/other types → patch, `!` or a `BREAKING CHANGE` footer → major. See `CONTRIBUTING.md`.

## Deployments

- `docker-compose.yml` (+ dev override) — local/dev; builds images from source.
- `charts/tabula/` — Helm chart, published by CI to `oci://ghcr.io/zollo/charts/tabula` (version = release). Names, labels, Services, PodDisruptionBudgets, the optional `metrics.serviceMonitor` and the Celery Deployments (`zollo-app.worker`: worker, browser worker, and beat as a Recreate singleton) come from the `zollo-app` library chart (zollo/platform `charts/zollo-app`); the Postgres pod uses `stablePodLabels`, so a release doesn't restart the database. Run `helm dependency build charts/tabula` before `helm lint` or `helm template`. The backend runs `alembic upgrade head` in an init container and scales horizontally; so do the workers (`worker.replicas`, `browserWorker.replicas` or `browserWorker.keda`, which then owns the replica count). `beat` stays at 1 replica.
- Project docs also live in Notion (Joe's preference); keep this file and the README as the in-repo reference.

<!-- zollo-platform:begin (managed by zollo/platform tools/bootstrap; edit there) -->
## Zollo Platform

This repo is one of the Zollo Platform apps; shared patterns, workflows and Claude skills live in
[zollo/platform](https://github.com/zollo/platform). Long-form docs are in Notion (Homelab →
Zollo Platform). Write new code in Python unless this repo is already another language.

- **Before opening a PR, run the `zollo-pr-ready` skill**: repo checks → two-axis code review
  (`mattpocock-skills:code-review`, standards + spec, against `origin/main`) plus the built-in
  bug-focused `/code-review` → fix every reasonable finding and re-commit until clean → open the
  PR with a "Review" section listing what was fixed or skipped. Copilot review is not used.
- The `claude-review` check re-runs the review on every PR and posts one comment; address its
  reasonable findings the same way.
- PR titles are Conventional Commits (squash merge; the title drives the release version).
- Dependency updates come from Renovate (`renovate.json` extends the platform preset).
- Files marked "Managed by zollo/platform tools/bootstrap" are regenerated by that script; change
  them in zollo/platform.

## Agent skills

### Issue tracker

GitHub Issues for this repo, through `gh`. See `docs/agents/issue-tracker.md`.

### Triage labels

The five default roles (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`,
`wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root, created when needed. See
`docs/agents/domain.md`.
<!-- zollo-platform:end -->
