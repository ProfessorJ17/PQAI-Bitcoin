# PQ-Bitcoin — Next Update Plan

_Date: 2026-12-06_

## Just shipped (this session)

- **Portal nav**: reverted YouTube-style sidebar to a sticky top navbar with
  inline tabs (Dashboard / Wallet / Mining / Marketplace / Transactions /
  Explorer), shown after sign-in. Floating rounded navbar with gradient
  underline accent.
- **CSS repair**: restored the full design system that was dropped in the
  visual overhaul — buttons (`.btn-green/.btn-purple/.btn-ghost` with gradient
  hover rings), cards (rounded `--radius`), KPIs, hero, ticker, `.grad-text`.
- **CORS fix (critical)**: `flask_cors` does **not** accept a callable for
  `origins` — the `origin_validator` function threw `TypeError` on every
  request and 500'd the entire API. Replaced with a compiled regex covering
  `professorj17.github.io`, `localhost:*`, `127.0.0.1:*`, and
  `PQBIT_CORS_ORIGINS` env entries.
- **Ops**: killed a stuck `pqbit_backup.py` process that was holding the
  SQLite lock and blocking node startup; restarted `pqbit_app.py` on :5000.

## Verified working (local :5000)

- `GET /api/pqbit/health` → 200 (height 848, epoch ~291k, role primary)
- `chain/stats`, `chain/blocks`, `chain/tip`, `epochs/current`, `mempool` → 200
- `market/rate`, `market/price`, `market/stats`, `market/listings`, `rhd/info` → 200
- `mining/stats`, `mining/share` endpoint live; `compat/chain/transactions` → 200
- Auth-gated routes (`/wallet/me`, `/compat/transactions`) correctly 401 without token
- CORS: preflight + simple requests return correct `Access-Control-Allow-Origin`
  for `https://professorj17.github.io` and `http://localhost:*`

## Next update — priorities

### 1. Deploy the CORS fix to production (URGENT)
- `https://pqb.caimeo-ai.online` was unreachable from this machine during
  testing — verify whether the prod node is down or just unreachable.
- The live site is still running the broken callable-CORS code → every API
  call 500s. Redeploy `pqbit_app.py` (or the whole `pqbit/` package) to prod.
- If prod runs under gunicorn (`gunicorn_config.py` exists), restart the
  service after deploy.

### 2. GitHub Pages portal
- `portal.html` is served from `professorj17.github.io/PQAI-Bitcoin` — push is
  done; verify the live page picks up the new navbar (hard-refresh / purge
  CDN cache if needed).
- Confirm `API_ORIGIN` default still resolves to `https://pqb.caimeo-ai.online`
  and CORS regex covers the Pages origin (it does).

### 3. Wallet / mining / marketplace E2E
- Sign in with Google on the live portal; verify:
  - Wallet: create/restore wizard, balance, send PQB, KEM key gen, backup export
  - Mining: `/mining/share` submit path, stats refresh
  - Marketplace: listings load, buy/sell flows, RHD redeem
- These need a real Firebase ID token — manual browser test recommended.

### 4. Hardening / tech debt
- `pqbit_backup.py` hung indefinitely on the S3/R2 upload (no timeout) and held
  the DB lock — add `timeout=` to boto3 client and/or run backups via scheduler.
- Consider adding `PQBIT_CORS_ORIGINS` to `pqbit_node.env.example` docs.
- The stray `NUL` file (from `curl -o NUL` in Git Bash) was removed — avoid
  `-o NUL` on Windows; use `-o /dev/null`.
- `.git/index.lock` collisions happened twice (IDE git + CLI) — ensure only one
  git client operates on the repo at a time.

### 5. Nice-to-haves
- Navbar: consider collapsing tabs into a hamburger menu under ~760px.
- Add a visible node-status pill (`.node-pill` CSS exists but is unused) in the
  topnav showing online/settling state from `/health`.
