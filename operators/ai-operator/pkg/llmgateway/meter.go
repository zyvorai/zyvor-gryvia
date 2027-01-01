// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"sync"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"
)

var usageRecordGVK = schema.GroupVersionKind{Group: "gryvia.io", Version: "v1alpha1", Kind: "GryviaUsageRecord"}

type bucketKey struct {
	tenant, namespace, model string
	// provider is the overflow provider that served the tokens, empty for local models.
	provider string
	hour     int64
}

type bucket struct {
	in, out int64
	cost    float64
	// providerCost is what an overflow provider charges for the tokens.
	providerCost float64
}

// LabelInstance names the gateway process that wrote a token record.
const LabelInstance = "gryvia.io/llm-gateway-instance"

// Meter counts tokens per tenant and model: Prometheus counters, and hourly buckets that Flush writes as
// GryviaUsageRecords of kind tokens. Each gateway process writes its own records (its instance id is part of the
// record name), so replicas and restarted containers never overwrite each other's counts.
type Meter struct {
	mu       sync.Mutex
	buckets  map[bucketKey]*bucket
	instance string
	currency string

	tokens   *prometheus.CounterVec
	requests *prometheus.CounterVec
	rejected *prometheus.CounterVec
	limited  *prometheus.CounterVec

	overflowed, overflowFailed, replays, poolDecisions *prometheus.CounterVec
	disaggregateDecisions                              *prometheus.CounterVec

	duration, ttft, tpot *prometheus.HistogramVec
}

// Instance is a process id for LabelInstance: the pod name and start time, hashed to fit a label value.
func Instance(pod string, start time.Time) string {
	sum := sha256.Sum256([]byte(fmt.Sprintf("%s|%d", pod, start.UnixNano())))
	return hex.EncodeToString(sum[:])[:16]
}

func NewMeter(reg prometheus.Registerer, instance string) *Meter {
	m := &Meter{
		buckets:  map[bucketKey]*bucket{},
		instance: instance,
		currency: "USD",
		tokens: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "gryvia_llm_tokens_total", Help: "Tokens served by the LLM gateway (type input or output)",
		}, []string{"tenant", "model", "type"}),
		requests: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "gryvia_llm_requests_total", Help: "LLM gateway requests by HTTP status code",
		}, []string{"tenant", "model", "code"}),
		rejected: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "gryvia_llm_quota_rejections_total", Help: "Requests refused with 429 because tokensPerDay was used up",
		}, []string{"tenant"}),
		limited: prometheus.NewCounterVec(prometheus.CounterOpts{
			Name: "gryvia_llm_rate_limited_total", Help: "Requests refused with 429 by a per-minute limit (requests or tokens)",
		}, []string{"tenant", "limit"}),
		duration: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "gryvia_llm_request_duration_seconds", Help: "Time from sending a successful request upstream to the end of its reply",
			Buckets: []float64{0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300},
		}, []string{"tenant", "model"}),
		ttft: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "gryvia_llm_time_to_first_token_seconds", Help: "Streamed replies: time to the first event with generated output",
			Buckets: []float64{0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30},
		}, []string{"tenant", "model"}),
		tpot: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "gryvia_llm_time_per_output_token_seconds", Help: "Streamed replies: mean time per output token after the first",
			Buckets: []float64{0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1},
		}, []string{"tenant", "model"}),
	}
	m.overflowed = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: "gryvia_llm_overflow_requests_total", Help: "Requests served by an overflow provider, by reason (cold, unavailable, saturated)",
	}, []string{"tenant", "model", "provider", "reason"})
	m.overflowFailed = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: "gryvia_llm_overflow_failures_total", Help: "Attempts on an overflow provider that did not return a successful reply",
	}, []string{"provider"})
	m.replays = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: "gryvia_llm_idempotent_replays_total", Help: "Requests answered from a stored reply because of a repeated Idempotency-Key (not sent upstream, not billed)",
	}, []string{"tenant"})
	m.poolDecisions = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: "gryvia_llm_pool_decisions_total", Help: "Process-local inference pool routing decisions by outcome",
	}, []string{"decision"})
	m.disaggregateDecisions = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: "gryvia_llm_disaggregate_decisions_total", Help: "Disaggregated inference dispatch decisions, not completion success",
	}, []string{"decision"})
	reg.MustRegister(m.poolDecisions, m.disaggregateDecisions)
	reg.MustRegister(m.replays, m.tokens, m.requests, m.rejected, m.limited, m.duration, m.ttft, m.tpot, m.overflowed, m.overflowFailed)
	return m
}

// PoolDecision counts a fixed routing outcome, never a prompt, key or route identifier.
func (m *Meter) PoolDecision(decision string) {
	m.poolDecisions.WithLabelValues(decision).Inc()
}

func (m *Meter) DisaggregateDecision(decision string) {
	m.disaggregateDecisions.WithLabelValues(decision).Inc()
}

// Request counts a finished request.
func (m *Meter) Request(tenant, model string, code int) {
	m.requests.WithLabelValues(tenant, model, fmt.Sprint(code)).Inc()
}

// Rejected counts a 429.
func (m *Meter) Rejected(tenant string) { m.rejected.WithLabelValues(tenant).Inc() }

// RateLimited counts a 429 from a per-minute limit.
func (m *Meter) RateLimited(tenant, limit string) { m.limited.WithLabelValues(tenant, limit).Inc() }

