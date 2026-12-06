# Experimental Gryvia cache deployment

Build from repository root:
```sh
docker build -f integrations/cache/Dockerfile -t gryvia-cache:local .
```
Publish to an accessible registry or load onto every node and adjust the image in statefulset.yaml.

Provision a Secret named gryvia-cache-secrets in the deployment namespace with tls.crt, tls.key, ca.crt, credentials.json (tenant-to-token JSON), and metrics-token (distinct random token). Use certificates trusted by clients, with SANs covering the peer DNS names and gryvia-cache for monitoring. Do not commit secrets.

Apply statefulset.yaml in a namespace with a default StorageClass. Label authorized client pods gryvia-cache-access=true. Prometheus must also be authorized by the NetworkPolicy; the supplied policy permits same-namespace labeled pods only. Adapt it explicitly for a separate monitoring namespace.

Apply podmonitor.yaml only if Prometheus Operator CRDs are installed and the Prometheus instance selects this PodMonitor. Confirm each replica is scraped separately.

Run unit tests from repository root:
```sh
python -m unittest discover -s scripts/gpu-lab -p 'test_cache*.py'
```

Validate TLS, authorization, restart persistence, quota eviction and replica failover before use. Replication is initiated by the client, not by StatefulSet replicas. The server is experimental and does not yet implement a continuous repair controller or inference-runtime integration.
