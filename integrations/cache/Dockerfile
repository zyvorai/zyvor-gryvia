FROM python:3.12-slim
WORKDIR /app
COPY scripts/gpu-lab/cache_server.py scripts/gpu-lab/cache_store.py scripts/gpu-lab/cache_sqlite.py ./
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8443
ENTRYPOINT ["python","/app/cache_server.py"]
