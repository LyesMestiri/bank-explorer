# bank-explorer

Self-hosted, **read-only** view of your own bank accounts, through the
[Enable Banking](https://enablebanking.com) API (EU PSD2 open banking).

Your bank credentials never reach this tool: you approve access in your
bank's own app, and the tool can only read balances and transactions.
No payment can be made.

> Status: early. Command-line sync to SQLite + CSV export, PDF statement import, local web
> viewer with a per-bank dashboard, demo dataset, health check. A web interface
> (Docker Compose, self-hosted) and PDF statement import are planned: see
> [ROADMAP.md](ROADMAP.md).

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
uv run bank-explorer statements check <pdf-or-folder>   # parse + reconcile PDF statements: OK / REJECTED
uv run bank-explorer statements plan <folder>            # how statements chain (dates and counts only)
uv run bank-explorer statements import <folder> --account <alias> [--bank B --name N] [--dry-run]
uv run bank-explorer demo                              # fictitious database in ~/bank-explorer-demo
uv run bank-explorer web --data-dir ~/bank-explorer-demo   # viewer on http://127.0.0.1:8765
#   add --statements-dir <folder of PDFs> to enable the Imports page (preview, then confirm)
```

After the bank approval, the browser shows a connection error on
`localhost`: that is expected. Copy the full address from the address bar.

Run `sync` daily (cron, launchd, systemd timer): history depth depends on the
bank (sometimes only 90 days), so syncing early and often keeps it complete.

## Where things live

| What | Where | In git? |
|---|---|---|
| Code | this repository | yes |
| Private key, certificate, config, sessions | `~/.config/enablebanking/` | **never** |
| Database and CSV exports | `data_dir` from the config | **never** |

The `.gitignore` excludes keys, configs and data files, and a
[gitleaks](https://github.com/gitleaks/gitleaks) pre-commit hook blocks
secrets: `pip install pre-commit && pre-commit install`.

## Privacy and terms

See [PRIVACY.md](PRIVACY.md) and [TERMS.md](TERMS.md).

## License

MIT.
