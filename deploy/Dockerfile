# Twiggy backend (REST API + MCP server + Genie agent). Build from the repo root:
#   docker build -f deploy/Dockerfile -t twiggy-app .

FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /srv/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

FROM python:3.12-slim AS runtime
RUN useradd --create-home --uid 10001 twiggy
WORKDIR /srv
COPY --from=build /srv/backend/.venv /srv/backend/.venv
COPY backend/app backend/app
COPY backend/alembic backend/alembic
COPY backend/alembic.ini backend/alembic.ini
COPY scripts scripts
COPY twiggy_genie_v1 twiggy_genie_v1
COPY deploy/entrypoint.sh /srv/entrypoint.sh
RUN chmod +x /srv/entrypoint.sh && chown -R twiggy:twiggy /srv
ENV PATH="/srv/backend/.venv/bin:$PATH" PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER twiggy
WORKDIR /srv/backend
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"
ENTRYPOINT ["/srv/entrypoint.sh"]
