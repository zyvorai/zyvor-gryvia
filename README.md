<div align="center">

<img src="docs/social/gryvia-hero-dark.jpg" alt="Gryvia - GPU is the new CPU. Gryvia is its scheduler." width="100%">

# Gryvia


## Stop babysitting GPUs. Start shipping models.

### GPU is the new CPU. Gryvia is its scheduler.

**One Kubernetes-native platform to train, fine-tune and serve on shared GPU clusters.** Source-available under the Zyvor Production Licence v2.0 (30-day trial on request).

**Place** every job on the right GPU · **Share** them by the half, the MIG slice or the gang · **Bill** every team by the GPU-hour

Gryvia ships Flight Recorder, eBPF fabric intelligence, workload intelligence, token+GPU FinOps, sovereign composition.

<a href="https://www.nvidia.com/en-us/startups/"><img src="https://raw.githubusercontent.com/zyvorai/.github/f6458e5588d4b470199fd32dc8a45fe785273d02/profile/assets/nvidia-inception.svg" width="180" alt="NVIDIA Inception Program"></a>

Zyvor AI Labs is a member of [NVIDIA Inception](https://www.nvidia.com/en-us/startups/).

[![Docs site](https://github.com/zyvorai/zyvor-gryvia/actions/workflows/pages.yml/badge.svg)](https://zyvorai.github.io/zyvor-gryvia/)
[![License](https://img.shields.io/badge/License-Zyvor%20Production%202.0-0071e3?style=flat-square&labelColor=1d1d1f)](LICENSE)
[![Kubernetes](https://img.shields.io/badge/Kubernetes-1.30+-0071e3?style=flat-square&labelColor=1d1d1f&logo=kubernetes&logoColor=white)](https://kubernetes.io/)
[![Stars](https://img.shields.io/github/stars/zyvorai/zyvor-gryvia?style=flat-square&labelColor=1d1d1f&color=0071e3&logo=github)](https://github.com/zyvorai/zyvor-gryvia)

[![Quickstart](https://img.shields.io/badge/Try_it_in_5_minutes_on_kind-76d13a?style=for-the-badge)](#quickstart)
[![Book a demo](https://img.shields.io/badge/Book_a_demo-0071e3?style=for-the-badge)](https://zyvor.dev/schedule?utm_source=github&utm_medium=gryvia&utm_campaign=readme_hero)
[![30-day PoC](https://img.shields.io/badge/30--day_PoC-000000?style=for-the-badge)](https://zyvor.dev/poc?utm_source=github&utm_medium=gryvia&utm_campaign=readme_hero)

[**Quickstart**](#quickstart) · [**Website**](https://zyvorai.github.io/zyvor-gryvia/) · [**Docs**](website/docs/intro.md) · [**Architecture**](#architecture) · [**Why Gryvia**](#why-gryvia) · [**License**](#license)

</div>

---

## See it in 30 seconds

```bash
./scripts/kind-demo.sh                                   # whole platform on kind, demo data, dashboard, no GPUs needed
gryvia submit --image pytorch/pytorch --gpu 0.5 -- python train.py   # half a GPU, queued and placed for you
gryvia status                                            # platform health: components, workloads and nodes (spend: gryvia cost)
```

Full walk-through: [Quickstart](#quickstart).

---

## Why Gryvia

<table width="100%">
<tr>
<td valign="top" width="33%">

### Every GPU, placed right
The ai-operator filters and scores nodes on GPU type, RDMA/SR-IOV, NVLink/NVSwitch, free GPUs and memory, and writes
its choice into the job status. One `GryviaAIJob` replaces hand-written Pods, Services and PVCs.<br>
[Scheduling guide](website/docs/guides/SCHEDULING.md)

</td>
<td valign="top" width="33%">

### Your scheduler, your choice
Hand placement to [KAI Scheduler](docs/kai-scheduler.md) (hierarchical queues, gangs, GPU fractions), use
[Kueue](docs/kueue-integration.md) for gang admission and fair sharing, or the built-in
[native queue scheduler](docs/native-scheduler.md). Every tenant gets its own queue.<br>
[KAI Scheduler](docs/kai-scheduler.md)

</td>
<td valign="top" width="33%">

### Half a GPU, or a hundred
`--gpu 0.5` shares one GPU between jobs, `--mig 1g.10gb` takes a MIG slice, and `--nodes 4` starts a multi-node gang
that runs all at once or not at all. Elastic jobs grow and shrink live.<br>
[Submit without YAML](#submit-without-yaml)

</td>
</tr>
<tr>
<td valign="top" width="33%">

### Notebooks and IDEs, one click away
JupyterLab and VS Code (code-server) open in the browser through the gateway with a signed, per-workspace session.
Idle workspaces pause themselves and keep their volume.<br>
[Workspaces](docs/workspaces.md)

</td>
<td valign="top" width="33%">

### Run it as a GPU cloud
Tenants with isolated namespaces, quotas and budgets, a GPU SKU price catalog, per-job GPU-hour metering and estimate
invoices, with provider and tenant roles in the gateway and dashboard.<br>
[GPU as a Service](website/docs/guides/GPU_AS_A_SERVICE.md)

</td>
<td valign="top" width="33%">

### From laptop to cluster in minutes
`scripts/kind-demo.sh` brings up the whole platform on kind with demo data, the dashboard and a notebook. One Helm
chart installs it on your cluster; one script turns a fresh GPU server into a node.<br>
[Quickstart](#quickstart)

</td>
</tr>
</table>

![Capabilities at a glance: Admit, Tenants, Nodes, Models](docs/ux/readme-capabilities.jpg)

---

## Quickstart

Requirements: a Kubernetes 1.30+ cluster and Helm for an install; [kind](https://kind.sigs.k8s.io) (with a container
runtime) and `kubectl` for the demo. The CLI is built from source (Rust); see [Install the CLI](#install-the-cli).

### Install the CLI

`cargo build --release` in `cli/` leaves the binary at `cli/target/release/gryvia`, which is not on your `PATH`. Put it
there with one of:

```bash
cd cli && make install                  # builds, then sudo cp target/release/gryvia /usr/local/bin/
cd cli && cargo install --path .        # installs to ~/.cargo/bin (on your PATH if Rust's env is loaded)
```

Check with `gryvia --version`. More in [cli/README.md](cli/README.md).

### Try it in five minutes (no GPUs)

`scripts/kind-demo.sh` creates a local kind cluster, installs Gryvia, loads **fictional** demo data (GPU nodes, a
quota, a job), port-forwards the dashboard in the background and opens https://localhost:8443:

```bash
git clone https://github.com/zyvorai/zyvor-gryvia && cd zyvor-gryvia
./scripts/kind-demo.sh                          # published images
GRYVIA_LOCAL_IMAGES=1 ./scripts/kind-demo.sh    # build from this checkout; adds a Jupyter workspace you open from the dashboard
```

The images published from `main` are `linux/amd64` only. On an arm64 host (Apple Silicon, ARM Linux) the script
notices and builds the images from your checkout instead (needs docker, about 10 minutes); without docker it stops and
says so. `GRYVIA_IMAGE_TAG=0.2.0 ./scripts/kind-demo.sh` uses the multi-arch release images instead.

Sign in as `admin` / `Admin@321`. That is a well-known lab key: set your own (`auth.apiKey`) before sharing an
install; the sign-in page shows the `kubectl` command that reads the key in use. See
[Authentication and TLS](website/docs/guides/AUTH_AND_TLS.md).

### Install on your cluster

```bash
helm install gryvia oci://ghcr.io/zyvorai/charts/gryvia \
  --namespace gryvia-system --create-namespace \
  --set auth.apiKey='a-long-random-secret'
```

On a Kubeza or K3s node without `kubectl`, run `sudo env GRYVIA_API_KEY=... ./scripts/install.sh` instead; it finds
the K3s kubeconfig itself ([details](website/docs/getting-started/quickstart.md#on-a-kubeza-or-k3s-node)).

The chart installs the CRDs, the GPU, AI workload and quota operators, the API gateway and the dashboard; the storage
and network operators are off by default, and network intelligence is a separate chart. Then submit work with the CLI
or `kubectl`:

```bash
gryvia -n gryvia-system submit --file examples/training/simple-pytorch-training.yaml
gryvia -n gryvia-system list jobs
gryvia status                      # platform report (health, not cost); `gryvia status <job-name>` for one job
gryvia cost --period month        # spend per team
```

The example requests storage from a StorageClass named `vast-fast`; edit or remove that line unless you have one.

### Install it and test it yourself

Pick the path that matches what you have. Each ends at the same place: a dashboard you can sign in to, and a few
checks that prove it works.

| You have | Run | Time |
|---|---|---|
| A laptop, no GPUs | `./scripts/kind-demo.sh` (needs kind and docker or podman) | about 5 minutes |
| Any Kubernetes 1.30+ cluster and Helm | `helm install gryvia oci://ghcr.io/zyvorai/charts/gryvia ...` (above) | about 3 minutes |
| A fresh Ubuntu server | install [Kubeza](https://github.com/zyvorai/zyvor-kubeza) (`zkube up`), then `sudo env GRYVIA_API_KEY=... ./scripts/install.sh` | about 10 minutes |

On a Kubeza or K3s node, expose the dashboard with `GRYVIA_NODEPORT=32443` and open `https://<node-ip>:32443`
(self-signed certificate: accept the browser warning once). Anywhere else:
`kubectl -n gryvia-system port-forward svc/gryvia-ui 8443:443`, then open https://localhost:8443.

**1. The platform is up.** Every pod in `gryvia-system` is `Running`:

```bash
kubectl -n gryvia-system get pods
kubectl -n gryvia-system get deploy        # gryvia-api-gateway, gryvia-gpu-operator, gryvia-ai-operator, gryvia-quota-operator
gryvia status
```

**2. You can sign in.** The user is `admin`; the password is the `auth.apiKey` you set (`Admin@321` on a lab install).
To read the key in use:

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
| LLM rate limits | Set `requestsPerMinute` on a `GryviaQuota` for a tenant's namespace; the LLM gateway page lists it, and requests over it get 429 with `Retry-After` ([docs/llm-gateway.md](docs/llm-gateway.md)) |
| Overflow to a provider, with residency rules | [docs/llm-gateway.md](docs/llm-gateway.md#overflow-to-external-providers) |
| Idle GPU hours and right-sizing | Cloud, **Efficiency**; Work, **Queue** for who is waiting |
| VRAM-aware billing | `memoryGiB` and `billingBasis` on a `GryviaGpuSku` ([docs/billing-ledger.md](docs/billing-ledger.md)) |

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

### Submit without YAML

The CLI writes Gryvia's custom resources, so everything it does is also plain YAML you can `kubectl apply` or keep in
Git. Add `--dry-run` to `gryvia submit` to print the YAML it would create.

| Task | Command |
|---|---|
| Train on one GPU | `gryvia submit --image pytorch/pytorch --gpu 1 -- python train.py` |
| Fractional GPU | `gryvia submit ... --gpu 0.5 [--gpu-memory 20480] [--isolation mps]` (needs `aiOperator.nativeQueueScheduler` or `aiOperator.kaiScheduler`) |
| MIG slice | `gryvia submit ... --gpu 1 --mig 1g.10gb` |
| Multi-node | `gryvia submit ... --gpu 8 --nodes 4` |
| Team and queue | `-n team-a --queue team-a` |
| Follow a job | `gryvia list jobs`, `gryvia status x`, `gryvia logs x -f`, `gryvia cancel x` |
| Notebook | `gryvia workspace new nb --type jupyter --gpus 1`, then `gryvia workspace open nb` or the dashboard's Workspaces page (needs `workspaceProxy`) |

---

## Pick your scheduler

Gryvia keeps the job lifecycle, tenants, metering and billing; the queueing engine is a Helm value.

| Backend | Turn it on | What you get |
|---|---|---|
| Built-in placement | default | GPU-type-, interconnect- and capacity-aware node selection, recorded in the job status |
| [KAI Scheduler](docs/kai-scheduler.md) | `aiOperator.kaiScheduler=true` (+ `quotaOperator.kaiIntegration=true`) | KAI places every pod: hierarchical queues, gangs, GPU fractions, a KAI queue per tenant, and KAI's reason in the job status while a job waits |
| [Kueue](docs/kueue-integration.md) | `kueue.enabled`, `aiOperator.kueueIntegration`, `quotaOperator.kueueIntegration` | Gang admission, quota borrowing, fair sharing and priority preemption, a ClusterQueue per tenant, and `status.queueExplanation` |
| [Native queue scheduler](docs/native-scheduler.md) | `aiOperator.nativeQueueScheduler=true` | Queue guarantees and ceilings with borrowing, gang admission, priority preemption and fractional-GPU accounting from one ConfigMap |

---

## How it fits together

![Operators place the work; Kubernetes runs it](docs/ux/readme-how-it-works.jpg)

### Architecture

```
 kubectl · gryvia CLI ─────────────────────────────┐
 Dashboard ──▶ API gateway (admin | tenant roles) ─┤──▶  Kubernetes API  (gryvia.io/v1alpha1 CRDs)
 Python SDK ──▶ API gateway      Go SDK ───────────┘            │
                                                                ▼
   Operators (helm/gryvia):  gpu · ai (+ admission webhook) · quota · [storage] · [network]
   Operator (helm/network-intelligence):  network-intelligence
   Scheduling backends (optional):  KAI Scheduler · Kueue · native queue gate
                                                                │
   GPU nodes:  NVIDIA GPU Operator (optional) ─▶ node labels ─▶ GryviaGpuNode (auto-registered)
   Observability:  DCGM exporter · optional eBPF collector DaemonSet · optional Netra flows
```

One cluster is managed per install; opt-in federation dispatches and fails over work across clusters through Kueue
MultiKueue ([federation failover](docs/federation-failover.md)).

<details>
<summary><b>Core components: six operators, 49 CRDs (43 with a runtime controller)</b></summary>

**Reconciled by a runtime controller (43; some opt-in).**
GPU operator: `GryviaHealthCheck` (opt-in health/remediation flags), `GryviaGpuNode` (also auto-created from GPU feature-discovery labels), `GryviaGpuMemoryOptimizer`, `GryviaGPUSharingPolicy` (opt-in `--enable-gpu-sharing`, chart `gpuOperator.gpuSharing`: writes the node labels for time-slicing, MPS and MIG) ·
AI operator: `GryviaAIJob`, `GryviaCheckpointGuard`, `GryviaLiveExperiment`, `GryviaModelLineage`,
`GryviaTrainingProfiler`, `GryviaTrainingTimeMachine`, and the ML kinds `GryviaWorkspace`, `GryviaInferenceService`,
`GryviaModelRegistry`, `GryviaWorkflow`, `GryviaAutoTuner`, `GryviaPriority`, `GryviaTemplate` (on by default, `--enable-ml-controllers`), plus
`GryviaModelWatch` (only with `--enable-model-watch`, see [Model factory](docs/model-factory.md)), `GryviaVectorIndex` (only with `--enable-rag`, see [RAG](docs/rag.md)), `GryviaAgent` (only with `--enable-agents`, see [Agents](docs/agents.md)), `GryviaJobHook` (only with `--enable-job-hooks`, see [Job hooks](docs/job-hooks.md)), `GryviaFederation` (only with an administrator server allowlist), `GryviaFabricSignal` (only with `--merge-fabric-signals`) · Quota operator: `GryviaQuota`, `GryviaTenant`,
`GryviaUsageRecord`, `GryviaCostPredictor`, `GryviaBudget`, `GryviaChargeback`, `GryviaReservation` (only with `--enable-reservations`) · Storage operator: `GryviaStorage`, `GryviaDataset` (only with `--enable-datasets`, see [Datasets](docs/datasets.md)) · Network operator: `GryviaNetwork` ·
Network-intelligence operator: `GryviaFlowPolicy`, `GryviaTrafficInsight`, `GryviaAutoPolicy`, `GryviaTraceSession`,
`GryviaServiceGraph`, `GryviaNetworkAnomaly`, `GryviaSecurityPolicy`, `GryviaNetworkCost`, `GryviaTrainingInsight`,
`GryviaInferenceInsight`.

**Data kinds without a controller (6).** `GryviaGpuSku`, `GryviaNetworkRate`, `GryviaNetworkUsageRecord` and `GryviaNodeFabric` are catalog/telemetry data read by other controllers. `GryviaLedgerEntry` (appended by the quota-operator for each sealed usage record) and `GryviaInvoice` (written by the API gateway) are the opt-in immutable billing records, see [Billing ledger](docs/billing-ledger.md). The legacy kinds `GryviaAutoScaler`, `GryviaRetryPolicy`, `GryviaSLA`, `GryviaAudit`, `GryviaQuotaPolicy`, `GryviaMetric`, `GryviaBenchmark` and `GryviaDRTest`, which never had a runtime, were removed; see the [CHANGELOG](CHANGELOG.md) for the upgrade steps.

**Six operators:** GPU (registers `GryviaGpuNode`s and reports readiness, driver/CUDA versions and DCGM health; NVIDIA's
GPU Operator installs the drivers) · AI workload (`GryviaAIJob` placement and Job/StatefulSet workloads, the admission
webhook, the ML controllers, the KAI, Kueue and native scheduling integrations, and the profiler, checkpoint-guard,
live-experiment, lineage and time-machine CRDs) · Quota (quotas and per-namespace budgets, tenants, usage metering,
node reservations, tenant RBAC and per-tenant Kueue or KAI queues) · Storage and Network (optional; parallel-filesystem
CSI backends, and RDMA/SR-IOV device plugins with Multus attachments) · Network Intelligence (Cilium policy actions and
insights; its own chart).

**GPU-aware node selection:** the AI operator lists nodes and their running GPU pods, filters out nodes that are not
ready, have the wrong `gryvia.io/gpu` type, lack the requested RDMA/SR-IOV label or the free GPUs, then scores the rest
(GPU type match +50, RDMA +30, NVSwitch +40 or NVLink +30 for multi-GPU jobs, +5 per free GPU, +1 per 10 GB of GPU
memory, plus CPU/memory) and takes the top `distributed.nodes`. It records that choice in `status.nodesAllocated`; the
pods are constrained by node selector and placed by the Kubernetes scheduler (or by KAI when it is on). Detail:
[Scheduling guide](website/docs/guides/SCHEDULING.md).

</details>

<details>
<summary><b>What's new</b></summary>

From the Unreleased section of the [changelog](CHANGELOG.md); each entry there says how it was tested.

| Feature | What it does |
|---|---|
| **KAI Scheduler backend** | `aiOperator.kaiScheduler`: KAI places every `GryviaAIJob` pod, with gangs, GPU fractions, a KAI queue per tenant and KAI's reason in the job status ([guide](docs/kai-scheduler.md)) |
| **Workspaces in the browser** | JupyterLab and VS Code through the gateway with signed launch links, per-workspace cookies and idle pause ([guide](docs/workspaces.md)) |
| **Submit without YAML** | `gryvia submit --image ... --gpu 0.5 -- cmd`, plus `gryvia workspace` commands |
| **Native queue scheduler** | `--native-queue-scheduler`: queue guarantees and ceilings with borrowing, atomic gang admission, priority preemption and fractional-GPU accounting, without Kueue ([guide](docs/native-scheduler.md)) |
| **Workload intelligence** | Preflight, training evidence, useful-work cost, inference SLO recommendations, model benchmarking, capacity simulation and sovereign placement, with reviewed, reversible operations ([guide](docs/workload-intelligence.md)) |
| **Operator copilot** | Plain-language questions about jobs, models, datasets and lineage over read-only tools, with your own LLM key |
| **Data catalog, lineage and audit** | Searchable `GryviaDataset`s with markings, dataset → job → model → service lineage, durable audit with CSV export |
| **Scale to zero** | `GryviaInferenceService.spec.scaleToZero`, woken by the LLM gateway on the next request |
| **Slurm on Kubernetes** | Slinky slurm-operator sub-chart, per-tenant partitions, `gryvia submit --sbatch` |

</details>

<details>
<summary><b>GPU servers: drivers, CUDA and the device plugin</b></summary>

On a fresh Ubuntu 22.04/24.04 server with an NVIDIA GPU, one command installs k3s, Gryvia and NVIDIA's GPU Operator
(driver, container toolkit, device plugin, DCGM):

```bash
sudo ./scripts/install-k3s-gpu.sh server
```

On an existing cluster, add `--set nvidia.enabled=true` to the Helm install. Gryvia then registers every GPU node
automatically. It does not install a CNI, Multus or InfiniBand drivers. The checklist for a real machine is in
[docs/gpu-validation.md](docs/gpu-validation.md). Details: [GPU nodes](website/docs/guides/GPU_NODES.md) ·
[Deployment guide](website/docs/guides/DEPLOYMENT_GUIDE.md) ·
[Complete deployment guide](website/docs/guides/COMPLETE_DEPLOYMENT_GUIDE.md).

</details>

<details>
<summary><b>GPU as a Service</b></summary>

Run the cluster as a multi-tenant GPU cloud: the provider (API key or an OIDC admin group) creates `GryviaTenant`s
(namespace `tenant-<name>` with quota and optional NetworkPolicy) and publishes `GryviaGpuSku` prices; tenants sign in
with OIDC and see only their own jobs, usage and catalog; the quota operator meters GPU hours into `GryviaUsageRecord`s.

```bash
gryvia catalog                         # SKUs and hourly rates
gryvia tenant list
gryvia usage --group-by tenant
gryvia invoice --month 2026-09         # estimate: JSON or CSV, no payments
```

Also in the dashboard (Catalog, Usage, Tenants, Invoices) and under `/api/skus`, `/api/tenants`, `/api/usage`,
`/api/invoices`. See [GPU as a Service](website/docs/guides/GPU_AS_A_SERVICE.md) and
[GPU cloud platform](docs/gpu-cloud-platform.md).

</details>

<details>
<summary><b>Physical GPU certification lab</b></summary>

`scripts/gpu-lab/` holds read-mostly probes that run as a one-off Kubernetes Job on a dedicated GPU test cluster, in an
existing namespace you name. They need real GPUs: nothing here has been run on GPU hardware yet, so it certifies
nothing until you attach results. Pick a probe with `GPU_LAB_MODE`:

```bash
GPU_LAB_CONTEXT=lab GPU_LAB_NAMESPACE=gpu-lab GPU_LAB_MODE=cuda bash scripts/gpu-lab/run.sh
GPU_LAB_CONTEXT=lab GPU_LAB_NAMESPACE=gpu-lab GPU_DRA_CLASS=gpu.nvidia.com bash scripts/gpu-lab/dra.sh
```

`cuda` (default), `nccl`, `power`, `transfer` and `diagnostics` are described in
[docs/hardware-certification-roadmap.md](docs/hardware-certification-roadmap.md), together with the DRA probe, the
manual `Physical GPU lab` workflow and the gates still open.

</details>

<details>
<summary><b>Admission, recovery and inference serving</b></summary>

Optional strict tenant Kueue admission, distributed worker spreading and cooperative checkpoint hooks are described in
[docs/admission-recovery.md](docs/admission-recovery.md). Checkpoint hooks require a compatible trainer and persistent
storage.

Explicit GPU/RPS autoscaling targets use custom per-pod HPA metrics, and opt-in Gateway API routing adds weighted
canary traffic and accepted-route promotion gating. Opt-in Prometheus SLO analysis blocks promotion on missing
telemetry and rolls back measured error-rate/p95 breaches. See [docs/inference-serving.md](docs/inference-serving.md).

</details>

---

## Support

A 30-day trial is available on request from sales@zyvor.dev (a paid evaluation Order at no charge); production and any other use needs a paid Order under the Zyvor Production Licence v2.0. If it helps you, you can donate any amount you like: <https://rzp.io/rzp/utwdYh3>. A donation is voluntary and supports development and maintenance. It is not a purchase: it buys no support, SLA, features, priority or license, and it is not tax-deductible (Zyvor AI Labs Private Limited is a company, not a charity). Zyvor Enterprise (supported releases, SLAs, a named contact and enterprise features) is separate: [sales@zyvor.dev](mailto:sales@zyvor.dev).

## Contributing

Contributions are accepted under the same license: see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

**Free, with no order** ([Gryvia Free Use Addendum](FREE-USE-ADDENDUM.md)): evaluate on any number of nodes for 60 days (no production use), or run up to 3 nodes, production included. This applies where other text here says a paid order is needed.

Gryvia is licensed under the [Zyvor Production Licence v2.0](LICENSE) (SPDX: `LicenseRef-Zyvor-Production-2.0`). A 30-day trial is available on request from sales@zyvor.dev (a paid evaluation Order at no charge); production and any other use needs a paid Order under the Zyvor Production Licence v2.0. Buy: [zyvor.dev/buy](https://zyvor.dev/buy).

**Zyvor Enterprise** adds what production teams ask for: supported releases, deployment and upgrade guidance, priority
incident triage, a named technical contact and 24x7 critical intake. Plans and terms:
[docs/SUBSCRIPTION-MODEL.md](docs/SUBSCRIPTION-MODEL.md) ·
[Pricing](https://zyvor.dev/pricing?utm_source=github&utm_medium=gryvia&utm_campaign=readme_license) ·
[Buy / get a quote](https://zyvor.dev/buy) ·
[sales@zyvor.dev](mailto:sales@zyvor.dev).

---

<div align="center">

### Every GPU busy. Every team billed. Five minutes to try.

[![Quickstart](https://img.shields.io/badge/Quickstart-76d13a?style=for-the-badge)](#quickstart)
[![Book a demo](https://img.shields.io/badge/Book_a_demo-0071e3?style=for-the-badge)](https://zyvor.dev/schedule?utm_source=github&utm_medium=gryvia&utm_campaign=readme_footer)
[![30-day PoC](https://img.shields.io/badge/Start_a_30--day_PoC-000000?style=for-the-badge)](https://zyvor.dev/poc?utm_source=github&utm_medium=gryvia&utm_campaign=readme_footer)
[![Pricing](https://img.shields.io/badge/Pricing-1d1d1f?style=for-the-badge)](https://zyvor.dev/pricing?utm_source=github&utm_medium=gryvia&utm_campaign=readme_footer)
[![Contact sales](https://img.shields.io/badge/Contact_sales-2997ff?style=for-the-badge)](mailto:sales@zyvor.dev?subject=Gryvia)
[![Star on GitHub](https://img.shields.io/github/stars/zyvorai/zyvor-gryvia?style=for-the-badge&logo=github&label=Star&color=2997ff)](https://github.com/zyvorai/zyvor-gryvia)

</div>
