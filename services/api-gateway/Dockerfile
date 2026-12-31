# Build context: the repository root (the dashboard is built here and served by the gateway itself).
#   docker build -f services/api-gateway/Dockerfile -t gryvia-api-gateway .

# Dashboard build stage
FROM node:26-alpine AS dashboard

WORKDIR /app
COPY web-ui/package*.json ./
RUN npm ci
COPY web-ui/ ./
RUN npm run build

# Gateway
FROM python:3.14-slim

WORKDIR /app

# Install dependencies
COPY services/api-gateway/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY services/api-gateway/main.py services/api-gateway/spa.py services/api-gateway/gpu_operations_planner.py services/api-gateway/fleet_planner.py ./
COPY services/api-gateway/routers/ routers/
COPY services/api-gateway/intelligence/ intelligence/

# The built dashboard, served by spa.py (GRYVIA_STATIC_DIR)
COPY --from=dashboard /app/dist /app/static

# Create non-root user
RUN useradd -m -u 1000 apigateway && \
    chown -R apigateway:apigateway /app

USER apigateway

EXPOSE 8080

# Health check
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import os,ssl,urllib.request as u; tls=os.environ.get('GRYVIA_TLS_CERT'); u.urlopen(('https' if tls else 'http')+'://localhost:8080/health', context=ssl._create_unverified_context() if tls else None)"

# Serves HTTPS when GRYVIA_TLS_CERT/GRYVIA_TLS_KEY are set (the deployment mints a self-signed pair).
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port 8080 ${GRYVIA_TLS_CERT:+--ssl-certfile $GRYVIA_TLS_CERT --ssl-keyfile $GRYVIA_TLS_KEY}"]
