FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --no-dev

COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable


FROM python:3.13-slim-bookworm

RUN useradd --create-home --shell /usr/sbin/nologin dealabs \
    && mkdir -p /data \
    && chown dealabs:dealabs /data

COPY --from=builder --chown=dealabs:dealabs /app/.venv /app/.venv

ENV PATH="/app/.venv/bin:$PATH" \
    DEALABS_MCP_DB="/data/deals.db" \
    PYTHONUNBUFFERED=1

USER dealabs
VOLUME ["/data"]
EXPOSE 8000

ENTRYPOINT ["dealabs-mcp"]
