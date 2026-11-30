# Self-hosting bank-explorer

Run the app continuously on a small home server (a Raspberry Pi, a NAS, an old laptop)
so the daily sync and the nightly backup happen without you. Two ways: a hardened
**systemd service** (lightest, recommended next to other containerised services) or a
**container**. In both cases the app listens on the server's `127.0.0.1` only: reach it
through an **SSH tunnel**. There is no login page yet, so never publish it on the network.

What runs: the viewer, the setup pages (`web --setup`), the daily sync at the time set
on the Settings page, and a database copy every night from 03:00 (14 kept by default,
`backup_dir`/`backup_keep` in the config).

## Before you start

- **Filesystems**: keep the database, the config and the key on a filesystem with Unix
  permissions (ext4, btrfs...). FAT32 and exFAT drives ignore file modes: anything on them
  is readable by every local user. They are fine as a *second* backup destination.
- **One syncing database**: once the server syncs, stop syncing from your laptop, or the
  two databases drift apart. Copy the existing data directory over once, then use the
  server's copy only.
- **Keys**: the Enable Banking private key and the TLS key go to the server with
  `chmod 600`. A mkcert certificate authority key (`mkcert -CAROOT`) never does: make the
  `localhost` certificate on your laptop and copy only that certificate and its key.

## Option A: systemd service

As root on the server:

```bash
useradd --create-home --shell /usr/sbin/nologin bankexp      # not in the docker or sudo groups
sudo -u bankexp -H bash -c '
  curl -LsSf https://astral.sh/uv/install.sh | sh             # or your distribution package
  git clone https://github.com/<you>/bank-explorer ~/bank-explorer
  cd ~/bank-explorer && ~/.local/bin/uv sync --locked --no-dev --extra web
  mkdir -p -m 700 ~/.config/enablebanking ~/bank-explorer-data'
```

Copy `config.toml`, the private key, `tls/` and, for the salary and fee charts,
`categories.toml` into `/home/bankexp/.config/enablebanking/`
(700 for the directory, 600 for the files, owned by `bankexp`). In `config.toml`, point
`private_key`, `state_file`, `data_dir` and `[web]` at the server's paths.

```bash
cp /home/bankexp/bank-explorer/contrib/systemd/bank-explorer.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now bank-explorer
systemctl status bank-explorer
systemd-analyze security bank-explorer     # exposure score of the sandbox
```

The unit makes the whole system read-only for the app except its data and config
directories, hides `/mnt`, `/media`, `/opt` and `/srv`, drops every capability and
filters system calls. It sets no memory limit: some single-board computer kernels boot
with the memory controller disabled.

Update: `sudo -u bankexp -H bash -c 'cd ~/bank-explorer && git pull && ~/.local/bin/uv sync --locked --no-dev --extra web' && systemctl restart bank-explorer`.

## Option B: container

```bash
git clone https://github.com/<you>/bank-explorer && cd bank-explorer
mkdir -p -m 700 config data
# config/config.toml (paths inside the container):
#   [enablebanking] private_key = "/config/private.key"
#   [storage]       data_dir = "/data"   state_file = "/config/state.json"
#   [web]           tls_cert = "/config/tls/localhost.pem"  tls_key = "/config/tls/localhost-key.pem"
BE_UID=$(id -u) BE_GID=$(id -g) docker compose up -d --build
```

The image runs as a non-root user on a read-only filesystem, with no capability; the
compose file publishes ports 8443 (HTTPS) and 8765 (HTTP) on `127.0.0.1` only. Inside
the image the app listens on the container's interface (`--container`, refused outside
the image).

## Reaching the app: SSH tunnel

From your laptop:

```bash
ssh -N -L 8443:127.0.0.1:8443 <user>@<server>
```

then open `https://localhost:8443`. With the redirect URL `https://localhost:8443/callback`
registered at Enable Banking, the bank's redirect after a consent lands on the server
through the tunnel; your laptop's browser must trust the certificate (mkcert on the
laptop). Without TLS, use port 8765 and paste the redirect address on the Settings page.

## Backups

- Nightly copies in `backup_dir` (default `<data_dir>/backups`), mode 600, rotated.
- On demand: `bank-explorer backup [dir] [--keep N]`.
- Copy them off the server's main disk (another drive, another machine) with a job of
  your own: the app's sandbox cannot write anywhere else. A copy on another machine also
  protects against theft or a power surge.
- Restore: stop the app, put a copy back as `<data_dir>/bank-explorer.db` (600), start it.
