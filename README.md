<div align="center">

<img src="docs/assets/hero.svg" width="100%" alt="Gryvia: schedule AI work on shared GPUs. A Kubernetes platform to train, fine-tune and serve.">

<p align="center"><b>Stop hand-tuning who gets which GPU: submit the job, let operators place, meter and bill it.</b></p>

[![Release](https://img.shields.io/github/v/release/zyvorai/zyvor-gryvia?label=release&color=0071e3)](https://github.com/zyvorai/zyvor-gryvia/releases)
[![License: Zyvor Production Licence v2.0](https://img.shields.io/badge/license-Zyvor_Production_Licence_v2.0-0071e3)](LICENSE)

[Quickstart](#quickstart) &nbsp;·&nbsp; [Website](https://zyvorai.github.io/zyvor-gryvia/) &nbsp;·&nbsp; [Documentation](website/docs/intro.md) &nbsp;·&nbsp; [Changelog](CHANGELOG.md)

</div>

Gryvia is a Kubernetes platform for teams that share GPUs: submit training, fine-tuning and inference jobs, and it places them, applies tenant quotas and meters the use. It is alpha ([what works today](#what-works-today)).

## Quickstart

Try it with no GPUs. You need [kind](https://kind.sigs.k8s.io) with a container runtime, `kubectl` and Helm.

```bash
git clone https://github.com/zyvorai/zyvor-gryvia && cd zyvor-gryvia
./scripts/kind-demo.sh
```

The script creates a local kind cluster, installs Gryvia, loads **fictional** demo data, port-forwards the dashboard and opens https://localhost:8443. Sign in as `admin` / `Admin@321`. That is a well-known lab key: set your own (`auth.apiKey`) before sharing an install. See [Authentication and TLS](website/docs/guides/AUTH_AND_TLS.md). The images published from `main` are `linux/amd64` only; on an arm64 host the script builds them from your checkout instead (needs docker).

<a id="install-on-your-cluster"></a>

**On your cluster** (Kubernetes 1.30+ and Helm):

```bash
helm install gryvia oci://ghcr.io/zyvorai/charts/gryvia \
  --namespace gryvia-system --create-namespace \
  --set auth.apiKey='a-long-random-secret'
```

<a id="install-the-cli"></a>
<a id="submit-without-yaml"></a>

**The CLI** `gryvia` is attached to [releases](https://github.com/zyvorai/zyvor-gryvia/releases) for Linux (amd64, arm64) and macOS (arm64). To build it from the checkout with Rust instead:

```bash
(cd cli && cargo install --path .)
gryvia -n gryvia-system submit --file examples/training/simple-pytorch-training.yaml
gryvia -n gryvia-system list jobs
```

The example requests storage from a StorageClass named `vast-fast`; edit or remove that line unless you have one. More: [install, test and submit without YAML](docs/try-it.md).

<a id="why-gryvia"></a>

## What you get

<table>
<tr>
<td width="50%" valign="top">

**Placement**<br>
The ai-operator filters and scores nodes on GPU type, RDMA/SR-IOV, NVLink/NVSwitch, free GPUs and memory, and records its choice in the job status. [Scheduling](website/docs/guides/SCHEDULING.md)
A waiting job says why, and what would unblock it where the cluster shows that. [API](website/docs/developer-guide/api-reference.md#jobs)

</td>
<td width="50%" valign="top">

**Your scheduler**<br>
Built-in placement by default, or opt in to [KAI Scheduler](docs/kai-scheduler.md), [Kueue](docs/kueue-integration.md) or the alpha [native queue scheduler](docs/native-scheduler.md).

</td>
</tr>
<tr>
<td width="50%" valign="top">

**Sharing and gangs**<br>
`--gpu 0.5` shares a GPU (needs the native queue scheduler or KAI), `--mig` takes a MIG slice and `--nodes` starts a multi-node job. [How](docs/try-it.md#submit-without-yaml)

</td>
<td width="50%" valign="top">

**Workspaces**<br>
JupyterLab and VS Code in the browser through the gateway, with idle pause (opt-in). [Workspaces](docs/workspaces.md) · [Launch gallery](docs/launch-gallery.md)

</td>
</tr>
<tr>
<td width="50%" valign="top">

**Multi-tenant GPU cloud**<br>
Tenants with their own namespaces, quotas and budgets, a GPU price catalog, GPU-hour metering and estimate invoices. [GPU as a Service](website/docs/guides/GPU_AS_A_SERVICE.md)
A cost estimate before you submit, and budget burn-down. Idle GPUs can be warned about and reclaimed (opt-in, needs DCGM telemetry; [how](docs/idle-autostop.md)).

</td>
<td width="50%" valign="top">

**Models and serving**<br>
Model evaluation, inference serving and an LLM gateway with rate limits and overflow. [Serving](docs/inference-serving.md) · [LLM gateway](docs/llm-gateway.md)

</td>
</tr>
</table>

<a id="architecture"></a>

## How it works

![Operators place the work; Kubernetes runs it](docs/ux/readme-how-it-works.jpg)

One cluster is managed per install; opt-in federation dispatches and fails over work across clusters through Kueue MultiKueue ([federation failover](docs/federation-failover.md)). Details: [architecture and core components](docs/architecture.md).

## Documentation

| Topic | Pages |
|---|---|
| Start | [Documentation](website/docs/intro.md) · [Install and test](docs/try-it.md) · [Deployment guide](website/docs/guides/DEPLOYMENT_GUIDE.md) · [GPU nodes](website/docs/guides/GPU_NODES.md) |
| Operate | [Workload intelligence](docs/workload-intelligence.md) · [Admission and recovery](docs/admission-recovery.md) · [Billing ledger](docs/billing-ledger.md) · [GPU validation checklist](docs/gpu-validation.md) |
| Design | [Architecture](docs/architecture.md) · [GPU cloud platform](docs/gpu-cloud-platform.md) · [Roadmap](website/docs/guides/ROADMAP.md) · [Hardware certification](docs/hardware-certification-roadmap.md) |

## What works today

Gryvia is alpha: the API is `gryvia.io/v1alpha1` and may change. Most checks are unit tests against fake clients, CI on kind or k3s without GPUs (some with simulated GPUs) and eBPF load tests on Linux. Nothing has been verified on real GPU, RDMA or InfiniBand hardware unless a page says so, and performance figures are design targets, not measured results. See the [roadmap](website/docs/guides/ROADMAP.md) and the [changelog](CHANGELOG.md).

<a href="https://www.nvidia.com/en-us/startups/"><img src="https://raw.githubusercontent.com/zyvorai/.github/f6458e5588d4b470199fd32dc8a45fe785273d02/profile/assets/nvidia-inception.svg" width="180" alt="NVIDIA Inception Program"></a>

Zyvor AI Labs is a member of [NVIDIA Inception](https://www.nvidia.com/en-us/startups/).

## Contributing

Contributions are accepted under the same license: see [CONTRIBUTING.md](CONTRIBUTING.md).

## Licence

**Free** on up to 3 nodes for your own use, production included.\
**Free to evaluate** for 60 days on any number of nodes (not for production).\
**Anything else** needs a paid order: [pricing](https://zyvor.dev/pricing) · sales@zyvor.dev

Source-available under the [Zyvor Production Licence v2.0](LICENSE) with the
[Free Use Addendum](FREE-USE-ADDENDUM.md). Those files are the terms; this is a summary.
Earlier releases keep the licence they shipped with.
