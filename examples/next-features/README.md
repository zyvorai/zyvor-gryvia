# Next-features examples

These manifests demonstrate the optional fields added on the `feat/confidential-gpu-admission` branch.

- `confidential-job.yaml` — requires confidential GPUs (admission rejects if no CC node)
- `hybrid-job.yaml` — prefers Apple Silicon / MLX
- `inference-job.yaml` — vLLM with continuous batching
- `isolation-job.yaml` — kata isolation level

After CRD regeneration the fields are accepted by the API server. Controllers currently honor only the confidential path; the others are stored and ready for follow-on logic.