// Latency observes a successful reply. ttft is 0 for replies that were not streamed.
func (m *Meter) Latency(tenant, model string, total, ttft time.Duration, outputTokens int64) {
	m.duration.WithLabelValues(tenant, model).Observe(total.Seconds())
	if ttft <= 0 {
		return
	}
	m.ttft.WithLabelValues(tenant, model).Observe(ttft.Seconds())
	if outputTokens > 1 && total > ttft {
		m.tpot.WithLabelValues(tenant, model).Observe((total - ttft).Seconds() / float64(outputTokens-1))
	}
}

// IdempotentReplay counts a request answered from a stored reply.
func (m *Meter) IdempotentReplay(tenant string) { m.replays.WithLabelValues(tenant).Inc() }

// OverflowFailed counts an attempt on a provider that did not serve the request.
func (m *Meter) OverflowFailed(provider string) { m.overflowFailed.WithLabelValues(provider).Inc() }

// RecordOverflow adds the tokens of one response served by a provider: the tenant pays the local model's price, and
// the provider's charge is kept next to it.
func (m *Meter) RecordOverflow(k Key, r Route, p OverflowProvider, reason string, in, out int64, now time.Time) {
	m.overflowed.WithLabelValues(k.Tenant, r.Model, p.Name, reason).Inc()
	m.record(k, r, p.Name, float64(max(in, 0))*p.CostInputPer1M/1e6+float64(max(out, 0))*p.CostOutputPer1M/1e6, in, out, now)
}

// Record adds the tokens of one response.
func (m *Meter) Record(k Key, r Route, in, out int64, now time.Time) {
	m.record(k, r, "", 0, in, out, now)
}

func (m *Meter) record(k Key, r Route, provider string, providerCost float64, in, out int64, now time.Time) {
	if in <= 0 && out <= 0 {
		return
	}
	m.tokens.WithLabelValues(k.Tenant, r.Model, "input").Add(float64(max(in, 0)))
	m.tokens.WithLabelValues(k.Tenant, r.Model, "output").Add(float64(max(out, 0)))
	key := bucketKey{tenant: k.Tenant, namespace: k.Namespace, model: r.Model, provider: provider,
		hour: now.UTC().Truncate(time.Hour).Unix()}
	m.mu.Lock()
	defer m.mu.Unlock()
	b := m.buckets[key]
	if b == nil {
		b = &bucket{}
		m.buckets[key] = b
	}
	b.in += max(in, 0)
	b.out += max(out, 0)
	b.cost += float64(max(in, 0))*r.PriceIn/1e6 + float64(max(out, 0))*r.PriceOut/1e6
	b.providerCost += providerCost
}

func (m *Meter) recordName(k bucketKey) string {
	id := fmt.Sprintf("%s|%s|%s|%s|%d", m.instance, k.tenant, k.namespace, k.model, k.hour)
	if k.provider != "" {
		id += "|" + k.provider
	}
	sum := sha256.Sum256([]byte(id))
	return "tokens-" + hex.EncodeToString(sum[:])[:20]
}

// Flush writes every bucket as a usage record (created, or updated while it is open) and drops the buckets of
// finished hours once their record is final. It returns the first error and keeps the failed buckets.
func (m *Meter) Flush(ctx context.Context, c client.Client, now time.Time) error {
	m.mu.Lock()
	snapshot := make(map[bucketKey]bucket, len(m.buckets))
	for k, b := range m.buckets {
		snapshot[k] = *b
	}
	m.mu.Unlock()

	var first error
	for k, b := range snapshot {
		final := !now.UTC().Before(time.Unix(k.hour, 0).Add(time.Hour))
		if err := m.write(ctx, c, k, b, final); err != nil {
			if first == nil {
				first = err
			}
			continue
		}
		if final {
			m.mu.Lock()
			if cur := m.buckets[k]; cur != nil && *cur == b {
				delete(m.buckets, k)
			}
			m.mu.Unlock()
		}
	}
	return first
}

func (m *Meter) write(ctx context.Context, c client.Client, k bucketKey, b bucket, final bool) error {
	name := m.recordName(k)
	start := time.Unix(k.hour, 0).UTC()
	spec := map[string]interface{}{
		"kind": "tokens", "tenant": k.tenant, "model": k.model, "job": "llm:" + k.model, "jobUID": name,
		"gpus": int64(0), "gpuHours": float64(0), "rate": float64(0), "cost": b.cost, "currency": m.currency,
		"inputTokens": b.in, "outputTokens": b.out, "final": final,
		"start": start.Format(time.RFC3339), "end": start.Add(time.Hour).Format(time.RFC3339),
	}
	if k.provider != "" {
		spec["provider"], spec["providerCost"] = k.provider, b.providerCost
	}
	existing := &unstructured.Unstructured{}
	existing.SetGroupVersionKind(usageRecordGVK)
	err := c.Get(ctx, types.NamespacedName{Namespace: k.namespace, Name: name}, existing)
	if errors.IsNotFound(err) {
		obj := &unstructured.Unstructured{Object: map[string]interface{}{"spec": spec}}
		obj.SetGroupVersionKind(usageRecordGVK)
		obj.SetNamespace(k.namespace)
		obj.SetName(name)
		obj.SetLabels(map[string]string{LabelTenant: labelValue(k.tenant), LabelModel: labelValue(k.model),
			"gryvia.io/usage-kind": "tokens", LabelInstance: m.instance})
		return c.Create(ctx, obj)
	}
	if err != nil {
		return err
	}
	if done, _, _ := unstructured.NestedBool(existing.Object, "spec", "final"); done {
		return nil
	}
	existing.Object["spec"] = spec
	return c.Update(ctx, existing)
}

// labelValue keeps a value a valid label (names that pass modelNameRE and tenant names already are).
func labelValue(v string) string {
	if len(v) > 63 {
		v = v[:63]
	}
	return v
}
