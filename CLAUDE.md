# CLAUDE.md

ucc (UniFi Control Center): a FastAPI + htmx web app that watches UniFi firmware and application
updates across many consoles and sites. A **Fabric** is one UniFi Site Manager API key; ucc syncs its
consoles, sites and devices, rates every release a pending update leads to with AI (1–5) and turns
that into GO or STOP (`app/releases/`). It never runs updates, as Site Manager has no endpoint for it.

Python 3.15, SQLAlchemy 2.1 async, PostgreSQL, Celery + Redis, Jinja2 + htmx 4, Docker Compose only.
Forked from debcontrol: auth, RBAC, audit, AI providers, scheduling, notifications, i18n and Docker
come from there.

## Standing rules from the maintainer

- **Security, speed and efficiency come first**, in that order.
- **Merge a PR only after the maintainer has reviewed it**, unless they say otherwise for that PR. Open it, get CI green, answer
  comments, then stop and wait.
- **Use the skills available** (code review, security review, docs, design) for the work they cover.
- **Latest stable versions only.** Close a Dependabot PR that proposes an alpha, beta or rc, with a
  one-line comment saying why.
- **Ask when something is unclear** instead of guessing.
- **Pushing the wiki needs no approval.** The maintainer allows `git push` of the wiki from their own
  PC once the version it describes is released.

## Read first

The [wiki](https://github.com/sparkycz1/ucc/wiki) is the source of truth. Read the page before changing
what it describes:

- [Development](https://github.com/sparkycz1/ucc/wiki/Development): recipes for a route, permission,
  scheduled action, task, setting, audit entry. Follow the recipe.
- [Architecture](https://github.com/sparkycz1/ucc/wiki/Architecture): structure and security model.
- [UniFi Integration](https://github.com/sparkycz1/ucc/wiki/UniFi-Integration): anything touching Site
  Manager, release assessment or GO/STOP.
- [Authentication & RBAC](https://github.com/sparkycz1/ucc/wiki/Authentication-RBAC),
  [Audit Log](https://github.com/sparkycz1/ucc/wiki/Audit-Log),
  [Notifications](https://github.com/sparkycz1/ucc/wiki/Notifications).

## Commands

```bash
uv sync
uv run pytest -n auto                      # no Postgres, Redis or Celery needed
uv run pytest tests/test_x.py::test_name
uv run ruff check .
uv run mypy app alembic tests
uv run alembic revision --autogenerate -m "..."   # then READ the generated file
uv run --group e2e pytest e2e              # every page in a real browser
uv run --group e2e python -m e2e.screenshots      # docs/screenshots/
```

**Gate before a commit**, all clean: `ruff check .`, `mypy app alembic tests`, `pytest -n auto`,
`alembic heads` (exactly one). The app itself runs only in Docker.

**One PR per change, based on `main`.** A PR stacked on another one's branch lands there, and its
release goes missing.

**Every round bumps the version**: `APP_VERSION` in `app/core/version.py` and `version` in
`pyproject.toml` (patch for a fix, minor for a feature, major only when asked), then `uv lock`, all
in one commit. Without `uv lock` the Docker build fails for everyone.

## What the code does not tell you

- **No REST API, on purpose.** No `/api/` routes, tokens or JSON side doors. If something needs
  machine-to-machine access, ask the maintainer.
- **Fabric scope is the visibility boundary.** Whatever lists or resolves a Fabric, or something synced
  under one, goes through `app.services.access_scope`, web and AI tools alike. Out of scope is 404.
- **Site Manager only through `app/unifi/client.py`.** It allows 100 requests a minute per console, so
  fan out as one Celery task per target.
- **One action, one code path**: a button and a scheduled task call the same function.
- **Celery**: the work is `async def _do_thing`, wrapped by a one-line task; tests call the coroutine.
  Open sessions as `db_session.AsyncSessionLocal()` through the module, because workers fork and an
  imported name keeps the parent's pool. A task name never changes.
- **WebSockets skip the auth middleware.** `live_ws.py` checks session, password change, second factor,
  permission and scope itself before `accept()`.
- **Live updates carry only `{"kind": ...}`**; the page then runs its own checked fetch.
- **CSP forbids inline scripts and styles and any CDN.** Link assets with `static_url(...)`. A violation is
  silent on the server, so check in a browser (`e2e`).
- **CSS** uses `--color-*` variables; both themes come from them.
- **Outgoing HTTP** is `httpx2`, never plain `httpx`. Its logger stays silenced: URLs hold secrets.
- **A page over many devices** has a budget in `tests/test_page_budgets.py`.
- **A new model** is imported in `app/db/models/__init__.py` and `alembic/env.py`, or autogenerate misses it.

## Checklist for every change

1. **Wiki**: its own repository (`https://github.com/sparkycz1/ucc.wiki.git`, checked out next to this one
   as `../ucc.wiki`). Short sentences and tables. Link pages without `.md`, repo files with a full
   `blob/main` URL. Retake a screenshot when its page changed.
2. **Translations**: every text through `t()`, with the key in every `app/i18n/locales/*.json`. Counts pass
   `count=` and have `.one` / `.few` / `.other`. Errors from forms and jobs are English where they arise
   and translated through `message.*`. Czech uses *vykání*.
3. **Upgrade safety**: real installations update in place. A new column is nullable or has a server
   default; a renamed route, permission, setting or task keeps working. New defaults that affect existing
   installations are named in the release notes.
4. **Security**: CSRF and the exact `Permission` on every change, secrets through `encrypt_secret` or
   hashed.
5. **Audit**: `app.audit.log_event(...)` once, after the commit, for each action by a person or schedule and
   each refusal; periodic sweeps stay out.
6. **Size**: the defaults fit 50 devices in 4 GB. Something that needs more memory changes the limits in
   `docker-compose.yml`, `.env.example` and the wiki's Host Requirements together.

A push to `main` that changes `app/core/version.py` is tagged and released by `release.yml`, with the
commit messages as release notes. So the version commit has a subject users understand and a body
listing **everything** that changed under short headings: features, changed behavior, moved pages,
fixes, API, migrations, upgrade notes. Keep that body in a squash merge, and check that the workflow
went green. A missed version: Actions → Release → Run workflow.

- **Pins**: Docker images by tag *and* digest, Actions by commit SHA with `# vX.Y.Z`. Vendored JS/CSS is
  copied verbatim from the npm tarball after checking `dist.integrity`.
- **CodeQL blocks a PR.** Usual catches: a regex with a nested quantifier, logging something named like a
  secret, an empty `except`. Fix the code instead of dismissing the alert.
