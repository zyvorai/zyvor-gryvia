// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

// fakeModel is a stand-in model server: ttft before the first token, then tokens at tpot each, with usage.
type fakeModel struct {
	ttft, tpot time.Duration
	tokens     int
	status     int
	calls      atomic.Int64
	inflight   atomic.Int64
	peak       atomic.Int64
	mu         sync.Mutex
	maxTokens  []float64
}

func (f *fakeModel) server(t *testing.T) string {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.calls.Add(1)
		cur := f.inflight.Add(1)
		defer f.inflight.Add(-1)
		for {
			p := f.peak.Load()
			if cur <= p || f.peak.CompareAndSwap(p, cur) {
				break
			}
		}
		var body map[string]interface{}
		_ = json.NewDecoder(r.Body).Decode(&body)
		f.mu.Lock()
		mt, _ := body["max_tokens"].(float64)
		f.maxTokens = append(f.maxTokens, mt)
		f.mu.Unlock()
		if f.status != 0 {
			w.WriteHeader(f.status)
			return
		}
		time.Sleep(f.ttft)
		if stream, _ := body["stream"].(bool); !stream {
			w.Header().Set("Content-Type", "application/json")
			fmt.Fprintf(w, `{"usage":{"prompt_tokens":9,"completion_tokens":%d}}`, f.tokens)
			return
		}
		w.Header().Set("Content-Type", "text/event-stream")
		fl := w.(http.Flusher)
		fmt.Fprint(w, "data: {\"choices\":[{\"delta\":{\"role\":\"assistant\"}}]}\n\n")
		fl.Flush()
		for i := 0; i < f.tokens; i++ {
			if i > 0 {
				time.Sleep(f.tpot)
			}
			fmt.Fprint(w, "data: {\"choices\":[{\"delta\":{\"content\":\"x\"}}]}\n\n")
			fl.Flush()
		}
		fmt.Fprintf(w, "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":9,\"completion_tokens\":%d}}\n\ndata: [DONE]\n\n", f.tokens)
	}))
	t.Cleanup(srv.Close)
	return srv.URL
}

func loadGateway(t *testing.T, fm *fakeModel) *Gateway {
	gw, _, _ := newGateway(t, localRoute(fm.server(t)))
	gw.Now = nil // real clock
	gw.LoadTest = NewLoadTester(4, 50, 5*time.Second, 32)
	return gw
}

func loadtestCall(gw *Gateway, key, body string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(http.MethodPost, "/v1/loadtest", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+key)
	w := httptest.NewRecorder()
	gw.ServeHTTP(w, req)
	return w
}

func TestLoadTestReportsThroughputAndLatencyPercentiles(t *testing.T) {
	fm := &fakeModel{ttft: 30 * time.Millisecond, tpot: 5 * time.Millisecond, tokens: 6}
	gw := loadGateway(t, fm)
	rec := loadtestCall(gw, keyA, `{"model":"chat","concurrency":4,"requests":20,"maxTokens":16}`)
	if rec.Code != 200 {
		t.Fatalf("%d %s", rec.Code, rec.Body)
	}
	var res LoadTestResult
	if err := json.Unmarshal(rec.Body.Bytes(), &res); err != nil {
		t.Fatal(err)
	}
	if res.Attempted != 20 || res.Succeeded != 20 || res.Failed != 0 || res.Stopped != "completed" {
		t.Fatalf("%+v", res)
	}
	if res.OutputTokens != 20*6 || res.InputTokens != 20*9 {
		t.Fatalf("tokens in/out %d/%d", res.InputTokens, res.OutputTokens)
	}
	if res.TTFTMs.Samples != 20 || res.TTFTMs.P50 < 25 || res.TTFTMs.P50 > 500 || res.TTFTMs.P99 < res.TTFTMs.P50 {
		t.Fatalf("ttft %+v", res.TTFTMs)
	}
	// 5 inter-token gaps of >=5 ms, spread over 5 tokens after the first.
	if res.TPOTMs.Samples != 20 || res.TPOTMs.P50 < 4 || res.TPOTMs.P50 > 200 {
		t.Fatalf("tpot %+v", res.TPOTMs)
	}
	if res.E2EMs.P50 < res.TTFTMs.P50 || res.RequestsPerSec <= 0 || res.OutputTokPerSec <= 0 {
		t.Fatalf("e2e/throughput %+v", res)
	}
	if fm.peak.Load() > 4 {
		t.Fatalf("concurrency %d exceeded the requested 4", fm.peak.Load())
	}
	if res.Limits.MaxConcurrency != 4 || res.Limits.MaxTokens != 32 {
		t.Fatalf("limits %+v", res.Limits)
	}
	for _, mt := range fm.maxTokens {
		if mt != 16 {
			t.Fatalf("max_tokens sent %v", mt)
		}
	}
	// The test is billed and metered like real traffic.
	if got := testutil.ToFloat64(gw.Meter.tokens.WithLabelValues("team-a", "chat", "output")); got != 20*6 {
		t.Fatalf("metered output tokens = %v", got)
	}
}

