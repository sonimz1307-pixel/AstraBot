FROM node:22-bookworm-slim AS ledger
WORKDIR /stage
RUN npm install --omit=dev --no-audit --no-fund --save-exact @electric-sql/pglite@0.6.4

FROM python:3.12-slim-bookworm
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends redis-server libstdc++6 && rm -rf /var/lib/apt/lists/*
COPY --from=ledger /usr/local/bin/node /usr/local/bin/node
COPY --from=ledger /stage/node_modules ./node_modules
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["node", "staging/happywan/service.mjs"]
