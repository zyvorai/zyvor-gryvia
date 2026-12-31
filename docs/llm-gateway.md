# LLM gateway

One OpenAI-compatible endpoint in front of every `GryviaInferenceService` annotated `gryvia.io/llm-model`. Callers
use per-tenant API keys, the gateway routes on the request's `model`, meters tokens into `GryviaUsageRecord`s of kind
`tokens` and refuses requests with HTTP 429 once a `GryviaQuota.spec.tokensPerDay` is used up. It is opt-in.

It runs as `/manager llm-gateway`, a mode of the ai-operator binary (same image), in its own Deployment.

## What is verified and what is not

| Verified | How |
| --- | --- |
| Key authentication, routing by model (own namespace first, then shared), the model rewrite, the Authorization header not being forwarded, `/v1/models` scoped to the key, streaming with `stream_options.include_usage` and usage read from the last SSE chunk, OpenAI error bodies, 400/404/413/502 | Unit tests with `httptest` upstreams (`operators/ai-operator/pkg/llmgateway/llmgateway_test.go`) |
| Hourly token records (create, update while open, final after the hour), 429 | Same tests with a fake client |
| The shared daily counter: two replicas seeing each other's traffic after a sync, no double counting, seeding from today's records, 503 before the first read, the UTC day reset, deleting old counters, 30 concurrent syncs from three replicas losing no tokens | `TestQuotaIsSharedAcrossReplicasAndRejectsWith429` and `TestQuotaSyncsConcurrentReplicasWithoutLosingTokens` (fake client, race detector) |
| Scale to zero: a request for a `ScaledToZero` model sets `gryvia.io/wake-requested` once and is held until the service is ready, then proxied and metered; a `Deploying` service is waited on without a new wake; 503 with `Retry-After` after the cold-start timeout; no upstream call after the caller leaves; `gryvia.io/last-request` throttled per service; services without `scaleToZero` never annotated | `operators/ai-operator/pkg/llmgateway/activator_test.go` (race detector) |
| A real cold start on kind: a stand-in model with `idleSeconds: 60` gets `gryvia.io/last-request`, scales to zero (Deployment at 0, no pods), and the next request through the gateway wakes it, waits, gets 200 and is metered | The "LLM gateway - scale to zero and a cold start through the gateway" step of `.github/workflows/e2e-ml.yml` |
| Key create/list/revoke with tenant scoping, the key shown once and only its hash stored, models and usage routes | `services/api-gateway/tests/test_llm.py` |
| The Playground page: only ready models offered, the key required and checked, a streamed reply with its usage, the conversation resent on the next turn, an error kept out of the next request, curl and Python snippets without the key | `web-ui/src/pages/Playground.test.tsx`, `web-ui/src/lib/playground.test.ts` (vitest) |
| The playground route `POST /api/llm/chat`: forwarding with the caller's key as a bearer token, the key absent from logs and error bodies, streamed and plain replies, a rejected key as 400, 404/429 passed through, 502 when unreachable, validation | `services/api-gateway/tests/test_llm.py` |
| CLI key Secret, hashing, model and usage tables | `cli/src/commands/llm.rs` tests |
| The gateway on a real cluster against a stand-in OpenAI server: key, model list, a chat completion, a streamed one, the usage record and a 429; with two replicas, the shared counter and a 429 from the replica that served no traffic; the playground route through the dashboard's nginx (a chat, a streamed one with usage, a wrong key as 400, an unknown model as 404, both requests metered, a reply that takes 35 s) and the `/playground` page served | The "LLM gateway" step of `.github/workflows/e2e-ml.yml`; the single-replica steps also passed on a single-node k3s host (2026-10-01) |
| A real model engine behind the gateway: llama.cpp's server (CPU) with Qwen2.5-0.5B Instruct as a `GryviaInferenceService`, a chat completion with its real usage, a streamed answer with many content chunks and the usage chunk the gateway asks for, and the tokens metered under the model | The "Real model" step of `.github/workflows/e2e-ml.yml`; passed in kind CI on main ([run 36990962579](https://github.com/zyvorai/gryvia/actions/runs/36990962579), 2026-10-02: 22 streamed content chunks plus the usage chunk) |

