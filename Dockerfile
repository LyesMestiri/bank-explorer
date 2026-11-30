# bank-explorer: web app (viewer + setup pages + scheduled sync and backup).
# Build: docker build -t bank-explorer .   (linux/amd64 and linux/arm64)
# Run:   see docker-compose.yml and DEPLOY.md. Nothing secret is baked into the image:
#        the key, the config and the database are mounted at run time.

FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock .python-version README.md ./
COPY src ./src
# The web extra only: no PDF parser, no test tools.
RUN uv sync --locked --no-dev --no-editable --extra web

FROM python:3.12-slim-bookworm
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /nonexistent app
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BANK_EXPLORER_CONFIG=/config/config.toml \
    BANK_EXPLORER_IN_CONTAINER=1
# /config: config.toml, private key, state.json (sessions), tls/ — written by the setup pages.
# /data: database, logos, backups.
VOLUME ["/config", "/data"]
USER 10001:10001
EXPOSE 8765 8443
# Port open = alive (works with or without TLS, without trusting the certificate).
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD ["python", "-c", "import socket,sys\nfor p in (8443, 8765):\n    try: socket.create_connection(('127.0.0.1', p), 3).close(); sys.exit(0)\n    except OSError: pass\nsys.exit(1)"]
ENTRYPOINT ["bank-explorer"]
CMD ["web", "--setup", "--container"]
