# Roadmap

bank-explorer grows from a command-line sync tool into a small self-hosted
web application with three parts:

- **View** the operations stored locally.
- **Set up** bank access and the recurring sync from a web interface.
- **Ingest** PDF bank statements, for history the API no longer serves
  (some banks only expose 90 days to a year).

Principles that apply to every step:

- Read-only towards banks. No payment, ever.
- Local first: no request to any third party other than the Enable Banking
  API. Front-end assets (HTMX, CSS) are vendored, no CDN.
- No secret and no real data in this repository. Development and tests run on
  fictitious data only (demo dataset, synthetic statements).
- Account numbers are never stored in full; accounts are identified by alias.
- The web app reads the database only (read-only connection) and never
  `state.json`, which holds API session identifiers. The sync mirrors the
  non-secret account metadata into the `accounts` table for it. Single exception:
  the setup pages (step 4), off unless the app is started with `--setup`.

## Stack

| Concern | Choice | Why |
|---|---|---|
| Language | Python 3.12, managed with `uv` | existing client and tests; best PDF tooling |
| Web | FastAPI + Jinja templates + HTMX (optional extra `web`) | server-rendered, no front-end build, one language; the sync-only install stays minimal |
| Storage | SQLite with schema migrations | enough for one household; easy to back up |
| Scheduling | in-app scheduler (APScheduler) | the app owns its jobs, same on a laptop or a home server |
| PDF parsing | `pdfplumber`, one parser module per bank | text-based statements, no OCR expected |
| Packaging | Docker image + `docker-compose.yml` (later) | self-hosting in the style of Immich |

A richer front-end (React/Svelte) can come later if dashboards need it.

## Step 0 — Stopgap daily sync

Run `bank-explorer sync` every evening with the OS scheduler (`launchd` on
macOS, cron/systemd elsewhere) until step 5 replaces it. Some banks keep only
a year of history: every week without sync is history lost.

- `contrib/launchd/` example plist with placeholder paths.
- Output to a log file: counts and errors only (the sync already prints
  nothing else). The Mac must be awake at the scheduled time; launchd does not
  inherit your PATH, so the plist points at the venv binary.
- Skipped for now (decision 2026-11-29).

## Step 1 — Foundations

- Move to Python 3.12 with `uv` (lock file, `uv run`).
- Split the code into a service layer shared by the CLI and the web app
  (`services/sync.py`, `services/accounts.py`, ...).
- Schema migrations (numbered SQL files, applied in a transaction, existing
  databases copied aside first); `source` (`api` | `pdf`) and `import_id` on
  operations, plus `imports` (file hash, idempotent import) and `accounts`
  (alias, bank, currency, masked tail, consent end, last sync) tables.
- `bank-explorer demo`: generate a fictitious database in a separate data
  directory, used for development, screenshots and UI tests.
- `bank-explorer doctor`: check config, key presence and permissions, API
  reachability. Prints OK / problem only, never values.
- CI on GitHub Actions: tests on fictitious data, gitleaks scan.

## Step 2 — View (v1)

Status: first version done (`bank-explorer web`), checked on the demo database
only. HTMX 2.0.11 is vendored (`web/static/`, 0BSD); HTMX 4.x exists but was
not evaluated.

- Web app bound to `127.0.0.1` only.
- Accounts page: alias, bank, currency, last known balance, last sync.
- Operations page per account: chronological list (date, label, amount,
  direction), paginated. An "all accounts" view.
- Read-only. No editing yet.
- Card accounts (deferred debit): a debit equal to the sum of another account's
  month, booked within 10 days after it, is flagged "probable duplicate" and
  can be hidden; nothing is deleted. Heuristic, to be checked on real data by
  the owner.

## Step 2b — Dashboard (done)

- Home page: one total in the main currency (other currencies listed, never converted:
  that would need a third-party rate source), one tile per bank with its logo, its
  total and its accounts (latest balance, date, "old" mark for statement-only balances).
- Bank logos come from the Enable Banking bank list, downloaded by the sync into the
  data directory (trademarks: never in the repository), served locally, SVG sandboxed.
- The balance's currency wins over the account's (some banks declare accounts "XXX").

## Step 3 — Ingest PDF statements

Status: parser + reconciliation gate done for the BNP template (current account,
LDD, livret A share it; three layouts handled: current, pre-2024 "é" printed as "Ø",
pre-2016-06). `bank-explorer statements check` and `statements plan <files|dirs>` print
OK/REJECTED and the stitching plan with dates and counts only, never a label or an
amount. Statements are chained by balance (opening = previous closing), not by printed
period: around cycle changes some statements print a longer period than they cover.
Real current-account history: 133 statements form one unbroken chain
2015-10-24..2026-08-21 (8052 operations). Import done (`statements import <dir> --account <alias> [--bank --name] [--dry-run]`:
idempotent by file hash, details scrubbed of IBANs/long references, rows merged with the API
where both exist, API wins, also applied at every sync). Import UI done: `bank-explorer web --statements-dir <dir>` adds an Imports page
(folders under that directory only, preview without writing, then confirm; CSRF token and
Origin check; it is the only write path of the viewer and is off by default). `frais/`
statements are annual fee summaries (no operations): no parser planned. The
parser dependency is the optional extra `pdf`.

