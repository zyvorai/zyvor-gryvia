// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
)

func rateQuota(name string, rpm, tpm int64, namespaces ...string) *unstructured.Unstructured {
	q := quota(name, 1, namespaces...)
	unstructured.RemoveNestedField(q.Object, "spec", "tokensPerDay")
	if rpm > 0 {
		_ = unstructured.SetNestedField(q.Object, rpm, "spec", "requestsPerMinute")
	}
	if tpm > 0 {
		_ = unstructured.SetNestedField(q.Object, tpm, "spec", "tokensPerMinute")
	}
	return q
}

func limiter(t *testing.T, replicas int, objs ...*unstructured.Unstructured) *Quotas {
	t.Helper()
	c := newFakeClient()
	for _, o := range objs {
		if err := c.Create(context.Background(), o); err != nil {
			t.Fatal(err)
		}
	}
	q := NewQuotas(c, "gryvia-system")
	q.SetReplicas(replicas)
	if err := q.Refresh(context.Background()); err != nil {
		t.Fatal(err)
	}
	return q
}

func TestRequestsPerMinute(t *testing.T) {
	now := time.Date(2026, 10, 1, 10, 0, 0, 0, time.UTC)
	q := limiter(t, 1, rateQuota("team-a", 3, 0, "team-a", "team-a-dev"))
	for i, ns := range []string{"team-a", "team-a-dev", "team-a"} {
		if d := q.Allow(ns, now); !d.OK {
			t.Fatalf("request %d: %+v", i, d)
		}
	}
	d := q.Allow("team-a", now)
	if d.OK || d.Limit != "requests" || d.PerMinute != 3 || d.RetryAfter != 20*time.Second {
		t.Fatalf("fourth request: %+v", d)
	}
	if !q.Allow("team-b", now).OK {
		t.Fatal("a namespace without a limit is not limited")
	}
	if q.Allow("team-a", now.Add(19*time.Second)).OK || !q.Allow("team-a", now.Add(21*time.Second)).OK {
		t.Fatal("one request is available again after 20 s")
	}
	// An idle hour refills no more than one minute's worth.
	later := now.Add(time.Hour)
	for i := 0; i < 3; i++ {
		if !q.Allow("team-a", later).OK {
			t.Fatalf("burst request %d refused", i)
		}
	}
	if q.Allow("team-a", later).OK {
		t.Fatal("burst is capped at the per-minute limit")
	}
}

func TestTokensPerMinuteChargedAfterTheReply(t *testing.T) {
	now := time.Date(2026, 10, 1, 10, 0, 0, 0, time.UTC)
	q := limiter(t, 1, rateQuota("team-a", 0, 600, "team-a"))
	if !q.Allow("team-a", now).OK {
		t.Fatal("a full bucket admits")
	}
	q.Add("team-a", 900, now) // 300 over
	d := q.Allow("team-a", now)
	if d.OK || d.Limit != "tokens" || d.RetryAfter != 31*time.Second {
		t.Fatalf("over the token limit: %+v", d)
	}
	if !q.Allow("team-a", now.Add(31*time.Second)).OK {
		t.Fatal("refilled at 10 tokens a second")
	}
}

func TestRateLimitsAreSplitAcrossReplicasAndARefusalTakesNothing(t *testing.T) {
	now := time.Date(2026, 10, 1, 10, 0, 0, 0, time.UTC)
	a := limiter(t, 2, rateQuota("team-a", 4, 0, "team-a"))
	if !a.Allow("team-a", now).OK || !a.Allow("team-a", now).OK || a.Allow("team-a", now).OK {
		t.Fatal("each of two replicas holds half of 4")
	}
	// Two quotas over one namespace: the exhausted one must not drain the other.
	q := limiter(t, 1, rateQuota("burst", 5, 0, "team-a", "team-b"), rateQuota("strict", 1, 0, "team-a"))
	if !q.Allow("team-a", now).OK {
		t.Fatal("first")
	}
	for i := 0; i < 3; i++ {
		if d := q.Allow("team-a", now); d.OK || d.Quota != "strict" {
			t.Fatalf("strict refuses: %+v", d)
		}
	}
	for i := 0; i < 4; i++ {
		if !q.Allow("team-b", now).OK {
			t.Fatalf("burst lost capacity to refused requests (request %d)", i)
		}
	}
}

