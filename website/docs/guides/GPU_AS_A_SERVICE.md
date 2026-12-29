# GPU as a Service

Run Gryvia as a multi-tenant GPU cloud: you (the **provider**) onboard **tenants**, publish a **catalog** of GPU
SKUs with prices, tenants self-serve GPU workloads in their own isolated namespace, and Gryvia **meters** each
tenant's GPU hours and cost.

:::note What this is, and is not
Costs are **metered estimates** from job run time (GPUs x hours x the SKU's hourly rate). Gryvia generates
**estimate invoices** (a monthly statement per tenant, as JSON or CSV) but does not take payments or issue tax invoices.
It can reserve nodes for a tenant (opt-in, see below). Feed the invoice or usage export to your billing and payment system.
:::

For how this fits next to what a GPU cloud provider supplies (hardware, facilities, provisioning), see
[GPU cloud platform](https://github.com/zyvorai/gryvia/blob/main/docs/gpu-cloud-platform.md).

```
provider (API key / admin group)                tenant user (OIDC token)
  create tenants, publish SKUs                    sees only its own jobs, usage and quotas
        │                                                    │
        ▼                                                    ▼
 GryviaTenant ─▶ namespace tenant-<name> + ResourceQuota + NetworkPolicy
 GryviaGpuSku  (price sheet)  ─┐
 GryviaAIJob   (run time)     ─┴─▶ usage controller ─▶ GryviaUsageRecord ─▶ /api/usage, CSV/JSON, dashboard, CLI
```

## 1. Configure sign-in

Turn on OIDC ([Authentication](./AUTH_AND_TLS.md#single-sign-on)) and make your identity provider put the tenant in
the token: the `org` claim, or the tenant among the `groups`. Optionally list your operators' group in
`apiGateway.oidc.adminGroups`. The API key remains the provider admin.

## 2. Publish the catalog

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaGpuSku
metadata:
  name: h100-80g
spec:
  gpuType: H100
  hourlyRate: 8        # per GPU-hour
  currency: USD
  spotDiscount: 60     # percent, informational
```

### Billing by VRAM

A job can ask for part of a GPU (`gryvia.io/gpu-share`) and for an amount of its memory (`gryvia.io/gpu-memory`, MiB
per GPU). By default only the compute share is billed. A SKU that declares its card's memory can bill differently:

```yaml
spec:
  gpuType: H100
  hourlyRate: 8        # per whole GPU-hour, so 0.1 per GiB-hour here
  memoryGiB: 80        # memory of one GPU
  billingBasis: max    # share (default) | vram | max
```

| `billingBasis` | A job with `gpu-share: "0.25"` and `gpu-memory: "40960"` (40 GiB) on this SKU is billed |
|---|---|
| `share` | 0.25 GPU (the record still reports 40 VRAM GiB) |
| `vram` | 0.5 GPU, the memory fraction |
| `max` | 0.5 GPU, the larger of the two |

- The billed fraction is the record's `effectiveGpus`, so `cost = gpuHours x rate` holds as before and budgets,
  invoices and the billing ledger need no change. Records also carry `vramGiB`, `vramGiBHours` and `billingBasis`.
- `gpu-memory` counts only for a share below 1, which is when the sharing backends apply it; without it the memory
  fraction is the share (or the MIG slice over `memoryGiB`). It is capped at one card.
- A request is billed as declared, not as measured. Whether a job can use more memory than it asked for depends on the
  sharing backend (MPS pinned-memory limit, MIG, or your scheduler's isolation mode); use `vram` only where the limit is
  enforced, otherwise `max`.
- Budget admission forecasts still assume whole GPUs, an upper bound.

Tested with Go, gateway and web-ui unit tests against fake clients; not run on GPUs. The bases were also checked on a
real k3s cluster with no GPU, from usage records the quota-operator produced for jobs whose status was patched to
`Succeeded`: with 80 GiB cards at $10 an hour, a 0.25 share asking for 40 GiB billed 0.25 / 0.5 / 0.5 GPU under
`share` / `vram` / `max` ($10 / $20 / $20 for 4 hours) and a 0.5 share asking for 20 GiB billed 0.5 / 0.25 / 0.5
($20 / $10 / $20); the invoice estimate summed the lines per basis and the records carried `effectiveGpus`, `vramGiB`
and `billingBasis`.

Or `gryvia catalog`, the dashboard **Catalog** page (admin can add and edit), or `POST /api/skus`. With no SKUs at
all, Gryvia prices jobs from a built-in default table so a fresh install still shows costs.

## 3. Onboard a tenant

```yaml
apiVersion: gryvia.io/v1alpha1
kind: GryviaTenant
metadata:
  name: acme
spec:
  displayName: Acme Robotics
  allowedSkus: [h100-80g]      # empty = every enabled SKU
  quotas:
    concurrentGPUs: 8
  networkPolicy:
    isolated: true
```

The tenant controller creates the namespace `tenant-acme` with a ResourceQuota, LimitRange and (when isolated) a
NetworkPolicy. Jobs whose GPU type is not allowed are rejected by the quota operator
(`GpuTypeNotAllowed` / `NoEnabledSku`) wherever a `GryviaQuota` covers the namespace, and the admission webhook denies
such jobs up front with the reason in the error.

## 4. What a tenant sees

A tenant user sees only its own tenant: jobs, workspaces, inference, workflows, tuners, quotas, usage and the
catalog (enabled SKUs, limited to `allowedSkus`). Cluster-wide pages (nodes, network, security, GPU metrics) are
admin-only and answer 403.

## 5. Metering and export

One `GryviaUsageRecord` per job (`usage-<job uid>` in the job's namespace) records GPUs, start, end, GPU hours, rate
and cost. A job that Kueue evicts and admits again gets one record per run (`usage-<job uid>-<n>` after the first), so
queued time is not billed. A running job's record is refreshed every minute; when the job ends it is finalised and never changed again: a validating webhook
(`quotaOperator.usageRecordWebhook.enabled`) rejects edits to the `spec` of a finished record. Deleting and recreating
a record is not blocked.

```bash
gryvia usage --group-by tenant
gryvia usage --tenant acme --from 2026-09-01 --to 2026-09-30 --group-by day -o csv
curl -H "Authorization: Bearer $TOKEN" "https://<gateway>/api/usage/export?format=csv&tenant=acme"
```

The dashboard **Usage** page shows the same numbers with export buttons.

## 6. Monthly invoices (estimates)

An invoice is computed on demand from the month's usage records: one line per SKU with GPU hours, rate and amount, a
subtotal, and an `estimate` status (with `open: true` while jobs are still running). Nothing is stored; the same
records always give the same invoice. Tenants only ever see their own.

```bash
gryvia invoice --month 2026-09
gryvia invoice --tenant acme --month 2026-09 -o csv
curl -H "Authorization: Bearer $TOKEN" "https://<gateway>/api/invoices/acme/2026-09?format=csv"
```

The dashboard **Invoices** page shows the same statements with CSV and JSON download.

## Payments

Gryvia does not process payments. Take the CSV/JSON invoice into your billing system, or poll
`/api/invoices?month=YYYY-MM` from it, and let that system charge the tenant. As a provider-neutral seam an admin can
`POST /api/invoices/{tenant}/{month}/send` to push the invoice JSON, HMAC-signed, to the URL in
`GRYVIA_INVOICE_WEBHOOK_URL` (off unless set). A Stripe-style integration needs a provider decision and is not built.

## Budgets, reservations and tenant RBAC (opt-in)

- **Budgets** are computed from the metered usage records (`GryviaBudget`, `GryviaQuota.spec.budget`). With
  `aiOperator.admissionGate=true` a job whose forecast cost would push a hard budget over its limit is rejected before
  anything is created.
  A blocking budget refuses new and queued jobs; running jobs are not stopped, so spend can pass the limit. The Budgets
  page shows a burn-down (actual remaining per day, plus a labelled forecast).
- **Cost before submit:** the Submit Job page, the new-workspace dialog and `gryvia submit --dry-run` show the estimated
  rate, and budget and quota headroom. A workspace has no total and is not metered.
- **Reservations** (`quotaOperator.reservations=true`) taint and label nodes for the owning tenant; the owner's jobs opt in with
  the annotation `gryvia.io/reservation`.
- **Tenant RBAC** (`quotaOperator.tenantRbac=true`) gives each tenant's members Kubernetes access to their own namespace only.

Details, semantics and limits: [docs/gpuaas-completion.md](https://github.com/zyvorai/gryvia/blob/main/docs/gpuaas-completion.md).

## Limits

- Estimates only; restarted, preempted or spot jobs are metered by wall-clock time.
- Enforcement needs a `GryviaQuota` covering the tenant namespace; a namespace without one is not enforced.
- Admission checks (allowed GPU types, per-job GPU limit, the tenant's allowed SKUs) run when a job is created and
  fail open: if the quotas cannot be read, the job is admitted and the quota operator's reactive enforcement rejects
  it shortly after. Only new jobs are checked, never updates. Concurrent-job limits are enforced reactively; budgets are
  also checked before creation when `aiOperator.admissionGate` is on (off by default), from estimates.
- Verified with unit tests and fake clusters; it has not yet run against a real identity provider or GPUs.
