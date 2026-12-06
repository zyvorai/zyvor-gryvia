# Supply a trusted PyTorch CUDA or ROCm base image pinned by digest.
ARG RUNTIME_BASE
FROM ${RUNTIME_BASE}
WORKDIR /app
COPY engine.py server.py lease.py native_cuda.py kernels.py native_blas.py native_lt.py native_dnn.py native_dnn_plan.py transfers.py graphs.py native_nccl.py validate_nccl.py nccl_rank.py /app/
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
EXPOSE 8443
CMD ["python", "/app/server.py"]
