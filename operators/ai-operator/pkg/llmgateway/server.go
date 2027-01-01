// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/disaggregate"
)

// Source supplies the key index and the published models (backed by an informer cache in the gateway).
type Source interface {
	Keys(ctx context.Context) (map[string]Key, error)
	Routes(ctx context.Context) ([]Route, error)
}

// QuotaChecker is the part of Quotas the handler uses.
type QuotaChecker interface {
	Check(ctx context.Context, ns string, now time.Time) (bool, string, int64, int64, error)
	Add(ns string, tokens int64, now time.Time)
}

// DisaggregateDispatcher is an explicitly configured private worker coordinator.
type DisaggregateDispatcher interface {
	Dispatch(context.Context, disaggregate.Scope, string, []byte) (*http.Response, error)
}

// Gateway is the OpenAI-compatible HTTP handler.
type Gateway struct {
	Source  Source
	Meter   *Meter
	Quotas  QuotaChecker
	Client  *http.Client
	Now     func() time.Time
	MaxBody int64
	// Indexes serves POST /v1/retrieve; nil leaves it 404.
	Indexes IndexSource
	// Activator wakes scale-to-zero services and records their traffic; nil disables both.
	Activator Activator
	// WakePoll is how often a held request re-reads the routes (default 1s).
	WakePoll time.Duration
	// Intent rewrites models from prompt shape and optional burst-to-external when local GPUs are saturated.
	Intent IntentPolicy
	// Overflow sends requests a local model cannot serve to external providers, within its residency rules.
	Overflow *OverflowPolicy
	// Idempotency replays the stored reply of a repeated request that carries an Idempotency-Key header; nil
	// ignores the header.
	Idempotency *IdempotencyStore
	// Latency holds recent latency samples for the latency targets of the overflow policy; nil disables them.
	Latency *LatencyTracker
	// LoadTest serves POST /v1/loadtest, a bounded load test of a model through this gateway; nil leaves it 404.
	LoadTest *LoadTester
	// Pools enables process-local, explicitly opted-in inference service routing.
	Pools        *PoolRouter
	Disaggregate DisaggregateDispatcher

	wakes, touches throttle
}

const (
	defaultMaxBody     = 16 << 20
	maxBufferedReply   = 64 << 20
	maxSSELine         = 4 << 20
	openAIErrorInvalid = "invalid_request_error"
)

var proxied = map[string]bool{"/v1/chat/completions": true, "/v1/completions": true, "/v1/embeddings": true}

func (g *Gateway) now() time.Time {
	if g.Now != nil {
		return g.Now()
	}
	return time.Now()
}

// ServeHTTP serves /healthz, GET /v1/models and POST to the proxied routes.
func (g *Gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.URL.Path == "/healthz" {
		w.WriteHeader(http.StatusOK)
		return
	}
	key, ok := g.authenticate(w, r)
	if !ok {
		return
	}
	switch {
	case r.URL.Path == "/v1/models" && r.Method == http.MethodGet:
		g.models(w, r, key)
	case proxied[r.URL.Path] && r.Method == http.MethodPost:
		if !g.withIdempotency(w, r, key, func(w http.ResponseWriter, r *http.Request) { g.proxy(w, r, key) }) {
			g.proxy(w, r, key)
		}
	case r.URL.Path == "/v1/loadtest" && r.Method == http.MethodPost && g.LoadTest != nil:
		g.loadtest(w, r, key)
	case r.URL.Path == "/v1/retrieve" && r.Method == http.MethodPost && g.Indexes != nil:
		g.retrieve(w, r, key)
	default:
		WriteError(w, http.StatusNotFound, openAIErrorInvalid, "unknown route "+r.Method+" "+r.URL.Path)
	}
}

// WriteError writes an OpenAI-style error body.
func WriteError(w http.ResponseWriter, status int, typ, msg string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]interface{}{"error": map[string]interface{}{"message": msg, "type": typ, "code": status}})
}

