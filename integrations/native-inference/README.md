# Native inference workload foundation

Render NVIDIA GPU-backed vLLM or SGLang Deployments and internal Services with digest-pinned images, tensor parallelism, startup/readiness probes, non-root containers and no service account token. Engine images must support UID 1000. Intended for trusted administrator configuration, not untrusted tenant input.

Run unit tests: python3 -m unittest discover -s integrations/native-inference

This is a manifest renderer, not yet a running reconciliation controller. Services are unauthenticated and must be isolated from untrusted clients by network policy before deployment. Model storage is ephemeral. Real GPU execution, image compatibility, namespace policy, quotas, and Kubernetes integration remain unverified.
