# Install the CLI, test an install and submit work

The longer walk-through behind the README quickstart.

[Back to the README](../README.md)

## Install the CLI

`cargo build --release` in `cli/` leaves the binary at `cli/target/release/gryvia`, which is not on your `PATH`. Put it
there with one of:

```bash
cd cli && make install                  # builds, then sudo cp target/release/gryvia /usr/local/bin/
cd cli && cargo install --path .        # installs to ~/.cargo/bin (on your PATH if Rust's env is loaded)
```

Check with `gryvia --version`. More in [cli/README.md](../cli/README.md).

## Install it and test it yourself

Pick the path that matches what you have. Each ends at the same place: a dashboard you can sign in to, and a few
checks that prove it works.

| You have | Run | Time |
|---|---|---|
| A laptop, no GPUs | `./scripts/kind-demo.sh` (needs kind and docker or podman) | about 5 minutes |
| Any Kubernetes 1.30+ cluster and Helm | `helm install gryvia oci://ghcr.io/zyvorai/charts/gryvia ...` ([README](../README.md#install-on-your-cluster)) | about 3 minutes |
| A fresh Ubuntu server | install [K3s](https://k3s.io) (`curl -sfL https://get.k3s.io \| sh -`), then `sudo env GRYVIA_API_KEY=... ./scripts/install.sh` | about 10 minutes |

On a K3s node, expose the dashboard with `GRYVIA_NODEPORT=32443` and open `https://<node-ip>:32443`
(self-signed certificate: accept the browser warning once). Anywhere else:
`kubectl -n gryvia-system port-forward svc/gryvia-ui 8443:443`, then open https://localhost:8443.

**1. The platform is up.** Every pod in `gryvia-system` is `Running`:

```bash
kubectl -n gryvia-system get pods
kubectl -n gryvia-system get deploy        # gryvia-api-gateway, gryvia-gpu-operator, gryvia-ai-operator, gryvia-quota-operator
gryvia status
```

**2. You can sign in.** The user is `admin`; the password is the API key: the one you set, or the one generated on the
first install (`./scripts/kind-demo.sh` uses `Admin@321` for its local throwaway cluster). To read the key in use:

```bash
kubectl -n gryvia-system get secret gryvia-api-key -o jsonpath='{.data.GRYVIA_API_KEY}' | base64 -d; echo
```

**3. Every page loads.** Open each menu (Work, Models, Cloud, Platform, Observe). On a cluster with no GPUs the pages
show empty states ("No GPU samples yet", "Nothing is waiting"), not errors. A page that says *unavailable* means the
API answered 502 or 403: run `kubectl -n gryvia-system logs deploy/gryvia-api-gateway | grep -E ' (403|502) '` and open
an issue with the line.

**4. The API answers.** Sign in for a token, then call it:

```bash
TOKEN=$(curl -sk -X POST https://<node-ip>:32443/api/auth/login -H 'content-type: application/json' \
  -d '{"username":"admin","password":"<your key>"}' | python3 -c 'import sys,json; print(json.load(sys.stdin)["token"])')
curl -sk -H "Authorization: Bearer $TOKEN" https://<node-ip>:32443/api/queue
```

**5. Try the billing and gateway features** (no GPUs needed):

| Feature | How to try it |
|---|---|
| Your own name in the console | `--set apiGateway.branding.name="Acme Compute" --set apiGateway.branding.supportUrl=mailto:gpu@acme.example`; sign out and in again. Unset it to get Gryvia back. |
| Billing commitment (monthly minimum) | Cloud, Tenants, **Commitment** on a tenant; or `PUT /api/tenants/<name>/commitment` with `{"monthlyMinimum":500,"currency":"USD","startPeriod":"2026-01"}` |
| LLM rate limits | Set `requestsPerMinute` on a `GryviaQuota` for a tenant's namespace; the LLM gateway page lists it, and requests over it get 429 with `Retry-After` ([docs/llm-gateway.md](llm-gateway.md)) |
| Overflow to a provider, with residency rules | [docs/llm-gateway.md](llm-gateway.md#overflow-to-external-providers) |
| Idle GPU hours and right-sizing | Cloud, **Efficiency**; Work, **Queue** for who is waiting |
| VRAM-aware billing | `memoryGiB` and `billingBasis` on a `GryviaGpuSku` ([docs/billing-ledger.md](billing-ledger.md)) |

**6. Simulate a busy cluster without GPUs.** Export your jobs and nodes to a
[Janus](https://github.com/zyvorai/janus) bundle and replay them under different schedulers:
`./scripts/export-janus-bundle.py --from-kubectl --out janus-bundle --profiles-dir ../janus/configs/profiles`. Janus
models runtimes from calibrated profiles that are estimates, so treat the result as a comparison between schedulers,
not a forecast.

**7. Run the test suites from a checkout.**

```bash
make test                                   # operators, CLI and API gateway
cd web-ui && npm ci && npm test             # dashboard (vitest); npm run lint, npx tsc --noEmit
cd services/api-gateway && pip install -r requirements-dev.txt && pytest
helm lint helm/gryvia                       # chart
bash scripts/tests/gateway-rbac-kinds.test.sh   # the gateway may read every kind it lists (needs bash 5 and helm)
```

To deploy a checkout to your own single-node server and run the smoke tests against it:
`./scripts/deploy-remote.sh user@host` (add `--verify-only` to rerun just the checks). It needs `podman` or docker on the
server, because it builds the images there.

## Submit without YAML

The CLI writes Gryvia's custom resources, so everything it does is also plain YAML you can `kubectl apply` or keep in
Git. Add `--dry-run` to `gryvia submit` (with `--image` or `--sbatch`) to print the YAML it would create. With `--gateway URL` (or
`GRYVIA_GATEWAY_URL`, and `GRYVIA_API_KEY`) it also prints a cost, budget and quota estimate to stderr.

| Task | Command |
|---|---|
| Train on one GPU | `gryvia submit --image pytorch/pytorch --gpu 1 -- python train.py` |
| Fractional GPU | `gryvia submit ... --gpu 0.5 [--gpu-memory 20480] [--isolation mps]` (needs `aiOperator.nativeQueueScheduler` or `aiOperator.kaiScheduler`) |
| MIG slice | `gryvia submit ... --gpu 1 --mig 1g.10gb` |
| Multi-node | `gryvia submit ... --gpu 8 --nodes 4` |
| Time limit and cost | `gryvia submit ... --timeout 2h --dry-run --gateway https://<dashboard-host>` (`--timeout` needs `--image`) |
| Team and queue | `-n team-a --queue team-a` |
| Follow a job | `gryvia list jobs`, `gryvia status x`, `gryvia logs x -f`, `gryvia cancel x` |
| Notebook | `gryvia workspace new nb --type jupyter --gpus 1`, then `gryvia workspace open nb` or the dashboard's Workspaces page (needs `workspaceProxy`) |

## GPU servers: drivers, CUDA and the device plugin

On a fresh Ubuntu 22.04/24.04 server with an NVIDIA GPU, one command installs k3s, Gryvia and NVIDIA's GPU Operator
(driver, container toolkit, device plugin, DCGM):

```bash
sudo ./scripts/install-k3s-gpu.sh server
```

On an existing cluster, add `--set nvidia.enabled=true` to the Helm install. Gryvia then registers every GPU node
automatically. It does not install a CNI, Multus or InfiniBand drivers. The checklist for a real machine is in
[docs/gpu-validation.md](gpu-validation.md). Details: [GPU nodes](../website/docs/guides/GPU_NODES.md) ·
[Deployment guide](../website/docs/guides/DEPLOYMENT_GUIDE.md) ·
[Complete deployment guide](../website/docs/guides/COMPLETE_DEPLOYMENT_GUIDE.md).
