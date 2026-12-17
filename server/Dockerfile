FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra kafka --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --extra kafka
ENV PATH="/app/.venv/bin:$PATH" CCMD_HOST=0.0.0.0 CCMD_PORT=8787
EXPOSE 8787
CMD ["ccmd-api"]
