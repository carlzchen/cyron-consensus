# API / worker / beat image. Model server is NOT in Docker (host-native, MPS).
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
RUN pip install --no-cache-dir uv==0.9.*
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY native/model_server/pyproject.toml native/model_server/pyproject.toml
RUN mkdir -p native/model_server/src/consensus_model_server src/consensus \
 && touch native/model_server/src/consensus_model_server/__init__.py src/consensus/__init__.py \
 && uv sync --frozen --no-dev --no-install-workspace
COPY src src
COPY contracts contracts
COPY db db
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH"
RUN useradd -u 10001 -m app && chown -R app /app
USER app
CMD ["uvicorn", "consensus.api.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2", "--no-access-log"]