| Idempotency keys: a repeat returns the stored reply (streamed too) and is billed once, a different body is 422, a duplicate while the first runs is 409, 5xx/429 are not kept, per-namespace scoping, TTL and size bounds | `operators/ai-operator/pkg/llmgateway/idempotency_test.go` (race detector, `httptest` upstreams) |
| Latency targets: sliding-window quantiles, a slow local model overflowing to a provider within the residency rules, fast models and thin data staying local, faster providers first and slow ones skipped, fallback to local, steering between shared replicas, tracker fed by real request timing | `operators/ai-operator/pkg/llmgateway/latency_test.go` (race detector, `httptest` stand-ins that delay their first token) |

| Rate limits, overflow and residency on a real k3s cluster (Kubeza v1.0.0, December 2026, no GPU) with a stand-in local model that answers 200, 429 or 503 and a stand-in provider: 5 requests a minute gives 200 x5 then 429 with `Retry-After`, an OpenAI `rate_limit_error` body and `gryvia_llm_rate_limited_total{limit="requests"}`; the limit lifts when the `GryviaQuota` is deleted; a local 429 overflows as `saturated` and a 503 as `unavailable`, with `X-Gryvia-Overflow`, the provider name absent from the response and present in the usage record; a model outside every allow rule is not sent out; `gryvia_llm_overflow_requests_total`, the duration histogram and token counters appear | Manual run with `GryviaInferenceService` stand-ins; not part of CI |
| Load test: throughput, TTFT/TPOT/end-to-end percentiles, token counts, error breakdown, the caps (concurrency, requests, duration, tokens, prompt size), one test per namespace with a cooldown, abort when everything fails, quotas applied, scope and auth | `operators/ai-operator/pkg/llmgateway/loadtest_test.go` (race detector, a fake model server with configurable TTFT and token pace); CLI table in `cli/src/commands/llm.rs` tests |

| Not verified | Why |
| --- | --- |
| Overflow against a real external provider | Only stand-ins (unit tests and the cluster run above); no real provider was called |
| Rate limits against a real model server, and latency targets on a cluster | Rate limits ran on a cluster against a stand-in only; latency targets are covered by unit tests (`ratelimit_test.go`, `latency_test.go`) |
| vLLM itself behind the gateway | No GPU in CI. A real engine was run instead: llama.cpp's OpenAI-compatible server on CPU (see the verified row above) |
| The counter under high request rates | One ConfigMap update per replica per second; not load-tested |

## Turning it on

```yaml
llmGateway:
  enabled: true
  replicas: 1
  keyNamespace: gryvia-llm-keys     # created by the chart; holds only the key Secrets
  priceInputPer1M: 0                # default prices per million tokens (annotations override them)
  priceOutputPer1M: 0
  currency: USD
  flushInterval: 5m                 # --flush-interval: how often usage records are written
  quotaRefreshInterval: 30s         # --quota-refresh-interval
  quotaSyncInterval: 1s             # --quota-sync-interval: how often replicas share their token counts
  service: {type: ClusterIP, port: 8080}
```

The chart adds the Deployment and Service `<release>-llm-gateway` in the release namespace, the namespace
`keyNamespace`, and:

| Who | Access |
| --- | --- |
| llm-gateway ServiceAccount (ClusterRole) | get/list/watch `gryviainferenceservices`, `gryviaquotas`, `gryviavectorindexes`; patch `gryviainferenceservices` (scale-to-zero annotations); get/list/create/update `gryviausagerecords` |
| llm-gateway ServiceAccount (Role in keyNamespace) | get/list/watch `secrets` |
| llm-gateway ServiceAccount (Role in the release namespace) | get/list/create/update/delete `configmaps` (the daily token counters) |
| api-gateway ServiceAccount (Role in keyNamespace) | get/list/create/delete `secrets` (key issue and revoke) |

Keep `keyNamespace` dedicated to keys: the api-gateway may create and delete any Secret in it. The namespace has
`helm.sh/resource-policy: keep`, so uninstalling the chart keeps the keys.

The api-gateway learns the key namespace and the gateway URL from `GRYVIA_LLM_KEY_NAMESPACE` and
`GRYVIA_LLM_GATEWAY_URL` (set by the chart).

## Publishing a model

Annotate the inference service. Its `status.endpoint` is the upstream; a service without an endpoint is not routed.

| Annotation | Meaning |
| --- | --- |
| `gryvia.io/llm-model` | The name callers put in `model` (letters, digits, `.`, `_`, `-`; at most 63) |
| `gryvia.io/llm-served-model` | What the upstream calls the model (vLLM `--served-model-name`), when different; the gateway rewrites `model` |
| `gryvia.io/llm-shared` | `"true"`: keys of every namespace may call it; otherwise only keys of the service's namespace |
| `gryvia.io/llm-price-input-per-1m`, `gryvia.io/llm-price-output-per-1m` | Price per million tokens for the usage records |

