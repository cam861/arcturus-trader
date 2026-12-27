FROM node:24-bookworm-slim AS console
WORKDIR /src
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM 1password/op:2 AS op
FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/app/.venv/bin:$PATH"
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.13.9 && uv sync --locked --no-dev --no-install-project

FROM base AS vault
COPY --from=op /usr/local/bin/op /usr/local/bin/op
COPY trader/__init__.py trader/accounts.py trader/
COPY ops/vault.py .
ENTRYPOINT ["python","vault.py"]
CMD ["bootstrap"]

FROM base AS app
COPY --chown=10001:10001 trader/ trader/
COPY --chown=10001:10001 --from=console /src/dist/ frontend/dist/
USER 10001:10001
ENTRYPOINT ["python","-m","trader"]
CMD ["web"]
