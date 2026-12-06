// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

var t0 = time.Date(2026, 10, 1, 10, 30, 0, 0, time.UTC) // newGateway's clock

func seed(tr *LatencyTracker, series string, n int, ttft time.Duration) {
	for i := 0; i < n; i++ {
		tr.Observe(series, ttft, ttft*3, t0)
	}
}

func TestLatencyTrackerQuantileWindowAndMinimum(t *testing.T) {
	tr := NewLatencyTracker()
	for i := 1; i <= 100; i++ {
		tr.Observe("s", time.Duration(i)*time.Millisecond, time.Duration(i)*time.Second, t0)
	}
	tr.Observe("s", 0, 7*time.Hour, t0) // non-streamed: counts for duration, never for ttft
	if q, n, ok := tr.Quantile("s", MetricTTFT, 95, 20, t0); !ok || n != 100 || q != 95*time.Millisecond {
		t.Fatalf("p95 ttft = %v n=%d ok=%v", q, n, ok)
	}
	if q, _, _ := tr.Quantile("s", MetricTTFT, 50, 20, t0); q != 50*time.Millisecond {
		t.Fatalf("p50 = %v", q)
	}
	if _, _, ok := tr.Quantile("s", MetricTTFT, 95, 500, t0); ok {
		t.Fatal("too few samples must not be trusted")
	}
	if _, _, ok := tr.Quantile("s", MetricTTFT, 95, 20, t0.Add(latencyWindow+time.Second)); ok {
		t.Fatal("old samples must be forgotten")
	}
	var nilTracker *LatencyTracker
	nilTracker.Observe("x", 1, 1, t0)
	if _, _, ok := nilTracker.Quantile("x", MetricTTFT, 95, 1, t0); ok {
		t.Fatal("nil tracker")
	}
}

func TestLatencyTargetValidation(t *testing.T) {
	base := `{"providers":[],"allow":[],"latencyTargets":[%s]}`
	for _, good := range []string{
		`{"namespaces":["*"],"maxMs":800}`,
		`{"namespaces":["a"],"models":["chat"],"metric":"duration","percentile":99,"maxMs":5000,"minSamples":10}`,
	} {
		if _, err := ParseOverflowPolicy([]byte(fmt.Sprintf(base, good))); err != nil {
			t.Errorf("%s: %v", good, err)
		}
	}
	for _, bad := range []string{
		`{"namespaces":["*"]}`, `{"maxMs":10}`, `{"namespaces":["*"],"maxMs":-1}`,
		`{"namespaces":["*"],"maxMs":10,"metric":"tpot"}`, `{"namespaces":["*"],"maxMs":10,"percentile":101}`,
		`{"namespaces":["*"],"maxMs":10,"minSamples":-1}`, `{"namespaces":["*"],"maxMs":10,"max":3}`,
	} {
		if _, err := ParseOverflowPolicy([]byte(fmt.Sprintf(base, bad))); err == nil {
			t.Errorf("%s accepted", bad)
		}
	}
}

func latencyGateway(t *testing.T, providers int) (*Gateway, *partner, *LatencyTracker) {
	t.Helper()
	var pr partner
	urls := make([]string, providers)
	for i := range urls {
		urls[i] = pr.server(t, 200)
	}
	gw, _, _ := newGateway(t, defaultRoutes)
	gw.Overflow = overflowPolicy(t, urls...)
	gw.Overflow.LatencyTargets = []LatencyTarget{{Namespaces: []string{"team-a"}, Models: []string{"chat"}, MaxMs: 500, MinSamples: 5}}
	gw.Latency = NewLatencyTracker()
	return gw, &pr, gw.Latency
}

func TestSlowLocalModelOverflowsToProviderWithinResidency(t *testing.T) {
	gw, pr, tr := latencyGateway(t, 1)
	seed(tr, localSeries("team-a", "chat"), 10, 2*time.Second)
	rec := chat(gw, keyA)
	if rec.Code != 200 || rec.Header().Get("X-Gryvia-Overflow") != OverflowLatency || len(pr.bodies) != 1 {
		t.Fatalf("code %d overflow %q partner calls %d", rec.Code, rec.Header().Get("X-Gryvia-Overflow"), len(pr.bodies))
	}
}

func TestLatencyTargetMetKeepsRequestLocal(t *testing.T) {
	gw, pr, tr := latencyGateway(t, 1)
	seed(tr, localSeries("team-a", "chat"), 10, 100*time.Millisecond)
	if rec := chat(gw, keyA); rec.Header().Get("X-Gryvia-Overflow") != "" || len(pr.bodies) != 0 {
		t.Fatal("fast local model overflowed")
	}
	// Too few samples: not enforced.
	gw2, pr2, tr2 := latencyGateway(t, 1)
	seed(tr2, localSeries("team-a", "chat"), 3, 5*time.Second)
	if rec := chat(gw2, keyA); rec.Header().Get("X-Gryvia-Overflow") != "" || len(pr2.bodies) != 0 {
		t.Fatal("target enforced on too little data")
	}
}

func TestLatencyOverflowNeverLeavesResidencyRules(t *testing.T) {
	gw, pr, tr := latencyGateway(t, 1)
	gw.Overflow.Allow = nil // default deny
	seed(tr, localSeries("team-a", "chat"), 10, 5*time.Second)
	if rec := chat(gw, keyA); rec.Header().Get("X-Gryvia-Overflow") != "" || len(pr.bodies) != 0 || rec.Code != 200 {
		t.Fatalf("left without an allow rule: %d %v", rec.Code, pr.bodies)
	}
	gw.Overflow.Allow = []ResidencyRule{{Namespaces: []string{"team-a"}, Regions: []string{"eu"}}}
	gw.Overflow.On = []string{OverflowCold}
	if rec := chat(gw, keyA); rec.Header().Get("X-Gryvia-Overflow") != "" {
		t.Fatal("`on` list without latency was ignored")
	}
}