When two services publish the same model name, a key uses the one in its own namespace, else the first shared one
(by namespace name, then service name; existing shared-route latency preferences still apply). See `examples/llm-gateway/published-model.yaml`.

## Intelligent local inference pools

Enable `llmGateway.poolRouting: true` in Helm (or `--pool-routing=true` on
the gateway). It is disabled by default. The existing key, model authorization,
quota, idempotency, usage and namespace selection paths remain in place.
After the usual model selection, an explicitly annotated anchor service can
route requests among compatible inference services:

| Annotation | Required value |
| --- | --- |
| gryvia.io/llm-routing-pool | Shared pool identifier (model-name syntax, 1–63 chars) |
| gryvia.io/llm-routing-revision | Explicit immutable model/config revision identifier (same syntax) |
| gryvia.io/llm-routing-max-inflight | Maximum concurrent local requests **per service per gateway**, 1–1024 |
| gryvia.io/llm-routing-max-work | Maximum simultaneous estimated work units **per service per gateway**, 1–1,000,000,000 |

See [two single-replica services](../examples/llm-gateway/routing-pool.yaml).
Apply them in the model registry's namespace. All members publishing the same
model for a pool should agree on the pool, immutable revision, served model
name, sharing and pricing; the configured limits may differ. The resolver
chooses the anchor using its normal namespace/model selection, and the pool
only considers compatible members in that selected namespace. Use a new
revision for any image, tokenizer, adapter, model, or prompt-template change.
Do not publish incompatible model versions under one pool identifier.
A malformed anchor configuration returns 503 rather than silently bypassing
the admission limit. Incomplete, stale-generation, deleted or unready
services are not eligible; canaries (including outstanding canary status)
and scale-to-zero cannot participate because their existing routing/activation
semantics would be bypassed.

### Token-aware load and local backpressure

The gateway estimates request work as ceil(serialized JSON bytes / 4) plus
the largest explicit max_tokens or max_completion_tokens (1024 when omitted),
multiplied by max(n, best_of). For classical completion prompt batches, the
output allowance is counted for each prompt; embeddings use request size
only. Numeric hints must be bounded positive integers (output at most
1,048,576 and fanout/batches at most 128). These are **rough work units**,
not tokenizer output, predicted KV bytes, actual GPU memory availability, or
a backend output limit. Set engine context and output limits independently.

Selection minimizes the larger of projected in-flight fraction and projected
work fraction. Both hard limits are checked and reserved **atomically** within
the process before local dispatch; the reservation covers the response stream
and is released on completion, failure or cancellation. If no member fits,
the gateway returns 429 and Retry-After; lack of ready/configured members or
an entirely open circuit returns 503. This local rejection does not
automatically trigger external overflow or replay the request on another
local service. Existing separately configured latency/residency policies
may still route externally before local dispatch, or after an actual upstream
error; the pool does not change those policies.

A member reaching three consecutive upstream transport/429/5xx failures opens
its circuit for 30 seconds. After cooldown, only one probe is admitted until
it completes; a successful reply closes the circuit. Outstanding replies
from before the circuit opened cannot close it. Cancellation does not count
as an engine failure. Pooled local requests do not follow upstream redirects.
No automatic local retry occurs after dispatch.

### Bounded cache locality hints

For chat requests with a sufficiently long, plain leading system/developer
prefix, a successful reply reporting prompt-token usage can mark its service
as a likely warm destination for five minutes. Hints are scoped by the
authenticated key namespace/tenant, selected service namespace, model,
pool, served-model name and explicit revision. They contain only a
process-random keyed digest and service identity (not prompt text), and are
never logged or exported. Tool schemas, adapter requests, user prompts and
multimodal leading messages do not generate hints.

A likely warm service is preferred only when its projected pressure is within
0.15 (15 percentage points) of the least-loaded eligible service; limits,
readiness and the circuit breaker always win. This is service-level
affinity, **not an engine KV-cache lookup or confirmed hit**. It is most useful
with one replica per inference service; a multi-replica ClusterIP can still
send a request to a different pod.