func (g *Gateway) authenticate(w http.ResponseWriter, r *http.Request) (Key, bool) {
	raw := strings.TrimSpace(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
	if raw == "" || raw == r.Header.Get("Authorization") {
		WriteError(w, http.StatusUnauthorized, "authentication_error", "missing bearer token")
		return Key{}, false
	}
	keys, err := g.Source.Keys(r.Context())
	if err != nil {
		WriteError(w, http.StatusServiceUnavailable, "api_error", "keys are not available yet")
		return Key{}, false
	}
	k, ok := keys[HashKey(raw)]
	if !ok {
		WriteError(w, http.StatusUnauthorized, "authentication_error", "invalid API key")
		return Key{}, false
	}
	return k, true
}

func (g *Gateway) models(w http.ResponseWriter, r *http.Request, k Key) {
	routes, err := g.Source.Routes(r.Context())
	if err != nil {
		WriteError(w, http.StatusServiceUnavailable, "api_error", "models are not available yet")
		return
	}
	data := []map[string]interface{}{}
	for _, rt := range visible(routes, k) {
		data = append(data, map[string]interface{}{"id": rt.Model, "object": "model", "owned_by": rt.Namespace})
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]interface{}{"object": "list", "data": data})
}

// Usage is the token count of a response.
type Usage struct {
	PromptTokens     int64 `json:"prompt_tokens"`
	CompletionTokens int64 `json:"completion_tokens"`
}

// readBody decodes a JSON object request body of at most MaxBody bytes into v, writing the error reply on failure.
func (g *Gateway) readBody(w http.ResponseWriter, r *http.Request, v interface{}) bool {
	limit := g.MaxBody
	if limit <= 0 {
		limit = defaultMaxBody
	}
	raw, err := io.ReadAll(io.LimitReader(r.Body, limit+1))
	if err != nil || int64(len(raw)) > limit {
		WriteError(w, http.StatusRequestEntityTooLarge, openAIErrorInvalid, fmt.Sprintf("request body over %d bytes", limit))
		return false
	}
	if err := json.Unmarshal(raw, v); err != nil {
		WriteError(w, http.StatusBadRequest, openAIErrorInvalid, "request body is not a JSON object")
		return false
	}
	return true
}

// allowed checks the key's token quota, writing the 429 or 503 reply when the request may not proceed.
func (g *Gateway) allowed(w http.ResponseWriter, r *http.Request, k Key, model string) bool {
	if g.Quotas == nil {
		return true
	}
	ok, quota, perDay, used, err := g.Quotas.Check(r.Context(), k.Namespace, g.now())
	if err != nil {
		WriteError(w, http.StatusServiceUnavailable, "api_error", "cannot read the token quota")
		return false
	}
	if !ok {
		g.Meter.Rejected(k.Tenant)
		g.Meter.Request(k.Tenant, model, http.StatusTooManyRequests)
		WriteError(w, http.StatusTooManyRequests, "rate_limit_error",
			fmt.Sprintf("quota %s: %d of %d tokens per day used", quota, used, perDay))
		return false
	}
	if rl, limited := g.Quotas.(RateLimiter); limited {
		if d := rl.Allow(k.Namespace, g.now()); !d.OK {
			g.Meter.RateLimited(k.Tenant, d.Limit)
			g.Meter.Request(k.Tenant, model, http.StatusTooManyRequests)
			w.Header().Set("Retry-After", strconv.FormatInt(int64(d.RetryAfter/time.Second), 10))
			WriteError(w, http.StatusTooManyRequests, "rate_limit_error",
				fmt.Sprintf("quota %s: the limit of %d %s per minute is used up", d.Quota, d.PerMinute, d.Limit))
			return false
		}
	}
	return true
}

func (g *Gateway) client() *http.Client {
	if g.Client != nil {
		return g.Client
	}
	return http.DefaultClient
}