func TestLoadTestNonStreamingHasNoTTFT(t *testing.T) {
	fm := &fakeModel{ttft: 5 * time.Millisecond, tokens: 3}
	gw := loadGateway(t, fm)
	rec := loadtestCall(gw, keyA, `{"model":"chat","requests":3,"stream":false}`)
	var res LoadTestResult
	_ = json.Unmarshal(rec.Body.Bytes(), &res)
	if res.Succeeded != 3 || res.TTFTMs.Samples != 0 || res.E2EMs.Samples != 3 || res.OutputTokens != 9 || res.Stream {
		t.Fatalf("%+v", res)
	}
}

func TestLoadTestRefusesAnythingOverTheCaps(t *testing.T) {
	fm := &fakeModel{tokens: 1}
	gw := loadGateway(t, fm)
	for name, body := range map[string]string{
		"concurrency": `{"model":"chat","concurrency":5}`,
		"requests":    `{"model":"chat","requests":51}`,
		"duration":    `{"model":"chat","durationSeconds":6}`,
		"tokens":      `{"model":"chat","maxTokens":33}`,
		"prompt":      `{"model":"chat","prompt":"` + strings.Repeat("a", 2001) + `"}`,
		"negative":    `{"model":"chat","requests":-1}`,
		"no model":    `{}`,
	} {
		if rec := loadtestCall(gw, keyA, body); rec.Code != http.StatusBadRequest {
			t.Errorf("%s: %d %s", name, rec.Code, rec.Body)
		}
	}
	if fm.calls.Load() != 0 {
		t.Fatal("a refused test sent requests")
	}
	// Flag values above the ceilings are clamped.
	lt := NewLoadTester(10000, 1000000, 24*time.Hour, 1000000)
	if lt.MaxConcurrency != ceilingConcurrency || lt.MaxRequests != ceilingRequests || lt.MaxDuration != ceilingDuration || lt.MaxTokens != ceilingTokens {
		t.Fatalf("ceilings not applied: %+v", lt)
	}
}

func TestLoadTestScopeAuthAndDisabled(t *testing.T) {
	fm := &fakeModel{tokens: 1}
	gw := loadGateway(t, fm)
	if rec := loadtestCall(gw, keyB, `{"model":"chat"}`); rec.Code != http.StatusNotFound {
		t.Fatalf("a model not visible to the key: %d", rec.Code)
	}
	if rec := loadtestCall(gw, "gk-wrong", `{"model":"chat"}`); rec.Code != http.StatusUnauthorized {
		t.Fatalf("bad key: %d", rec.Code)
	}
	gw.LoadTest = nil
	if rec := loadtestCall(gw, keyA, `{"model":"chat"}`); rec.Code != http.StatusNotFound {
		t.Fatalf("disabled endpoint: %d", rec.Code)
	}
}

