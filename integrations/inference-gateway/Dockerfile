FROM python:3.12-slim
WORKDIR /app
COPY scripts/gpu-lab/ /app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65532:65532
ENTRYPOINT ["python","/app/cache_gateway_main.py"]
CMD ["--config","/config/gateway.json"]