The router retains at most 4,096 service states (idle states can be reclaimed)
and 8,192 LRU affinity entries. The state is process-local: a restart loses
hints and circuit history, and several gateway replicas may each use the
configured limits. Divide a desired aggregate service budget by the number
of gateway replicas, account for requests that bypass the gateway, and retain
backend admission controls. Do not use these limits as a cluster-wide GPU
reservation. No new Kubernetes RBAC is required.

Inspect `gryvia_llm_pool_decisions_total{decision=...}` for pressure/affinity
routing and shedding outcomes (no prompt or route identifier in this metric).
Service readiness comes from its current-generation status, not a synchronous
GPU probe. Live engine-specific KV transfer is not implemented by this policy; see
[native disaggregated inference coordination](disaggregated-inference.md) for
the separate private worker-adapter protocol.

## Keys

A key is `gk-` and random characters. Only its sha256 is stored, in a Secret of `keyNamespace` labelled
`gryvia.io/llm-key=true` with data `hash` and `namespace` and labels `gryvia.io/tenant`, `gryvia.io/llm-key-name`
and `gryvia.io/llm-key-namespace`. The key is shown once, at creation.

```bash
gryvia llm keys create ci -n tenant-alpha --description "CI runs"   # prints the key once
gryvia llm keys list -n tenant-alpha                                # or -A for every namespace
gryvia llm keys delete ci -n tenant-alpha --yes
```

The CLI writes the Secret directly, so it needs create rights on Secrets in `keyNamespace`. Tenant users create keys
through the dashboard ("LLM gateway" page) or `POST /api/llm-keys` instead; the api-gateway only lets them pick one
of their own namespaces. Revoking takes effect as soon as the gateway's informer sees the deletion (seconds).

Vector indexes ([RAG](rag.md)) get keys of their own from the ai-operator: Secrets `<namespace>.index-<name>` with the
label `gryvia.io/llm-key-owner=index`, listed with the tenant's keys. The operator writes them back on its next
reconcile, so suspend or delete the index rather than revoking its key. [Agents](agents.md) get keys the same way:
Secrets `<namespace>.agent-<name>`, label `gryvia.io/llm-key-owner=agent`. The gateway also caches the copies of external
vector-store API keys kept in `keyNamespace` (label `gryvia.io/llm-key=store`); they are not API keys.

## Calling it

```bash
curl http://<release>-llm-gateway.gryvia-system.svc.cluster.local:8080/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"chat","messages":[{"role":"user","content":"Hello"}]}'
```

