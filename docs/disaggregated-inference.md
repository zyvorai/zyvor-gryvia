# Native prefill/decode coordination

Gryvia includes a gateway-integrated coordinator and a worker-side lease
book for private, text-only disaggregated chat inference. It does **not**
implement a vLLM/TensorRT-LLM KV connector, GPU kernel, RDMA transport,
or worker deployment controller. Operators must supply engine adapters
implementing the contract below and configure their real peer transport.
The HTTP control protocol does not carry raw KV tensors.

## Enable and publish a private route

Prepare the engine adapters first. Configure the gateway using an
administrator-controlled policy file, for example
[policy.json](../examples/disaggregated-inference/policy.json):

```sh
helm upgrade gryvia ./helm/gryvia -n gryvia-system --reuse-values \
  --set llmGateway.enabled=true \
  --set-file llmGateway.disaggregationPolicy=examples/disaggregated-inference/policy.json
```

The standalone flag is `--disaggregation-policy-file`. The example URLs
are placeholders for **adapter** Services, not vLLM's standard API.
The example budgets and link rate are illustrative; benchmark the actual
engine/model layout, KV block rounding, cache capacity, and peer fabric.
HTTPS is the default requirement; HTTP needs an explicit per-worker
allowHTTP setting and a private protected network. The configuration has
no user-provided URL, no provider discovery and no caller credentials.

Annotate an existing private published GryviaInferenceService:

```sh
kubectl -n ml-serving annotate gryviainferenceservice chat \
  gryvia.io/llm-model=chat \
  gryvia.io/llm-served-model=/models/chat-assistant \
  gryvia.io/llm-disaggregated-pool=chat-pd \
  gryvia.io/llm-disaggregated-revision=chat-v3
```

The route must have a published endpoint to be visible as usual, but the
coordinator uses only configured worker adapter origins for the request.
Do not use shared models, canary traffic, scale-to-zero, or the ordinary
routing pool on this route. Ensure one private publication per model in the
namespace. The gateway requires the authenticated key namespace to match
and rejects invalid, disabled or incompatible disaggregation with 503
rather than sending to the normal endpoint. Existing key quotas,
idempotency, model name rewriting, final response usage and SSE relay
remain in the gateway. RAG embeddings cannot use this route.

## Worker inventory and pair reservations

The coordinator polls configured adapters every five seconds (16 concurrent
polls, two second timeout per inventory request). Inventory must include an
exact worker identity, namespace/pool/model/revision, role, ready flag,
observation timestamp, available slots, free tokens, free KV bytes, and
queue delay. Invalid, mismatched, expired (>20s), or missing observations
are not usable. The configuration has hard bounds on pools, workers and
links and rejects repeated origin URLs.

For each request, the coordinator:

1. Validates text-only chat with a positive explicit max_tokens or
   max_completion_tokens, single completion (n/best_of=1), no tools,
   adapters or multimodal messages.
2. Estimates provisional prompt tokens as the serialized request byte count
   plus configured template overhead. Derives KV-byte reservations from
   the operator's KVBytesPerToken and prompt/output budget. This is a
   bounded proxy, not a tokenizer or measured GPU memory. The adapter must
   calculate actual tokenization and KV layout and reject demand outside
   its reservation.
3. Filters current inventory by tokens, bytes, slots and cleanup quarantine,
   and atomically reserves both workers in the same gateway process.
4. Uses the existing disaggregate pair planner to minimize queue delay
   plus declared transfer latency and KV/declared bandwidth, subject to the
   configured maximum. RequireRDMA excludes all TCP links. Link
   characteristics are administrator-supplied estimates, not live
   measurements or proof of RDMA connectivity.
5. Calls prefill once, validates the opaque ticket, then calls the selected
   decode adapter once. The decoder returns a normal OpenAI JSON or SSE
   response; the gateway passes it through and meters reported usage.
6. Holds both budgets until the response closes, cancellation or absolute
   lease expiry. Attempts idempotent cleanup on both adapters, using a
   bounded independent context. Failed cleanup quarantines the affected
   worker until lease expiry, even after a fresh inventory observation.

429 indicates no suitable pair under the declared capacity/transfer budget;
503 indicates unavailable inventory/configuration; 502 indicates stage
failure or invalid transfer ticket. No request is automatically replayed,
diverted to another local model or sent to an external provider after a
disaggregated request is selected. The gateway exports
gryvia_llm_disaggregate_decisions_total with bounded dispatch outcomes
(decode_accepted means headers accepted, not completed generation).