func TestLoadTestOnePerNamespaceWithCooldown(t *testing.T) {
	fm := &fakeModel{ttft: 150 * time.Millisecond, tokens: 1}
	gw := loadGateway(t, fm)
	done := make(chan *httptest.ResponseRecorder)
	go func() { done <- loadtestCall(gw, keyA, `{"model":"chat","requests":2,"concurrency":2}`) }()
	for fm.calls.Load() == 0 {
		time.Sleep(time.Millisecond)
	}
	rec := loadtestCall(gw, keyA, `{"model":"chat","requests":1}`)
	if rec.Code != http.StatusTooManyRequests || rec.Header().Get("Retry-After") == "" {
		t.Fatalf("overlapping test: %d", rec.Code)
	}
	if first := <-done; first.Code != 200 {
		t.Fatalf("first test %d", first.Code)
	}
	if rec := loadtestCall(gw, keyA, `{"model":"chat","requests":1}`); rec.Code != http.StatusTooManyRequests ||
		!strings.Contains(rec.Body.String(), "apart") {
		t.Fatalf("cooldown not applied: %d %s", rec.Code, rec.Body)
	}
}

func TestLoadTestAbortsWhenEveryRequestFails(t *testing.T) {
	fm := &fakeModel{status: http.StatusInternalServerError}
	gw := loadGateway(t, fm)
	rec := loadtestCall(gw, keyA, `{"model":"chat","requests":50,"concurrency":1}`)
	var res LoadTestResult
	_ = json.Unmarshal(rec.Body.Bytes(), &res)
	if res.Stopped != "aborted" || res.Succeeded != 0 || res.Errors["500"] != loadTestAbortAfter || fm.calls.Load() != loadTestAbortAfter {
		t.Fatalf("%+v calls=%d", res, fm.calls.Load())
	}
}

func TestLoadTestStopsAtItsDuration(t *testing.T) {
	fm := &fakeModel{ttft: 100 * time.Millisecond, tokens: 1}
	gw := loadGateway(t, fm)
	rec := loadtestCall(gw, keyA, `{"model":"chat","requests":50,"concurrency":1,"durationSeconds":1}`)
	var res LoadTestResult
	_ = json.Unmarshal(rec.Body.Bytes(), &res)
	if res.Stopped != "duration" || res.Attempted < 5 || res.Attempted >= 50 {
		t.Fatalf("%+v", res)
	}
}

func TestLoadTestRespectsRateLimitsLikeRealTraffic(t *testing.T) {
	fm := &fakeModel{tokens: 1}
	gw := loadGateway(t, fm)
	gw.Quotas = &fakeQuota{ok: false}
	rec := loadtestCall(gw, keyA, `{"model":"chat","requests":20,"concurrency":2}`)
	var res LoadTestResult
	_ = json.Unmarshal(rec.Body.Bytes(), &res)
	if res.Succeeded != 0 || res.Errors["429"] == 0 || fm.calls.Load() != 0 {
		t.Fatalf("quota not applied to the test: %+v calls=%d", res, fm.calls.Load())
	}
}

func TestPercentiles(t *testing.T) {
	var v []float64
	for i := 1; i <= 100; i++ {
		v = append(v, float64(i))
	}
	d := dist(v)
	if d.P50 != 50 || d.P90 != 90 || d.P95 != 95 || d.P99 != 99 || d.Max != 100 || d.Samples != 100 {
		t.Fatalf("%+v", d)
	}
	if (dist(nil) != Dist{}) {
		t.Fatal("empty")
	}
}

type fakeQuota struct{ ok bool }

func (f *fakeQuota) Check(_ context.Context, _ string, _ time.Time) (bool, string, int64, int64, error) {
	return f.ok, "q", 100, 100, nil
}
func (f *fakeQuota) Add(string, int64, time.Time) {}