func TestLatencyOverflowPrefersFasterProviderAndSkipsSlowOnes(t *testing.T) {
	gw, pr, tr := latencyGateway(t, 3)
	seed(tr, localSeries("team-a", "chat"), 10, 2*time.Second)
	seed(tr, providerSeries("p1", "chat"), 10, 900*time.Millisecond) // over the target: skipped
	seed(tr, providerSeries("p2", "chat"), 10, 400*time.Millisecond)
	// p3 is unmeasured, so it comes after the known-good p2.
	if got := gw.latencyProviders("team-a", Route{Model: "chat", Namespace: "team-a"}, t0); len(got) != 2 || got[0].Name != "p2" || got[1].Name != "p3" {
		t.Fatalf("providers = %+v", got)
	}
	if rec := chat(gw, keyA); rec.Header().Get("X-Gryvia-Overflow") != OverflowLatency || len(pr.bodies) != 1 {
		t.Fatalf("not served by a provider")
	}
}

func TestLatencyOverflowFallsBackToLocalWhenProvidersFail(t *testing.T) {
	gw, _, tr := latencyGateway(t, 0)
	var down partner
	gw.Overflow.Providers = overflowPolicy(t, down.server(t, 500)).Providers
	seed(tr, localSeries("team-a", "chat"), 10, 2*time.Second)
	rec := chat(gw, keyA)
	if rec.Code != 200 || rec.Header().Get("X-Gryvia-Overflow") != "" || strings.Contains(rec.Body.String(), "partner") {
		t.Fatalf("expected the local answer, got %d %s", rec.Code, rec.Body)
	}
	if len(down.bodies) != 1 {
		t.Fatal("provider was not tried")
	}
}

func TestLatencyTargetSteersBetweenSharedReplicas(t *testing.T) {
	routes := func(url string) []Route {
		return []Route{
			{Model: "chat", Namespace: "pool-a", Service: "c", Upstream: url, ServedModel: "chat", Shared: true},
			{Model: "chat", Namespace: "pool-b", Service: "c", Upstream: url, ServedModel: "chat", Shared: true},
		}
	}
	gw, _, _ := newGateway(t, routes)
	gw.Overflow = &OverflowPolicy{LatencyTargets: []LatencyTarget{{Namespaces: []string{"*"}, MaxMs: 500, MinSamples: 5}}}
	gw.Latency = NewLatencyTracker()
	rs, _ := gw.Source.Routes(nil)
	k := Key{Namespace: "team-a"}
	which := func() string { r, _ := gw.pickRoute(rs, k, "chat", t0); return r.Namespace }

	if which() != "pool-a" { // no data: default order
		t.Fatalf("default %s", which())
	}
	seed(gw.Latency, localSeries("pool-a", "chat"), 10, 2*time.Second)
	if which() != "pool-b" {
		t.Fatalf("slow replica not avoided: %s", which())
	}
	seed(gw.Latency, localSeries("pool-b", "chat"), 10, 3*time.Second)
	if which() != "pool-a" {
		t.Fatalf("all slow: keep the default, got %s", which())
	}
	// A replica in the key's own namespace always wins.
	own := append(rs, Route{Model: "chat", Namespace: "team-a", Service: "c", Upstream: "x", ServedModel: "chat"})
	if r, _ := gw.pickRoute(own, k, "chat", t0); r.Namespace != "team-a" {
		t.Fatal("own namespace must win")
	}
}

// slowStream is a fake model server: TTFT is delay, then a short answer with usage.
func slowStream(t *testing.T, delay time.Duration) string {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(delay)
		w.Header().Set("Content-Type", "text/event-stream")
		fmt.Fprint(w, "data: {\"choices\":[{\"delta\":{\"content\":\"a\"}}]}\n\n")
		fmt.Fprint(w, "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":1,\"completion_tokens\":2}}\n\ndata: [DONE]\n\n")
	}))
	t.Cleanup(srv.Close)
	return srv.URL
}

func TestObservedLatencyFeedsTheTrackerAndTriggersOverflow(t *testing.T) {
	var pr partner
	gw, _, _ := newGateway(t, localRoute(slowStream(t, 40*time.Millisecond)))
	gw.Now = nil // real clock: latency is measured
	gw.Overflow = overflowPolicy(t, pr.server(t, 200))
	gw.Overflow.LatencyTargets = []LatencyTarget{{Namespaces: []string{"team-a"}, MaxMs: 10, MinSamples: 3}}
	gw.Latency = NewLatencyTracker()
	stream := func() *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(`{"model":"chat","stream":true,"messages":[]}`))
		req.Header.Set("Authorization", "Bearer "+keyA)
		w := httptest.NewRecorder()
		gw.ServeHTTP(w, req)
		return w
	}
	for i := 0; i < 3; i++ {
		if rec := stream(); rec.Header().Get("X-Gryvia-Overflow") != "" {
			t.Fatalf("request %d overflowed before any evidence", i)
		}
	}
	if rec := stream(); rec.Header().Get("X-Gryvia-Overflow") != OverflowLatency {
		t.Fatalf("slow local model (>=40ms TTFT vs 10ms target) did not overflow: %v", rec.Header())
	}
}
