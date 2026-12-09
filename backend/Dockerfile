FROM python:3.13-slim AS base

RUN apt-get update && \
    apt-get install -y --no-install-recommends build-essential && \
    rm -rf /var/lib/apt/lists/*

# ingestion_pipeline/chunk.py shells out to the auto-embed CLI, which is a Node
# package, so the image needs a Node runtime alongside Python. Copied from the
# official image rather than installed through apt to avoid a second package
# source. node:22-slim matches what the frontend image uses.
COPY --from=node:22-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
# The orchestration graph shells out to the claude CLI: src/claude/process_manager.py
# spawns `claude -p` for planning, evaluation and external review. Without it
# every one of those fails and /api/ask dies at the plan node, which is what the
# image did before. The ingestion pipeline does not use it: what gets indexed is
# each page's own extracted text. Also a Node package, so it installs alongside
# auto-embed. Both pinned, like every other dependency here.
RUN ln -s /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && \
    npm install -g @seifkhaled/auto-embed@1.2.5 @anthropic-ai/claude-code@2.1.234 && \
    npm cache clean --force

RUN pip install --no-cache-dir uv

WORKDIR /app

COPY pyproject.toml uv.lock ./

RUN uv sync --frozen --no-dev --extra sanitizer

# The sanitizer's weights, fetched once here so the running backend never
# reaches Hugging Face (NFR-7). Must match sanitize/ner_detector.DEFAULT_MODEL.
ENV HF_HOME=/opt/huggingface
RUN /app/.venv/bin/python -c "from huggingface_hub import snapshot_download; snapshot_download('knowledgator/gliner-pii-base-v1.0')"
ENV HF_HUB_OFFLINE=1

COPY src/ ./src/
COPY entrypoint.sh ./

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000

ENTRYPOINT ["bash", "entrypoint.sh"]
