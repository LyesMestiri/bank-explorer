# bank-explorer

Self-hosted, **read-only** view of your own bank accounts, through the
[Enable Banking](https://enablebanking.com) API (EU PSD2 open banking).

Your bank credentials never reach this tool: you approve access in your
bank's own app, and the tool can only read balances and transactions.
No payment can be made.

> Status: early. Command-line sync to SQLite + CSV export, PDF statement import, local web
> viewer with a per-bank dashboard and setup pages (bank consent, aliases, scheduled sync),
> demo dataset, health check, backups. Runs on a home server as a systemd service or a
> container: see [DEPLOY.md](DEPLOY.md) and [ROADMAP.md](ROADMAP.md).

## How it works

1. Every API call is signed with a short-lived JWT (RS256) made from your
   application's private key.
2. `POST /auth` returns a link; you approve access in your bank's app and are
   redirected to your registered URL with a `code`.
3. `POST /sessions` with that code returns your accounts.
4. Balances and transactions can then be fetched without interaction until
   the consent expires (180 days at most).

## Setup

### 1. Enable Banking application (once)

Each user registers **their own** application; keys are never shared.

```bash
mkdir -p ~/.config/enablebanking && chmod 700 ~/.config/enablebanking
openssl genrsa -out ~/.config/enablebanking/private.key 4096
chmod 600 ~/.config/enablebanking/private.key
openssl req -new -x509 -days 3650 -key ~/.config/enablebanking/private.key \
  -out ~/.config/enablebanking/public.crt -subj "/CN=bank-explorer"
```

On enablebanking.com, add a **Production** application, import `public.crt`,
register a redirect URL (e.g. `https://localhost:8443/callback`, no server
needed), then link your own accounts to activate it in restricted mode.
Check their current terms: conditions may change.

### 2. Install

```bash
uv sync --no-dev             # minimal: sync + CSV only (a Raspberry Pi, a cron job)
# uv sync --extra web        # also the local viewer
# uv sync --extra pdf        # also PDF statement parsing
# uv sync                    # development: everything, including tests
cp config.example.toml ~/.config/enablebanking/config.toml
chmod 600 ~/.config/enablebanking/config.toml
# edit application_id and data_dir
```

### 3. Use

```bash
uv run bank-explorer banks --search "revolut"          # is my bank covered?
uv run bank-explorer auth start --bank "Revolut"       # prints a link to open
uv run bank-explorer auth finish "<URL you landed on>" # stores the session
uv run bank-explorer accounts                          # aliases, masked IBANs
uv run bank-explorer alias revolut-1 revolut           # rename an account
uv run bank-explorer sync                              # fetch balances + transactions
uv run bank-explorer export-csv                        # one CSV per account and year
uv run bank-explorer status                            # consent expiry dates
uv run bank-explorer doctor                            # config, permissions, schema, API: OK / problem
uv run bank-explorer backup [dir] [--keep 14]          # consistent copy of the database
uv run bank-explorer statements check <pdf-or-folder>   # parse + reconcile PDF statements: OK / REJECTED
uv run bank-explorer statements plan <folder>            # how statements chain (dates and counts only)
uv run bank-explorer statements import <folder> --account <alias> [--bank B --name N] [--dry-run]
uv run bank-explorer demo                              # fictitious database in ~/bank-explorer-demo
uv run bank-explorer web --data-dir ~/bank-explorer-demo   # viewer on http://127.0.0.1:8765
#   add --statements-dir <folder of PDFs> to enable the Imports page (preview, then confirm)
uv run bank-explorer web --setup                          # also the setup pages: link or renew a bank, aliases
uv run bank-explorer categories check                     # operations taken by each salary/fee rule (counts only)
```

### Charts

The Charts page (`/charts`) has three tabs:

- **Balances**: end-of-day balance of the accounts you tick, over 3 months to all
  history, one chart per currency (never converted), with an optional total. The history
  is rebuilt from the operations and every known balance (bank balances, closing balance
  of each imported statement); where a known balance disagrees with the operations the
  curve restarts from it and the page counts the gap.
- **Salaries** and **Bank fees**: per month or per year, one colour per series, with
  the operations taken listed underneath for checking. A salary counts for the month it
  pays (paid early in a month -> the previous month, or the month written in the label);
  a fee refund counts negative; for a card payment abroad only the commission written in
  the label counts.

Which operations are salaries or fees is decided by rules matching the labels, in
`~/.config/enablebanking/categories.toml` (another path: `[web] categories` in the
config, or `web --categories FILE`; with `web --data-dir D`, `D/categories.toml`, which
`demo` writes). Those rules name your employers: **keep them out of the repository**
(`categories.toml` is git-ignored). Start from `categories.example.toml`, `chmod 600`,
then `bank-explorer categories check`. The file is re-read when it changes; nothing is
written to the database.

### Setup pages and the bank's redirect

`web --setup` adds a Settings page: bank consent (link, renew), aliases, health checks,
a daily sync time, a "sync now" button and the run log (counts and errors only). The
daily sync runs while the app runs; a missed time (machine asleep) is caught up once.
It is the only part of the viewer that reads the config and the session file; it is
off by default. After approving at the bank, paste the address you landed on into the
page. To have the bank bring you back to the app automatically, serve it over HTTPS on
the redirect URL's port with a locally trusted certificate:

```bash
brew install mkcert && mkcert -install      # local certificate authority, trusted by this machine
mkdir -p ~/.config/enablebanking/tls && cd ~/.config/enablebanking/tls
mkcert -cert-file localhost.pem -key-file localhost-key.pem localhost 127.0.0.1
chmod 600 localhost-key.pem
uv run bank-explorer web --setup \
  --tls-cert ~/.config/enablebanking/tls/localhost.pem \
  --tls-key ~/.config/enablebanking/tls/localhost-key.pem   # https://localhost:8443
```

Or set `tls_cert` and `tls_key` in the `[web]` section of the config (see
`config.example.toml`): `web --setup` then serves HTTPS on its own.

`mkcert -install` adds a certificate authority to this machine's trust store: its key
(`mkcert -CAROOT`) can sign a certificate for any site, so keep it private and never
copy it to another machine.

After the bank approval, the browser shows a connection error on
`localhost`: that is expected. Copy the full address from the address bar.

Run `sync` daily (cron, launchd, systemd timer): history depth depends on the
bank (sometimes only 90 days), so syncing early and often keeps it complete.

## Where things live

| What | Where | In git? |
|---|---|---|
| Code | this repository | yes |
| Private key, certificate, config, sessions | `~/.config/enablebanking/` | **never** |
| Salary and fee rules (`categories.toml`) | `~/.config/enablebanking/` | **never** (example only) |
| Database and CSV exports | `data_dir` from the config | **never** |

The `.gitignore` excludes keys, configs and data files, and a
[gitleaks](https://github.com/gitleaks/gitleaks) pre-commit hook blocks
secrets: `pip install pre-commit && pre-commit install`.

## Privacy and terms

See [PRIVACY.md](PRIVACY.md) and [TERMS.md](TERMS.md).

## License

MIT.
