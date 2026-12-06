// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// Absolute ceilings of the load test. Configured limits are clamped to them, so no flag value turns the endpoint
// into an unbounded generator.
const (
	ceilingConcurrency = 64
	ceilingRequests    = 5000
	ceilingDuration    = 10 * time.Minute
	ceilingTokens      = 1024

	DefaultLoadTestConcurrency = 8
	DefaultLoadTestRequests    = 500
	DefaultLoadTestDuration    = time.Minute
	DefaultLoadTestTokens      = 256

	maxLoadTestPrompt = 2000
	// loadTestRequestTimeout bounds one request of a test; requests in flight when the test ends are allowed to finish.
	loadTestRequestTimeout = time.Minute
	// loadTestCooldown is the shortest time between two tests of one namespace.
	loadTestCooldown = 10 * time.Second
	// loadTestSlots is how many tests may run at once on a replica, over all namespaces.
	loadTestSlots = 2
	// loadTestAbortAfter stops a test whose first requests all failed instead of hammering a broken model.
	loadTestAbortAfter = 10
)

// LoadTester runs bounded load tests through the gateway's own request path, so a test is authenticated with a key,
// routed like real traffic, and counted against that key's quotas, rate limits and billing.
type LoadTester struct {
	MaxConcurrency int
	MaxRequests    int
	MaxDuration    time.Duration
	MaxTokens      int

	mu      sync.Mutex
	running map[string]bool
	last    map[string]time.Time
	active  int
}

// NewLoadTester returns a tester with limits clamped to the ceilings; zero values select the defaults. A negative
// MaxConcurrency is not meaningful: pass a nil *LoadTester to disable the endpoint.
func NewLoadTester(conc, requests int, duration time.Duration, tokens int) *LoadTester {
	pick := func(v, def, ceil int) int {
		if v <= 0 {
			v = def
		}
		return min(v, ceil)
	}
	d := duration
	if d <= 0 {
		d = DefaultLoadTestDuration
	}
	return &LoadTester{
		MaxConcurrency: pick(conc, DefaultLoadTestConcurrency, ceilingConcurrency),
		MaxRequests:    pick(requests, DefaultLoadTestRequests, ceilingRequests),
		MaxDuration:    min(d, ceilingDuration),
		MaxTokens:      pick(tokens, DefaultLoadTestTokens, ceilingTokens),
		running:        map[string]bool{},
		last:           map[string]time.Time{},
	}
}

// LoadTestRequest is the body of POST /v1/loadtest.
type LoadTestRequest struct {
	Model           string `json:"model"`
	Concurrency     int    `json:"concurrency"`
	Requests        int    `json:"requests"`
	DurationSeconds int    `json:"durationSeconds"`
	MaxTokens       int    `json:"maxTokens"`
	Prompt          string `json:"prompt"`
	// Stream defaults to true: time to first token needs a stream.
	Stream *bool `json:"stream"`
}

// Dist summarises a latency distribution in milliseconds.
type Dist struct {
	Samples int     `json:"samples"`
	P50     float64 `json:"p50"`
	P90     float64 `json:"p90"`
	P95     float64 `json:"p95"`
	P99     float64 `json:"p99"`
	Max     float64 `json:"max"`
}

// LoadTestResult is the reply of POST /v1/loadtest.
type LoadTestResult struct {
	Model       string `json:"model"`
	Concurrency int    `json:"concurrency"`
	Stream      bool   `json:"stream"`
	// Stopped is "completed" (all requests ran), "duration" (time ran out first) or "aborted" (the first requests
	// all failed).
	Stopped         string         `json:"stopped"`
	Attempted       int            `json:"attempted"`
	Succeeded       int            `json:"succeeded"`
	Failed          int            `json:"failed"`
	Errors          map[string]int `json:"errors"`
	Overflowed      int            `json:"overflowed"`
	DurationSeconds float64        `json:"durationSeconds"`
	RequestsPerSec  float64        `json:"requestsPerSecond"`
	InputTokens     int64          `json:"inputTokens"`
	OutputTokens    int64          `json:"outputTokens"`
	OutputTokPerSec float64        `json:"outputTokensPerSecond"`
	TTFTMs          Dist           `json:"ttftMs"`
	TPOTMs          Dist           `json:"tpotMs"`
	E2EMs           Dist           `json:"e2eMs"`
	Limits          LoadTestLimits `json:"limits"`
	Note            string         `json:"note"`
}

// LoadTestLimits are the caps in force, returned with every result.
type LoadTestLimits struct {
	MaxConcurrency int `json:"maxConcurrency"`
	MaxRequests    int `json:"maxRequests"`
	MaxDurationSec int `json:"maxDurationSeconds"`
	MaxTokens      int `json:"maxTokens"`
}

func (lt *LoadTester) limits() LoadTestLimits {
	return LoadTestLimits{lt.MaxConcurrency, lt.MaxRequests, int(lt.MaxDuration / time.Second), lt.MaxTokens}
}

