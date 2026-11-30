FROM node:22-bookworm-slim AS frontend-build
WORKDIR /build/frontend

COPY frontend/package.json frontend/yarn.lock* ./
RUN if [ -f yarn.lock ]; then yarn install --frozen-lockfile --non-interactive; else yarn install --non-interactive; fi
COPY frontend/ ./
ENV REACT_APP_BACKEND_URL=""
RUN yarn build

FROM python:3.11-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app
COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt \
    && groupadd --system app && useradd --system --gid app --home-dir /app app

COPY backend/ /app/backend/
COPY --from=frontend-build /build/frontend/build /app/frontend/build
WORKDIR /app/backend
USER app
EXPOSE 8080

CMD ["sh", "-c", "python wait_for_mongo.py && exec uvicorn server:app --host 0.0.0.0 --port ${PORT}"]