func (g *Gateway) proxy(w http.ResponseWriter, r *http.Request, k Key) {
	var body map[string]interface{}
	if !g.readBody(w, r, &body) {
		return
	}
	model, _ := body["model"].(string)
	if model == "" {
		WriteError(w, http.StatusBadRequest, openAIErrorInvalid, "model is required")
		return
	}
	rawForIntent, _ := json.Marshal(body)
	resolved := g.Intent.ResolveModel(model, rawForIntent)
	routes, err := g.Source.Routes(r.Context())
	if err != nil {
		WriteError(w, http.StatusServiceUnavailable, "api_error", "models are not available yet")
		return
	}
	route, ok := g.pickRoute(routes, k, resolved, g.now())
	if !ok && resolved != model {
		route, ok = g.pickRoute(routes, k, model, g.now())
		resolved = model
	}
	if !ok {
		g.Meter.Request(k.Tenant, model, http.StatusNotFound)
		WriteError(w, http.StatusNotFound, openAIErrorInvalid, fmt.Sprintf("model %q does not exist or is not available to this key", model))
		return
	}
	if !g.allowed(w, r, k, resolved) {
		return
	}
	disaggregated := route.disaggregated()
	if disaggregated && (g.Disaggregate == nil || route.Namespace != k.Namespace || route.Shared ||
		!route.PoolSafe || route.ScaleToZero || route.Pool != "" ||
		!modelNameRE.MatchString(route.DisaggregatePool) || !modelNameRE.MatchString(route.DisaggregateRevision)) {
		g.Meter.DisaggregateDecision("invalid_route")
		g.Meter.Request(k.Tenant, model, http.StatusServiceUnavailable)
		WriteError(w, http.StatusServiceUnavailable, "api_error", "disaggregated route is unavailable or incompatible")
		return
	}
	var work int64
	poolEnabled := g.Pools != nil && route.Pool != ""
	if poolEnabled {
		if !route.poolConfigured() {
			g.Meter.PoolDecision("invalid_pool")
			g.Meter.Request(k.Tenant, model, http.StatusServiceUnavailable)
			WriteError(w, http.StatusServiceUnavailable, "api_error", "invalid inference routing pool configuration")
			return
		}
		work, err = workEstimate(r.URL.Path, rawForIntent, body)
		if err != nil {
			g.Meter.PoolDecision("invalid_work")
			g.Meter.Request(k.Tenant, model, http.StatusBadRequest)
			WriteError(w, http.StatusBadRequest, openAIErrorInvalid, err.Error())
			return
		}
	}
	woke := route.Waking()
	burst := false
	if woke && g.Intent.AllowBurst(resolved) {
		burst = true
		woke = false
	}

	stream, _ := body["stream"].(bool)
	if burst {
		body["model"] = resolved
	} else {
		body["model"] = route.ServedModel
	}
	if stream && r.URL.Path != "/v1/embeddings" {
		opts, _ := body["stream_options"].(map[string]interface{})
		if opts == nil {
			opts = map[string]interface{}{}
		}
		opts["include_usage"] = true
		body["stream_options"] = opts
	}
	// A cold local model: try an allowed provider first and warm the local one meanwhile.
	var provider OverflowProvider
	var overflowed string
	var resp *http.Response
	var started time.Time
	if woke {
		if ps := g.Overflow.eligible(k.Namespace, route.Model, OverflowCold); len(ps) > 0 {
			began := g.now()
			if pr, p, served := g.overflow(r.Context(), r.URL.Path, r.Header.Get("Accept"), body, route.Model, ps); served {
				g.wake(route)
				resp, provider, overflowed, started, woke = pr, p, OverflowCold, began, false
			}
		}
	}
	if woke {
		if route, ok = g.awaitReady(w, r, k, resolved, route); !ok {
			return
		}
		if !burst {
			body["model"] = route.ServedModel
		}
	}
	out, _ := json.Marshal(body)
	if disaggregated {
		started = g.now()
		scope := disaggregate.Scope{Namespace: route.Namespace, Pool: route.DisaggregatePool,
			Model: route.Model, Revision: route.DisaggregateRevision}
		resp, err = g.Disaggregate.Dispatch(r.Context(), scope, r.URL.Path, out)
		if err != nil || resp == nil {
			code, reason := http.StatusBadGateway, "dispatch_failed"
			var failure *disaggregate.DispatchError
			if errors.As(err, &failure) {
				switch failure.Status {
				case http.StatusBadRequest, http.StatusTooManyRequests, http.StatusServiceUnavailable, http.StatusBadGateway:
					code = failure.Status
				}
				reason = failure.Reason
			}
			g.Meter.DisaggregateDecision(reason)
			g.Meter.Request(k.Tenant, model, code)
			typ := "api_error"
			if code == http.StatusBadRequest {
				typ = openAIErrorInvalid
			} else if code == http.StatusTooManyRequests {
				typ = "rate_limit_error"
			}
			if code == http.StatusTooManyRequests || code == http.StatusServiceUnavailable {
				w.Header().Set("Retry-After", "1")
			}
			WriteError(w, code, typ, "disaggregated inference: "+reason)
			return // never replay a partially executed request or overflow it.
		}
		g.Meter.DisaggregateDecision("decode_accepted")
	}
	upstreamBase := route.Upstream
	if burst {
		upstreamBase = strings.TrimRight(g.Intent.BurstURL, "/")
	}
	send := func() (*http.Response, error) {
		req, err := http.NewRequestWithContext(r.Context(), http.MethodPost, upstreamBase+r.URL.Path, bytes.NewReader(out))
		if err != nil {
			return nil, err
		}
		req.Header.Set("Content-Type", "application/json")
		if a := r.Header.Get("Accept"); a != "" {
			req.Header.Set("Accept", a)
		}
		if poolEnabled {
			// A pool member may not redirect a request body to an
			// endpoint outside its authorized service.
			local := *g.client()
			local.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
			return local.Do(req)
		}
		return g.client().Do(req)
	}
	// The local model is up but slower than its latency target: a faster provider may answer instead.
	if resp == nil && !burst {
		if ps := g.latencyProviders(k.Namespace, route, g.now()); len(ps) > 0 {
			began := g.now()
			if pr, p, served := g.overflow(r.Context(), r.URL.Path, r.Header.Get("Accept"), body, route.Model, ps); served {
				resp, provider, overflowed, started = pr, p, OverflowLatency, began
			}
		}
	}
	var lease *poolLease
	if resp == nil {
		if poolEnabled {
			prefix, hasPrefix := g.Pools.prefixKey(k, route, r.URL.Path, body)
			chosen, reservation, decision := g.Pools.acquire(route, routes, k, work, prefix, hasPrefix, g.now())
			g.Meter.PoolDecision(decision)
			if reservation == nil {
				code, typ := http.StatusServiceUnavailable, "api_error"
				if decision == "saturated" {
					code, typ = http.StatusTooManyRequests, "rate_limit_error"
				}
				g.Meter.Request(k.Tenant, model, code)
				retry := "1"
				if decision == "circuit_open" {
					retry = strconv.Itoa(int(poolCooldown / time.Second))
				}
				w.Header().Set("Retry-After", retry)
				WriteError(w, code, typ, "no inference pool capacity available; retry shortly")
				return
			}
			route, lease = chosen, reservation
			upstreamBase = route.Upstream
			// All compatible routes use the same served model, so out is
			// already correct. No retry to another local service occurs.
			defer func() { lease.finish(g.now(), poolNeutral, false) }()
		}
		// Latency is measured from here, so time spent waking a scaled-to-zero model is not counted.
		started = g.now()
		resp, err = send()
		if woke {
			resp, err = g.retryRefused(r.Context(), resp, err, send)
		}
		// The local model failed or is saturated: nothing has been written yet, so a provider can answer instead.
		if reason := overflowReason(resp, err); reason != "" && !burst {
			if ps := g.Overflow.eligible(k.Namespace, route.Model, reason); len(ps) > 0 {
				began := g.now()
				if pr, p, served := g.overflow(r.Context(), r.URL.Path, r.Header.Get("Accept"), body, route.Model, ps); served {
					if resp != nil {
						resp.Body.Close()
					}
					if lease != nil {
						outcome := poolFailed
						if r.Context().Err() != nil {
							outcome = poolNeutral
						}
						lease.finish(g.now(), outcome, false)
					}
					resp, err, provider, overflowed, started = pr, nil, p, reason, began
				}
			}
		}
	}
	if err != nil {
		if lease != nil && r.Context().Err() == nil {
			lease.finish(g.now(), poolFailed, false)
		}
		g.Meter.Request(k.Tenant, model, http.StatusBadGateway)
		WriteError(w, http.StatusBadGateway, "api_error", "upstream unavailable")
		return
	}
	defer resp.Body.Close()

	for _, h := range []string{"Content-Type", "Cache-Control"} {
		if v := resp.Header.Get(h); v != "" {
			w.Header().Set(h, v)
		}
	}
	// The caller learns that the request left this platform and why, not which provider served it.
	if overflowed != "" {
		w.Header().Set("X-Gryvia-Overflow", overflowed)
	}
	w.Header().Set("X-Gryvia-Model-Namespace", route.Namespace)
	w.Header().Set("X-Gryvia-Resolved-Model", resolved)
	if burst {
		w.Header().Set("X-Gryvia-Burst", "1")
	}
	w.WriteHeader(resp.StatusCode)

	var usage Usage
	var firstToken time.Time
	if strings.HasPrefix(resp.Header.Get("Content-Type"), "text/event-stream") {
		usage = relaySSE(w, resp.Body, func() { firstToken = g.now() })
	} else {
		reply, _ := io.ReadAll(io.LimitReader(resp.Body, maxBufferedReply))
		_, _ = w.Write(reply)
		usage = usageOf(reply)
	}
	now := g.now()
	if lease != nil {
		outcome := poolNeutral
		if r.Context().Err() == nil {
			switch {
			case resp.StatusCode >= 200 && resp.StatusCode < 300:
				outcome = poolHealthy
			case resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode >= 500:
				outcome = poolFailed
			}
		}
		lease.finish(now, outcome, usage.PromptTokens > 0)
	}
	if resp.StatusCode < http.StatusInternalServerError && overflowed == "" {
		g.touch(route)
	}
	g.Meter.Request(k.Tenant, model, resp.StatusCode)
	if resp.StatusCode < http.StatusMultipleChoices {
		var ttft time.Duration
		if !firstToken.IsZero() {
			ttft = firstToken.Sub(started)
		}
		g.Meter.Latency(k.Tenant, route.Model, now.Sub(started), ttft, usage.CompletionTokens)
		if overflowed != "" && provider.Name != "" {
			g.Latency.Observe(providerSeries(provider.Name, route.Model), ttft, now.Sub(started), now)
		} else if overflowed == "" && !burst {
			g.Latency.Observe(localSeries(route.Namespace, route.Model), ttft, now.Sub(started), now)
		}
	}
	if overflowed != "" {
		g.Meter.RecordOverflow(k, route, provider, overflowed, usage.PromptTokens, usage.CompletionTokens, now)
	} else {
		g.Meter.Record(k, route, usage.PromptTokens, usage.CompletionTokens, now)
	}
	if g.Quotas != nil {
		g.Quotas.Add(k.Namespace, usage.PromptTokens+usage.CompletionTokens, now)
	}
}