- Parser interface: `parse(pdf) -> Statement(period, account_hint,
  opening_balance, closing_balance, operations[])`. First parser: BNP Paribas.
- **Reconciliation gate**: opening balance + sum of operations must equal the
  closing balance, otherwise the statement is rejected. This is what proves no
  line was misread.
- Account matching on the last 4 digits of the IBAN, or chosen by the user.
  The full number is never stored.
- Merge with API data on overlapping periods: no shared identifier, so match on
  date + amount + similar label; API rows win. Imports are idempotent (file hash).
- UI: pick a file or a folder, preview, confirm. Import history page.
- Tests on synthetic statements generated by the test suite.

## Step 4 — Set up from the UI

Status: done (`bank-explorer web --setup [--tls-cert C --tls-key K]`), tested with a fake
API client only.

- Settings shown read-only: application ID (last 4 characters), redirect URL, the
  `doctor` checks and an "API access" test. The key is checked, never displayed. The
  config file is edited by hand (decision 2026-11-30: the web server cannot change
  which key it uses).
- Bank search (list from the API), consent link, automatic callback on the redirect
  URL's path when the app serves that URL itself (HTTPS on localhost with a mkcert
  certificate, port of the redirect URL); paste-the-address fallback otherwise.
  The state token is single use and expires after 30 minutes.
- Account aliases, consent renewal, expiry warning 15 days ahead on the dashboard.
- Renewal keeps aliases: accounts of the new consent are matched to the previous
  ones of the same bank (masked IBAN, currency, product), so history stays on one
  alias; the old session is dropped once all its accounts are carried over. The CLI
  `auth finish` uses the same service.

## Step 5 — In-app scheduled sync

Status: done, tested with a fake API client only. No new dependency: a small daemon
thread instead of APScheduler (one daily job does not need it).

- Daily sync time set on the Settings page (`web --setup`), stored in the `settings`
  table (migration 3). The scheduler runs while `web --setup` runs: every minute it
  checks whether today's time has passed with no sync started since (schedule, button
  or CLI), so a machine that slept through it catches up once on waking, never twice.
- Run log in `sync_runs`: start, end, origin (schedule / button / CLI), counts and
  error codes per account, never an amount or label; a run unfinished after an hour
  shows as interrupted. The CLI `sync` is logged too.
- "Sync now" button (runs in the background, the log refreshes until it ends); one
  sync at a time per process. The dashboard warns when the last sync failed.
- Replaces the step 0 stopgap only where the app runs continuously (step 6); on a
  laptop the sync happens while the app is open.

## Step 6 — Self-hosting

Status: packaging done (see [DEPLOY.md](DEPLOY.md)); first deployment on a Raspberry Pi
next to other containerised services, as a systemd service (decision 2026-11-30).

- `bank-explorer backup [dir] [--keep N]`: consistent copy while the app runs (SQLite
  online backup), checked, written under a temporary name then renamed, mode 600,
  rotated. The scheduler makes one every night from 03:00, caught up if missed.
- `contrib/systemd/bank-explorer.service`: dedicated user, read-only system, writable
  data and config only, `/mnt` `/media` `/opt` `/srv` hidden, no capability, system-call
  filter. No memory limit (some single-board kernels disable the memory controller).
- `Dockerfile` (non-root, read-only filesystem, web extra only, amd64/arm64) and
  `docker-compose.yml` (ports on 127.0.0.1 only, no capability). The image listens on
  the container interface (`web --container`, refused outside the image). CI builds it.
- Remote access: SSH tunnel to the server's 127.0.0.1. No login page yet: required
  before any exposure beyond localhost (LAN, VPN, reverse proxy).
- Databases, keys and configs stay on a filesystem with Unix permissions; FAT/exFAT
  drives only as a second backup destination.

## Step 7 — Charts

Status: done, checked on the demo database only (server-rendered SVG, no chart library).

- Charts page with three tabs. Balances: end-of-day balance of chosen accounts, one chart
  per currency, optional total; history rebuilt backwards from the latest known balance,
  restarting at every older known balance (statement closings), gaps counted. Salaries
  and bank fees: stacked columns per month or year, table view, operations listed.
- Classification rules in a local TOML file (`categories.toml`, next to the config,
  never in the repository; `categories.example.toml` documents the format). First match
  wins; `ignorer` excludes. Salary month: `day` (paid on or before day 10 -> previous
  month), `label` (month written in the label) or `booking`. Fees: `amount_from` reads a
  commission written inside a label; refunds count negative. Probable card duplicates are
  not counted. Applied at read time: the viewer stays read-only.
- `bank-explorer categories check`: operations per rule, counts and years only.
  `doctor` checks the rules file (mode 600, valid) when it exists.
- Charts follow the CSP: SVG with CSS classes, a small first-party script
  (`static/charts.js`) for the line-chart crosshair, native tooltips on columns. Validated
  categorical palette, light and dark.