## Adapter contract (HTTP control plane)

The following endpoints are Gryvia-specific and must be implemented by an
engine adapter, **not** sent to a standard engine's OpenAI port. Go wire
structures live in pkg/disaggregate/transport.go and coordinator.go. All
control requests are JSON. Reject untrusted callers using network policy
and mutual authentication at the adapter/transport layer; this first
coordinator does not distribute client certificates or API keys. Workers
must never interpret transfer tokens as URLs or connect to endpoints from
untrusted request data.

| Endpoint | Request | Response |
| --- | --- | --- |
| GET /v1/gryvia/worker | no body | 200, Inventory JSON |
| POST /v1/gryvia/prefill | PrefillRequest | 200, Ticket JSON |
| POST /v1/gryvia/decode | DecodeRequest | 2xx, OpenAI JSON or SSE |
| POST /v1/gryvia/release | StageLease | 2xx after idempotent cleanup; otherwise failure |

Inventory JSON fields: namespace, pool, model, revision, workerID, role,
ready, observedAt (RFC3339), freeTokens, freeKVBytes, availableSlots,
queueMillis. Values must be authoritative per worker, not node averages.

Every stage has a StageLease envelope containing the same scope, a random
128-bit requestID (hex), prefillID, decodeID, transport, expiresAt, and demand
(promptTokens, decodeTokens, promptKVBytes, decodeKVBytes). PrefillRequest
also contains the original rewritten OpenAI request object; it must
compute prefill only, reserve actual engine resources, and return a Ticket
with matching scope/requestID/worker pair/transport, transferToken (opaque
string, up to 4096 bytes), actual promptTokens, actual KVBytes and expiresAt.
Ticket expiry must not exceed the lease. Report actual values within the
coordinator reservation or reject. The prefill result is not a client
completion.

DecodeRequest contains the exact lease, ticket, and request. The adapter
must verify ticket binding, expiry, integrity, one-time consumption, model
revision and scope; resolve the named prefill peer through its own trusted
configuration; reserve the actual prompt+full permitted output KV resources;
import/attach KV over the configured real connector; and generate exactly
one completion. A transfer token is a connector-specific opaque reference,
not a cache key, path or credential to expose to clients. Use the same
lease expiry and release engine resources on completion, cancellation or
deadline. Reject replay, and validate again even if the coordinator validated
the ticket. A 2xx response should have application/json or text/event-stream
Content-Type and final OpenAI usage for normal gateway accounting.

Release must be safe before or after either stage, even if a stage was
never started. Actually cancel/clean up engine work and KV allocations before
returning success. Every engine adapter must enforce absolute expiry even
when the gateway crashes; the gateway's quarantine relies on that contract.

### Worker-side native lease book

pkg/disaggregate/leasebook.go provides a concurrent, bounded Go helper
for an adapter process. NewLeaseBook binds a book to a single worker
scope/role/limits. Acquire validates the full stage lease, actual measured
stage token/KV demand, capacity, expiry and one-time request ID. The decode
demand must include prompt plus full output. Release fences even a delayed
stage whose request ID has not arrived yet. Released IDs remain tombstones
until expiry; records are bounded to 8192. Inventory returns current book
headroom. Adapters must additionally clamp it to measured engine capacity,
cancel expired engine work and implement connector-specific ticket integrity
and consumption. The book is shared by all gateway replicas reaching the
same adapter process; it is not a distributed database or an engine allocator.

## Deployment boundaries

- The coordinator's reservation state is gateway-process-local. Multiple
  gateway replicas can observe the same inventory; engine-side atomic
  capacity fences are mandatory for correctness.
- Use dedicated identity-stable adapters (one worker/Service endpoint per
  configured origin), not a load-balanced Service over unrelated KV engines.
  Changing worker topology requires a policy update/restart; worker
  availability and capacity update dynamically via inventory.
- Model weights, compute topology, link values and actual KV layouts are
  not discovered from raw engines by this version. No Kubernetes RBAC
  changes are needed; no new engine deployments are created automatically.
- The native coordinator, HTTP contract and lease book have simulated test
  coverage. Real adapters, RDMA/CUDA transport validation, GPU memory safety,
  load benchmarks and multi-gateway fault testing remain necessary.