func usageOf(b []byte) Usage {
	var v struct {
		Usage *Usage `json:"usage"`
	}
	if json.Unmarshal(b, &v) != nil || v.Usage == nil {
		return Usage{}
	}
	return *v.Usage
}

// hasOutput reports whether a stream event carries generated output (text, reasoning or a tool call), as opposed
// to the opening role-only delta, the usage chunk or [DONE].
func hasOutput(data []byte) bool {
	var v struct {
		Choices []struct {
			Text  string `json:"text"`
			Delta struct {
				Content          string            `json:"content"`
				Reasoning        string            `json:"reasoning"`
				ReasoningContent string            `json:"reasoning_content"`
				ToolCalls        []json.RawMessage `json:"tool_calls"`
			} `json:"delta"`
		} `json:"choices"`
	}
	if json.Unmarshal(data, &v) != nil {
		return false
	}
	for _, c := range v.Choices {
		d := c.Delta
		if c.Text != "" || d.Content != "" || d.Reasoning != "" || d.ReasoningContent != "" || len(d.ToolCalls) > 0 {
			return true
		}
	}
	return false
}

// relaySSE copies a server-sent event stream line by line, flushing after each line, and returns the usage of
// the last data event that carried one (the final chunk with stream_options.include_usage). first is called once,
// when the first event with generated output has been written.
func relaySSE(w http.ResponseWriter, body io.Reader, first func()) Usage {
	flusher, _ := w.(http.Flusher)
	rd := bufio.NewReaderSize(body, 64<<10)
	var usage Usage
	for {
		line, err := readLine(rd)
		if len(line) > 0 {
			if _, werr := w.Write(line); werr != nil {
				return usage
			}
			if len(bytes.TrimSpace(line)) == 0 && flusher != nil {
				flusher.Flush()
			}
			if data, ok := bytes.CutPrefix(bytes.TrimRight(line, "\r\n"), []byte("data:")); ok {
				data = bytes.TrimSpace(data)
				if first != nil && hasOutput(data) {
					first()
					first = nil
				}
				if u := usageOf(data); u.PromptTokens > 0 || u.CompletionTokens > 0 {
					usage = u
				}
			}
		}
		if err != nil {
			if flusher != nil {
				flusher.Flush()
			}
			return usage
		}
	}
}

// readLine returns one line including its newline; a line longer than maxSSELine is returned in pieces.
func readLine(rd *bufio.Reader) ([]byte, error) {
	var buf []byte
	for {
		chunk, err := rd.ReadSlice('\n')
		buf = append(buf, chunk...)
		if errors.Is(err, bufio.ErrBufferFull) && len(buf) < maxSSELine {
			continue
		}
		if errors.Is(err, bufio.ErrBufferFull) {
			return buf, nil
		}
		return buf, err
	}
}