| Route | Behaviour |
| --- | --- |
| `GET /v1/models` | The models the key may call |
| `POST /v1/chat/completions`, `/v1/completions`, `/v1/embeddings` | Proxied to the model's endpoint; streaming responses are relayed event by event |
| `POST /v1/retrieve` | Nearest chunks of a `GryviaVectorIndex` of the key's namespace; the query embedding is metered (see [RAG](rag.md)) |
| `POST /v1/loadtest` | A bounded load test of a model (see [Load test](#load-test)) |
| `GET /healthz` | No key needed |

Errors use the OpenAI shape `{"error": {"message", "type", "code"}}`: 401 (missing or unknown key), 404 (unknown model
or not visible to the key), 413 (body over `--max-body-bytes`, 16 MiB), 409 and 422 (Idempotency-Key, see below), 429 (tokensPerDay used up), 502 (upstream
unreachable). The `Authorization` header is not forwarded upstream. For streamed chat and completion requests the
gateway sets `stream_options.include_usage` so the final chunk carries the token counts.

The Service is ClusterIP. Expose it with your own Ingress or Gateway and TLS if callers are outside the cluster.

## Playground (through the api-gateway)

The dashboard's **Playground** page (Models → Playground, `/playground`) chats with any ready published model: pick
the model, paste one of your keys (kept in the page's memory only; reloading forgets it), set a system prompt,
temperature, `max_tokens` and streaming, and see each reply's token usage. It shows the current settings as a curl
command or OpenAI Python client code against the gateway, with the key left as `$GRYVIA_LLM_KEY`.

The page calls `POST /api/llm/chat` on the api-gateway with the dashboard session and an LLM key in
the `X-LLM-Key` header. The api-gateway forwards the request to the gateway with that key as the bearer token, so the
key's namespace scoping, token quotas and metering apply as for any other caller. The key is not stored or logged.

```bash
curl -k https://<dashboard>/api/llm/chat -H "Authorization: Bearer $SESSION" -H "X-LLM-Key: $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"chat","messages":[{"role":"user","content":"Hello"}],"temperature":0.2,"max_tokens":64,"stream":true}'
```

The body takes `model`, `messages` (roles `system`, `user`, `assistant`), `temperature` (0 to 2), `max_tokens` and
`stream`; other fields are refused. With `stream: true` the gateway's events are relayed as they arrive. A key the
gateway rejects answers 400 (not 401, which would end the dashboard session); 404, 429 and 503 pass through; other
gateway errors are 502. The route is limited to 30 requests a minute per client. The dashboard is served by the gateway itself, so
there is no proxy timeout in front of the chat routes (this one and agent chats): they stream as the model answers.
Behind an Ingress or Setura, set that proxy's read timeout high enough for them.

## Metering

Prometheus on port 8081 (`/metrics`):

| Metric | Labels |
| --- | --- |
| `gryvia_llm_tokens_total` | `tenant`, `model`, `type` (`input` or `output`) |
| `gryvia_llm_requests_total` | `tenant`, `model`, `code` |
| `gryvia_llm_quota_rejections_total` | `tenant` |
| `gryvia_llm_rate_limited_total` | `tenant`, `limit` (`requests` or `tokens`) |
| `gryvia_llm_idempotent_replays_total` | `tenant` |

Every 5 minutes (`--flush-interval`) each replica writes one `GryviaUsageRecord` per tenant, model and hour in the
key's namespace: `kind: tokens`, `job: llm:<model>`, `gpus: 0`, `start`/`end` the hour, `inputTokens`,
`outputTokens`, `cost` (from the prices) and `final: true` once the hour is over. Records are labelled
`gryvia.io/usage-kind=tokens`. Budgets and chargeback that sum `cost` include them; GPU-hour totals do not change.
A replica that dies loses at most its last 5 minutes of counts.

```bash
gryvia llm usage -n tenant-alpha --group-by day --days 7
gryvia llm usage -A --group-by tenant
```

`GET /api/llm/usage?groupBy=model|tenant|namespace|day&from=&to=` returns the same sums plus each quota's tokens used
today.

## Quotas

Set `tokensPerDay` on a `GryviaQuota`; it applies to keys of the namespaces in `spec.namespaces`, counting input plus
output tokens per UTC day:

```yaml
spec:
  namespaces: [tenant-research]
  tokensPerDay: 2000000
```

The gateway reloads quotas every 30 seconds. Today's counts live in a ConfigMap shared by every replica,
`gryvia-llm-tokens-<YYYY-MM-DD>` in the gateway's namespace (label `gryvia.io/llm-token-counter=true`, data:
namespace to tokens). Every second (`--quota-sync-interval`) each replica adds the tokens it counted since its last
sync, with an optimistic-concurrency update that retries on conflict, and reads back the totals. A request is checked
against those totals plus this replica's tokens not yet synced:

- A replica sees another replica's traffic within about two sync intervals. Over the limit by more than one request
  therefore takes requests in flight or finished in the last couple of seconds on other replicas.
- A request is refused when the count is at or over the limit, so the last request may go over it by its own size.
- The first replica to create a day's ConfigMap seeds it from that day's token records, which covers traffic from
  before the counter existed (for example, an upgrade during the day).
- A restarted replica loses at most its last second of counts; the final sync on shutdown writes them.
- If the counter cannot be read, a replica keeps checking against its last totals plus its own traffic, and logs the
  error. Before the first successful read, keys under a `tokensPerDay` quota get 503.
- Counters older than yesterday are deleted when a new day's counter is created.

## Rate limits

`requestsPerMinute` and `tokensPerMinute` on a `GryviaQuota` limit how fast the keys of its `spec.namespaces` may go,
independently of `tokensPerDay` (a quota may set any of the three):

```yaml
spec:
  namespaces: [tenant-research]
  requestsPerMinute: 120
  tokensPerMinute: 200000
```

- Each limit is a token bucket holding at most one minute's worth, so an idle caller may burst up to the limit.
- Tokens are only known when a reply ends and are charged then. A request is admitted while the token bucket is above
  zero, so requests already in flight can overshoot; later ones wait until the debt is refilled.
- A refused request gets 429 (`rate_limit_error`) with `Retry-After` in seconds, and takes nothing from any bucket.
  Requests refused here do not wake a scaled-to-zero model.
- The buckets live in memory: each replica enforces `limit / replicas` (`--rate-limit-replicas`, set by the chart from
  `llmGateway.replicas`). Together they do not exceed the limit, but uneven load balancing can refuse a caller below
  it, a limit smaller than the replica count allows one request of burst per replica, and a restart refills.

## Latency

For successful replies the gateway exports histograms by `tenant` and `model`:

| Metric | What |
| --- | --- |
| `gryvia_llm_request_duration_seconds` | From sending the request upstream to the end of the reply (a cold start is not counted) |
| `gryvia_llm_time_to_first_token_seconds` | Streamed replies: to the first event with text, reasoning or a tool call |
| `gryvia_llm_time_per_output_token_seconds` | Streamed replies with more than one output token: mean time per token after the first |

```promql
histogram_quantile(0.95, sum by (le, model) (rate(gryvia_llm_time_to_first_token_seconds_bucket[5m])))
```

These are measured at the gateway, so they include the network to the model server.

## Idempotency keys

Send `Idempotency-Key: <1 to 255 printable ASCII characters>` on `POST /v1/chat/completions`, `/v1/completions` or
`/v1/embeddings` to make a retry safe:

```bash
curl .../v1/chat/completions -H "Authorization: Bearer $KEY" -H "Idempotency-Key: order-1042" \
  -H "Content-Type: application/json" -d '{"model":"chat","messages":[{"role":"user","content":"Hello"}]}'
```

| Situation | Result |
| --- | --- |
| First request with the key | Runs and is billed as usual; its reply is kept |
| Same key, same request | The stored status, body and content type are returned with `Idempotent-Replayed: true`. Nothing is sent upstream and nothing is metered, so tokens are billed once. Streamed replies are replayed as the whole event stream |
| Same key, different request | 422 `invalid_request_error`. "Same" means the same path and the same JSON body (key order and whitespace do not matter) |
| Same key while the first request is still running | 409 with `Retry-After: 1`; the retry is not run a second time |
| First request ended with 5xx or 429, or the caller disconnected | Nothing is kept, so a retry runs again |
| First request's reply was over 4 MiB | 409: it completed but is too large to keep; use a new key to run it again |

- Keys are scoped to the API key's namespace, so two tenants may use the same string.
- Retention is bounded: replies are kept `--idempotency-ttl` (24 h) and at most `--idempotency-max-entries` (10000)
  per replica, within 256 MiB in total. When full, the entries closest to expiry go first; running requests are never
  evicted. `--idempotency-max-entries=0` turns the feature off and the header is ignored.
- The store is in memory and **per replica**: a retry that a load balancer sends to another replica, or after a restart,
  runs again. Use a client-side retry that keeps to one replica (session affinity) if that matters, or treat the key
  as a best-effort guard. A replay is a copy of the earlier reply, so it can carry a different `usage` than a fresh
  run would.
- `gryvia_llm_idempotent_replays_total{tenant}` counts replays.

## Overflow to external providers

When a local model cannot serve a request, the gateway can send it to an external OpenAI-compatible endpoint (a
partner's cluster, a hosted API, another Gryvia). Off unless a policy is set (`--overflow-policy-file`, chart
`llmGateway.overflow.policy`):

```yaml
llmGateway:
  enabled: true
  overflow:
    keysSecretName: llm-overflow-keys   # Secret in the release namespace; each data key becomes a file
    policy: |
      {
        "providers": [
          {"name": "partner-eu", "url": "https://inference.partner.example", "region": "eu",
           "apiKeyFile": "/etc/gryvia-overflow-keys/partner-eu",
           "models": {"chat": "vendor/chat-model"},
           "costInputPer1M": 0.20, "costOutputPer1M": 0.60}
        ],
        "allow": [{"namespaces": ["tenant-research"], "models": ["chat"], "regions": ["eu"]}],
        "on": ["cold", "unavailable", "saturated"]
      }
```

| Reason (`on`; empty means all) | When |
| --- | --- |
| `cold` | The model is scaled to zero or deploying: a provider answers at once and the local model is woken meanwhile. If no provider succeeds, the request waits for the local model as usual |
| `unavailable` | The local model cannot be reached, or answers 502, 503 or 504 |
| `saturated` | The local model answers 429 |

- **Residency is default deny.** A request leaves only if an `allow` rule matches its key's namespace, the local model
  and the provider's `region` (`"*"` matches any). The policy is validated at start and unknown fields are refused, so
  a misspelt restriction stops the gateway instead of widening it. Region labels are your declaration; the gateway
  cannot check where a provider runs.
- A provider `url` must be `https`, with no credentials or query. A provider inside your own network that serves plain
  `http` needs `"allowHTTP": true` on that provider; without it the policy is refused at start.
- Providers are tried in order and only a 2xx reply is used; otherwise the caller gets the local answer, never the
  provider's error. Redirects are not followed. The caller's key is not forwarded.
- Failover happens only before anything was written to the caller. A request that timed out locally may have run on
  both sides; only the reply that was returned is metered.
- The caller sees `X-Gryvia-Overflow: <reason>`, not the provider's name. The reply body is the provider's, so it may
  name its model.
- The tenant is billed the local model's price. Records of overflowed tokens carry `provider` and `providerCost`
  (what the provider charges you). `GET /api/llm/usage?groupBy=provider` and the `overflowCost` / `providerCost` sums
  are for administrators. Usage records live in the tenant's namespace: if tenants may read them with `kubectl`, they
  see the provider's name and charge. Gryvia pays no provider; settle with them outside Gryvia.
- `/v1/retrieve` never overflows. The older `intentPolicy.burstURL` ([DRA and intent](dra-and-intent.md)) is separate
  and is **not** covered by these residency rules.
- Metrics: `gryvia_llm_overflow_requests_total{tenant,model,provider,reason}` and
  `gryvia_llm_overflow_failures_total{provider}`. A changed policy restarts the pods; changed key files are read on
  the next request.

## Latency targets

A latency target in the overflow policy (`latencyTargets`) makes observed latency a routing input. It uses the same
measurements as the histograms above, but read inside the gateway: Prometheus quantiles are computed outside the
process and lag by minutes, so each replica keeps the last 256 samples (at most 2 minutes old) per local model and per
provider model and reads a quantile from them for every request.

```json
{
  "providers": [ ... ], "allow": [ ... ],
  "latencyTargets": [
    {"namespaces": ["tenant-research"], "models": ["chat"], "metric": "ttft", "percentile": 95, "maxMs": 800, "minSamples": 20}
  ]
}
```

| Field | Meaning |
| --- | --- |
| `namespaces` | Key namespaces the target applies to (`"*"` for any); required |
| `models` | Local models; empty means all |
| `metric` | `ttft` (streamed replies only, default) or `duration` (whole reply) |
| `percentile` | 1 to 100, default 95 |
| `maxMs` | The limit, in milliseconds |
| `minSamples` | Recent samples needed before the target is enforced (default 20) |

- **Overflow on latency.** If the local model's recent quantile is over `maxMs`, the request goes to an eligible
  provider first (reason `latency`, so `X-Gryvia-Overflow: latency`; it can be listed in `on`). The residency rules
  apply exactly as for the other reasons. Providers whose own observed quantile is over the target, or not better than
  the local one, are skipped; the rest are ordered by observed quantile, unmeasured ones last. If no provider
  answers 2xx the request is served locally. Only one target applies: the first that matches.
- **Replica choice.** When a key's own namespace does not publish the model and several namespaces publish it as
  shared, the replica that meets the target (or has no data yet) with the lowest quantile is used. If every replica
  misses the target the default order stays. A model in the key's own namespace always wins.
- **Recovery.** Samples older than 2 minutes are dropped, so a model that was diverted gets traffic again once its
  samples age out (fewer than `minSamples` means the target is not enforced) and is re-measured.
- Windows are per replica, in memory, and based on the gateway's own timing (so they include the network to the
  model). The target steers new requests; it does not interrupt running ones and is not an SLA guarantee. Replicas
  with little traffic have few samples and enforce nothing.
- Without an overflow policy (`--overflow-policy-file`) there are no targets.
## Load test

`POST /v1/loadtest` (and `gryvia llm loadtest`) drives concurrent chat requests at one model through the gateway and
reports what it saw. It needs a key that may call the model, like any request.

```bash
gryvia llm loadtest chat --concurrency 4 --requests 40 --max-tokens 128      # GRYVIA_LLM_GATEWAY_URL, GRYVIA_LLM_KEY
curl .../v1/loadtest -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"model":"chat","concurrency":4,"requests":40,"durationSeconds":30,"maxTokens":128}'
```

The body takes `model`, `concurrency` (default 1), `requests` (10), `durationSeconds` (30: no new request starts after
it), `maxTokens` (64), `prompt` (a short fixed one) and `stream` (true; without a stream there is no TTFT or TPOT).
The reply has `attempted`, `succeeded`, `failed`, `errors` by HTTP status, `overflowed`, `requestsPerSecond`,
`inputTokens`, `outputTokens`, `outputTokensPerSecond`, and `ttftMs`, `tpotMs` and `e2eMs` as
`{samples, p50, p90, p95, p99, max}` in milliseconds, plus `stopped` (`completed`, `duration`, or `aborted`) and the
`limits` in force. TTFT is the time to the first event with generated output; TPOT is the mean time per output token
after the first; percentiles are nearest-rank over the successful requests.

**Safety caps.** A test over a cap is refused with 400, never trimmed:

| Cap | Default (flag) | Hard ceiling, whatever the flag |
| --- | --- | --- |
| Concurrency | 8 (`--loadtest-max-concurrency`; `0` turns the endpoint off) | 64 |
| Requests per test | 500 (`--loadtest-max-requests`) | 5000 |
| Duration | 1m (`--loadtest-max-duration`) | 10m |
| `max_tokens` per request | 256 (`--loadtest-max-tokens`) | 1024 |
| Prompt | 2000 characters | 2000 |

- Only models the key may call can be tested, and only through this gateway: the endpoint cannot be pointed at any
  other URL.
- One test per namespace at a time and at least 10 s between two tests of a namespace (429 with `Retry-After`); at most
  two tests at once per replica.
- A test whose first 10 requests all fail stops (`aborted`) instead of hammering a broken model.
- Each request has a 1 minute timeout. Requests already started when the duration ends finish, so a test can run up to
  that much longer than `durationSeconds`.
- The requests are real traffic: they are routed, overflowed, rate limited, **billed and metered** under the key, and
  count against its `tokensPerDay` and per-minute limits. A key under its limits is the only guard on cost beyond the
  caps above.
- The load is generated by a gateway replica, so results include the gateway's own overhead and the network between
  the gateway and the model, not between you and the gateway. It does not simulate many users with different prompts.

## Scale to zero

For a model whose service sets `spec.scaleToZero.enabled` ([inference serving](inference-serving.md#scale-to-zero)):

- After each request it proxies (any status below 500), the gateway writes `gryvia.io/last-request` on the service,
  at most once a minute per service and replica (every `idleSeconds / 3` when that is shorter), so a service in use
  is not scaled down.
- A request for a service in phase `ScaledToZero` sets `gryvia.io/wake-requested` (repeated at most every 5 seconds
  while requests wait) and is held, re-reading the services every second, until the phase is no longer
  `ScaledToZero` or `Deploying`. It is then proxied and metered as usual. Requests arriving while the service is
  `Deploying` wait the same way. A refused connection right after the wake-up (the Service's endpoints can trail
  the ready replica) is retried for up to 30 seconds; nothing reached the model, so nothing runs twice.
- If the service is not ready within `coldStartTimeoutSeconds` (default 300), the request gets 503 with
  `Retry-After: 30`. A caller that disconnects while waiting is dropped; the wake-up still goes ahead.

The quota check runs before the wait, so a key over its `tokensPerDay` limit does not wake a model. Keep client and
proxy timeouts above the cold-start time: the api-gateway playground allows 300 seconds.

## Flags

| Flag | Default |
| --- | --- |
| `--listen-address` | `:8080` |
| `--metrics-address` | `:8081` |
| `--key-namespace` | `gryvia-llm-keys` |
| `--price-input-per-1m`, `--price-output-per-1m` | `0` |
| `--currency` | `USD` |
| `--flush-interval` | `5m` |
| `--quota-refresh-interval` | `30s` |
| `--quota-sync-interval` | `1s` |
| `--overflow-policy-file` | none |
| `--pool-routing` | false |
| `--disaggregation-policy-file` | none |
| `--rate-limit-replicas` | `1` (the chart sets `llmGateway.replicas`) |
| `--counter-namespace` | `$POD_NAMESPACE` (the chart sets it) |
| `--idempotency-ttl` | `24h` |
| `--idempotency-max-entries` | `10000` (`0` disables) |
| `--loadtest-max-concurrency`, `--loadtest-max-requests`, `--loadtest-max-duration`, `--loadtest-max-tokens` | `8`, `500`, `1m`, `256` |
| `--max-body-bytes` | 16 MiB |
| `--upstream-timeout` | `10m` |

## Example: load test a model

```bash
# From the CLI (requires GRYVIA_LLM_GATEWAY_URL and GRYVIA_LLM_KEY)
gryvia llm loadtest my-model --concurrency 8 --requests 100 --max-tokens 256 --duration 60
```

This produces a table with p50/p95/p99 latencies and throughput. The requests are real and billed.

