FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY smoke_code ./smoke_code

RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir . ruff

ENTRYPOINT ["smoke-code"]
CMD ["--help"]