func TestGatewayRateLimitReplies429WithRetryAfter(t *testing.T) {
	gw, up, reg := newGateway(t, func(u string) []Route {
		return []Route{{Model: "chat", Namespace: "team-a", Service: "chat", Upstream: u, ServedModel: "chat"}}
	})
	gw.Quotas = limiter(t, 1, rateQuota("team-a", 1, 0, "team-a"))
	call := func() *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(`{"model":"chat","messages":[]}`))
		req.Header.Set("Authorization", "Bearer "+keyA)
		w := httptest.NewRecorder()
		gw.ServeHTTP(w, req)
		return w
	}
	// A quota without tokensPerDay needs no counter sync.
	if w := call(); w.Code != http.StatusOK {
		t.Fatalf("first: %d %s", w.Code, w.Body)
	}
	w := call()
	if w.Code != http.StatusTooManyRequests || w.Header().Get("Retry-After") != "60" ||
		!strings.Contains(w.Body.String(), "1 requests per minute") {
		t.Fatalf("second: %d %v %s", w.Code, w.Header(), w.Body)
	}
	if len(up.bodies) != 1 {
		t.Fatalf("upstream saw %d requests", len(up.bodies))
	}
	want := `# HELP gryvia_llm_rate_limited_total Requests refused with 429 by a per-minute limit (requests or tokens)
# TYPE gryvia_llm_rate_limited_total counter
gryvia_llm_rate_limited_total{limit="requests",tenant="team-a"} 1
`
	if err := testutil.GatherAndCompare(reg, strings.NewReader(want), "gryvia_llm_rate_limited_total"); err != nil {
		t.Fatal(err)
	}
}

func TestStreamLatencyMetrics(t *testing.T) {
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		_, _ = w.Write([]byte("data: {\"choices\":[{\"delta\":{\"role\":\"assistant\"}}]}\n\n" +
			"data: {\"choices\":[{\"delta\":{\"content\":\"a\"}}]}\n\n" +
			"data: {\"choices\":[{\"delta\":{\"content\":\"b\"}}]}\n\n" +
			"data: {\"choices\":[],\"usage\":{\"prompt_tokens\":4,\"completion_tokens\":5}}\n\ndata: [DONE]\n\n"))
	}))
	defer upstream.Close()
	gw, _, reg := newGateway(t, func(string) []Route {
		return []Route{{Model: "chat", Namespace: "team-a", Service: "chat", Upstream: upstream.URL, ServedModel: "chat"}}
	})
	// Every reading of the clock advances it a second.
	clock := time.Date(2026, 10, 1, 10, 0, 0, 0, time.UTC)
	var readings []time.Time
	gw.Now = func() time.Time {
		clock = clock.Add(time.Second)
		readings = append(readings, clock)
		return clock
	}
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(`{"model":"chat","stream":true}`))
	req.Header.Set("Authorization", "Bearer "+keyA)
	gw.ServeHTTP(httptest.NewRecorder(), req)

	// Readings: start, first output, end. TTFT 1 s, total 2 s, 4 tokens after the first in 1 s.
	if len(readings) < 3 {
		t.Fatalf("clock readings = %d", len(readings))
	}
	families, err := reg.Gather()
	if err != nil {
		t.Fatal(err)
	}
	sums := map[string]float64{}
	for _, f := range families {
		if h := f.GetMetric()[0].GetHistogram(); h != nil {
			sums[f.GetName()] = h.GetSampleSum()
		}
	}
	for name, want := range map[string]float64{
		"gryvia_llm_time_to_first_token_seconds":   1,
		"gryvia_llm_request_duration_seconds":      2,
		"gryvia_llm_time_per_output_token_seconds": 0.25,
	} {
		if sums[name] != want {
			t.Errorf("%s = %v, want %v (%v)", name, sums[name], want, sums)
		}
	}
}

func TestHasOutput(t *testing.T) {
	for data, want := range map[string]bool{
		`{"choices":[{"delta":{"role":"assistant","content":""}}]}`: false,
		`{"choices":[{"delta":{"content":"x"}}]}`:                   true,
		`{"choices":[{"delta":{"reasoning_content":"x"}}]}`:         true,
		`{"choices":[{"delta":{"tool_calls":[{"index":0}]}}]}`:      true,
		`{"choices":[{"text":"x"}]}`:                                true,
		`{"choices":[],"usage":{"prompt_tokens":1}}`:                false,
		`[DONE]`: false,
	} {
		if got := hasOutput([]byte(data)); got != want {
			t.Errorf("hasOutput(%s) = %v", data, got)
		}
	}
}
