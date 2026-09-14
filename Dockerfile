# The dashboard is served by the API process itself, so the live console and the
# recorded runs share one origin and IAP protects both with one policy.
FROM node:18-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app

# Only the server extra: guidellm is the batch instrument and never runs here,
# which keeps this image small and its attack surface narrow.
RUN pip install --no-cache-dir \
      "fastapi>=0.115" "uvicorn[standard]>=0.30" "httpx>=0.27" "google-auth>=2.30" "requests>=2.32"

COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir --no-deps .

COPY --from=web /web/dist /app/static
ENV TAIL_STRESS_STATIC=/app/static PORT=8080
EXPOSE 8080
CMD exec uvicorn tail_stress.server.app:app --host 0.0.0.0 --port ${PORT} --timeout-keep-alive 305