// validate fills defaults and refuses anything over a cap (it never silently trims a request).
func (lt *LoadTester) validate(req *LoadTestRequest) error {
	if req.Model == "" {
		return fmt.Errorf("model is required")
	}
	if req.Concurrency == 0 {
		req.Concurrency = 1
	}
	if req.Requests == 0 {
		req.Requests = 10
	}
	if req.DurationSeconds == 0 {
		req.DurationSeconds = int(min(30*time.Second, lt.MaxDuration) / time.Second)
	}
	if req.MaxTokens == 0 {
		req.MaxTokens = min(64, lt.MaxTokens)
	}
	if req.Prompt == "" {
		req.Prompt = "Write one short paragraph about how storage systems keep data safe."
	}
	switch {
	case req.Concurrency < 0 || req.Concurrency > lt.MaxConcurrency:
		return fmt.Errorf("concurrency must be between 1 and %d", lt.MaxConcurrency)
	case req.Requests < 0 || req.Requests > lt.MaxRequests:
		return fmt.Errorf("requests must be between 1 and %d", lt.MaxRequests)
	case req.DurationSeconds < 0 || time.Duration(req.DurationSeconds)*time.Second > lt.MaxDuration:
		return fmt.Errorf("durationSeconds must be between 1 and %d", int(lt.MaxDuration/time.Second))
	case req.MaxTokens < 0 || req.MaxTokens > lt.MaxTokens:
		return fmt.Errorf("maxTokens must be between 1 and %d", lt.MaxTokens)
	case len(req.Prompt) > maxLoadTestPrompt:
		return fmt.Errorf("prompt is over %d characters", maxLoadTestPrompt)
	}
	req.Concurrency = min(req.Concurrency, req.Requests)
	return nil
}

// acquire admits a test of a namespace, or says why not and how long to wait.
func (lt *LoadTester) acquire(ns string, now time.Time) (string, time.Duration, bool) {
	lt.mu.Lock()
	defer lt.mu.Unlock()
	if lt.running[ns] {
		return "a load test of this namespace is already running", time.Second * 5, false
	}
	if lt.active >= loadTestSlots {
		return "this replica is running its maximum number of load tests", time.Second * 5, false
	}
	if at, ok := lt.last[ns]; ok && now.Sub(at) < loadTestCooldown {
		return "load tests of a namespace must be at least " + loadTestCooldown.String() + " apart", loadTestCooldown - now.Sub(at), false
	}
	lt.running[ns] = true
	lt.active++
	lt.last[ns] = now
	return "", 0, true
}

func (lt *LoadTester) release(ns string) {
	lt.mu.Lock()
	defer lt.mu.Unlock()
	delete(lt.running, ns)
	lt.active--
}

// probeWriter is the ResponseWriter a load-test request is served into: it measures time to the first generated
// event, and reads the usage, without keeping the reply.
type probeWriter struct {
	header   http.Header
	status   int
	start    time.Time
	now      func() time.Time
	first    time.Time
	partial  []byte
	usage    Usage
	body     bytes.Buffer
	streamed bool
}

func (p *probeWriter) Header() http.Header { return p.header }
func (p *probeWriter) WriteHeader(code int) {
	if p.status == 0 {
		p.status = code
		p.streamed = strings.HasPrefix(p.header.Get("Content-Type"), "text/event-stream")
	}
}
func (p *probeWriter) Flush() {}

func (p *probeWriter) Write(b []byte) (int, error) {
	if p.status == 0 {
		p.WriteHeader(http.StatusOK)
	}
	if !p.streamed {
		if p.body.Len() < maxBufferedReply {
			p.body.Write(b)
		}
		return len(b), nil
	}
	p.partial = append(p.partial, b...)
	for {
		i := bytes.IndexByte(p.partial, '\n')
		if i < 0 {
			break
		}
		line := bytes.TrimSpace(p.partial[:i])
		p.partial = p.partial[i+1:]
		if data, ok := bytes.CutPrefix(line, []byte("data:")); ok {
			data = bytes.TrimSpace(data)
			if p.first.IsZero() && hasOutput(data) {
				p.first = p.now()
			}
			if u := usageOf(data); u.PromptTokens > 0 || u.CompletionTokens > 0 {
				p.usage = u
			}
		}
	}
	if len(p.partial) > maxSSELine {
		p.partial = nil
	}
	return len(b), nil
}

type probeResult struct {
	status          int
	overflowed      bool
	total, ttft     time.Duration
	in, out         int64
	tpotMs          float64
	hasTTFT, hasTPO bool
}

