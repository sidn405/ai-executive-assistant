# One image for every deployed process:
#   web (default)  the API, which also serves the built frontend
#   release        python -m migrations.release
#   worker         python -m app.workers
#   backup         python -m backups
FROM node:24-slim AS web
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.13.15 AS uv

FROM python:3.13-slim
# Pango for WeasyPrint, which makes quote and invoice PDFs, and one font family to set them in.
# For backups: age, and PostgreSQL's own programs in the server's version, from its own packages.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
        age postgresql-common ca-certificates \
    && /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y \
    && apt-get install -y --no-install-recommends postgresql-client-18 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /srv/backend
ENV UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev
COPY backend ./
COPY --from=web /src/dist /srv/web
ENV PATH=/srv/backend/.venv/bin:$PATH WEB_DIR=/srv/web
RUN useradd --system --no-create-home vea
USER vea
# No access log: query strings can carry personal data. The app logs paths only.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000} --no-access-log"]