// loadtest handles POST /v1/loadtest.
func (g *Gateway) loadtest(w http.ResponseWriter, r *http.Request, k Key) {
	lt := g.LoadTest
	var req LoadTestRequest
	if !g.readBody(w, r, &req) {
		return
	}
	if err := lt.validate(&req); err != nil {
		WriteError(w, http.StatusBadRequest, openAIErrorInvalid, err.Error())
		return
	}
	routes, err := g.Source.Routes(r.Context())
	if err != nil {
		WriteError(w, http.StatusServiceUnavailable, "api_error", "models are not available yet")
		return
	}
	if _, ok := pick(routes, k, req.Model); !ok {
		WriteError(w, http.StatusNotFound, openAIErrorInvalid, fmt.Sprintf("model %q does not exist or is not available to this key", req.Model))
		return
	}
	if msg, wait, ok := lt.acquire(k.Namespace, g.now()); !ok {
		w.Header().Set("Retry-After", strconv.Itoa(int(wait/time.Second)+1))
		WriteError(w, http.StatusTooManyRequests, "rate_limit_error", msg)
		return
	}
	defer lt.release(k.Namespace)

	stream := req.Stream == nil || *req.Stream
	payload := map[string]interface{}{
		"model": req.Model, "stream": stream, "max_tokens": req.MaxTokens,
		"messages": []map[string]string{{"role": "user", "content": req.Prompt}},
	}
	raw, _ := json.Marshal(payload)

	began := g.now()
	deadline := began.Add(time.Duration(req.DurationSeconds) * time.Second)
	var next, failedFirst, okAny atomic.Int64
	var abort atomic.Bool
	results := make([]probeResult, 0, req.Requests)
	var mu sync.Mutex
	var wg sync.WaitGroup
	for i := 0; i < req.Concurrency; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				n := next.Add(1)
				if n > int64(req.Requests) || abort.Load() || g.now().After(deadline) || r.Context().Err() != nil {
					return
				}
				res := g.probe(r.Context(), k, raw)
				mu.Lock()
				results = append(results, res)
				mu.Unlock()
				if res.status >= 200 && res.status < 300 {
					okAny.Add(1)
				} else if failedFirst.Add(1) >= loadTestAbortAfter && okAny.Load() == 0 {
					abort.Store(true)
				}
			}
		}()
	}
	wg.Wait()
	elapsed := g.now().Sub(began)

	out := summarize(results, req, elapsed)
	switch {
	case abort.Load():
		out.Stopped = "aborted"
	case out.Attempted < req.Requests:
		out.Stopped = "duration"
	default:
		out.Stopped = "completed"
	}
	out.Limits = lt.limits()
	out.Note = "Requests go through the gateway like real traffic: they are billed and count against this key's quotas and rate limits."
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(out)
}

// probe serves one request through the normal proxy path and measures it.
func (g *Gateway) probe(ctx context.Context, k Key, body []byte) probeResult {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), loadTestRequestTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, "/v1/chat/completions", bytes.NewReader(body))
	if err != nil {
		return probeResult{status: http.StatusInternalServerError}
	}
	req.Header.Set("Content-Type", "application/json")
	pw := &probeWriter{header: http.Header{}, now: g.now, start: g.now()}
	g.proxy(pw, req, k)
	end := g.now()
	res := probeResult{status: pw.status, total: end.Sub(pw.start), overflowed: pw.header.Get("X-Gryvia-Overflow") != ""}
	if res.status == 0 {
		res.status = http.StatusBadGateway
	}
	u := pw.usage
	if !pw.streamed {
		u = usageOf(pw.body.Bytes())
	}
	res.in, res.out = u.PromptTokens, u.CompletionTokens
	if pw.streamed && !pw.first.IsZero() {
		res.ttft, res.hasTTFT = pw.first.Sub(pw.start), true
		if u.CompletionTokens > 1 && end.After(pw.first) {
			res.tpotMs, res.hasTPO = float64(end.Sub(pw.first))/float64(time.Millisecond)/float64(u.CompletionTokens-1), true
		}
	}
	return res
}

func ms(d time.Duration) float64 { return float64(d) / float64(time.Millisecond) }

func dist(vals []float64) Dist {
	if len(vals) == 0 {
		return Dist{}
	}
	sort.Float64s(vals)
	at := func(p float64) float64 {
		rank := int(p/100*float64(len(vals))+0.999999999) - 1
		return vals[min(max(rank, 0), len(vals)-1)]
	}
	return Dist{Samples: len(vals), P50: at(50), P90: at(90), P95: at(95), P99: at(99), Max: vals[len(vals)-1]}
}

func summarize(results []probeResult, req LoadTestRequest, elapsed time.Duration) LoadTestResult {
	out := LoadTestResult{Model: req.Model, Concurrency: req.Concurrency, Stream: req.Stream == nil || *req.Stream,
		Attempted: len(results), Errors: map[string]int{}, DurationSeconds: elapsed.Seconds()}
	var ttft, tpot, e2e []float64
	for _, r := range results {
		if r.status < 200 || r.status > 299 {
			out.Failed++
			out.Errors[strconv.Itoa(r.status)]++
			continue
		}
		out.Succeeded++
		if r.overflowed {
			out.Overflowed++
		}
		out.InputTokens += r.in
		out.OutputTokens += r.out
		e2e = append(e2e, ms(r.total))
		if r.hasTTFT {
			ttft = append(ttft, ms(r.ttft))
		}
		if r.hasTPO {
			tpot = append(tpot, r.tpotMs)
		}
	}
	if elapsed > 0 {
		out.RequestsPerSec = float64(out.Succeeded) / elapsed.Seconds()
		out.OutputTokPerSec = float64(out.OutputTokens) / elapsed.Seconds()
	}
	out.TTFTMs, out.TPOTMs, out.E2EMs = dist(ttft), dist(tpot), dist(e2e)
	return out
}
