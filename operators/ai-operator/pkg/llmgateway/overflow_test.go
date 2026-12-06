// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"
)

func TestParseOverflowPolicy(t *testing.T) {
	good := `{"providers":[{"name":"p","url":"https://x.example","region":"eu","models":{"chat":"m"}}],
		"allow":[{"namespaces":["*"],"regions":["eu"]}],"on":["cold"]}`
	if _, err := ParseOverflowPolicy([]byte(good)); err != nil {
		t.Fatal(err)
	}
	for name, bad := range map[string]string{
		"unknown field":   strings.Replace(good, `"namespaces"`, `"namespace":["a"],"namespaces"`, 1),
		"plain http":      strings.Replace(good, "https://", "http://", 1),
		"credentials url": strings.Replace(good, "https://", "https://u:p@", 1),
		"no region":       strings.Replace(good, `"region":"eu",`, "", 1),
		"no models":       strings.Replace(good, `{"chat":"m"}`, "{}", 1),
		"open rule":       strings.Replace(good, `,"regions":["eu"]`, "", 1),
		"unknown reason":  strings.Replace(good, `["cold"]`, `["always"]`, 1),
		"duplicate": strings.Replace(good, `"providers":[`,
			`"providers":[{"name":"p","url":"https://y.example","region":"eu","models":{"chat":"m"}},`, 1),
		"not json": "providers:",
	} {
		if _, err := ParseOverflowPolicy([]byte(bad)); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	allowed := strings.Replace(strings.Replace(good, "https://", "http://", 1), `"region"`, `"allowHTTP":true,"region"`, 1)
	if _, err := ParseOverflowPolicy([]byte(allowed)); err != nil {
		t.Errorf("allowHTTP: %v", err)
	}
}

func TestResidencyDefaultsToDeny(t *testing.T) {
	p := &OverflowPolicy{
		Providers: []OverflowProvider{
			{Name: "us", Region: "us", Models: map[string]string{"chat": "u", "code": "u"}},
			{Name: "eu", Region: "eu", Models: map[string]string{"chat": "e"}},
		},
		Allow: []ResidencyRule{
			{Namespaces: []string{"eu-team"}, Regions: []string{"eu"}},
			{Namespaces: []string{"any-team"}, Models: []string{"chat"}, Regions: []string{"*"}},
		},
	}
	names := func(ns, model string) string {
		var out []string
		for _, pr := range p.eligible(ns, model, OverflowCold) {
			out = append(out, pr.Name)
		}
		return strings.Join(out, ",")
	}
	for _, c := range []struct{ ns, model, want string }{
		{"eu-team", "chat", "eu"}, {"eu-team", "code", ""}, {"any-team", "chat", "us,eu"}, {"any-team", "code", ""},
		{"stranger", "chat", ""},
	} {
		if got := names(c.ns, c.model); got != c.want {
			t.Errorf("%s/%s = %q, want %q", c.ns, c.model, got, c.want)
		}
	}
	p.On = []string{OverflowSaturated}
	if len(p.eligible("eu-team", "chat", OverflowCold)) != 0 || len(p.eligible("eu-team", "chat", OverflowSaturated)) != 1 {
		t.Error("on is not honoured")
	}
	var none *OverflowPolicy
	if none.eligible("eu-team", "chat", OverflowCold) != nil {
		t.Error("a nil policy allows nothing")
	}
}

type partner struct {
	mu     sync.Mutex
	auth   []string
	bodies []string
}

func (p *partner) server(t *testing.T, status int) string {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		p.mu.Lock()
		p.auth = append(p.auth, r.Header.Get("Authorization"))
		p.bodies = append(p.bodies, r.URL.Path+" "+string(b))
		p.mu.Unlock()
		if status == http.StatusFound {
			http.Redirect(w, r, "http://elsewhere.invalid/", status)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(status)
		_, _ = w.Write([]byte(`{"choices":[],"usage":{"prompt_tokens":1000000,"completion_tokens":2000000},"from":"partner"}`))
	}))
	t.Cleanup(srv.Close)
	return srv.URL
}

func localRoute(url string) func(string) []Route {
	return func(string) []Route {
		return []Route{{Model: "chat", Namespace: "team-a", Service: "chat", Upstream: url, ServedModel: "local-chat",
			PriceIn: 1, PriceOut: 2}}
	}
}

func statusServer(t *testing.T, status int) string {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(status)
		_, _ = w.Write([]byte(`{"error":{"message":"local trouble"}}`))
	}))
	t.Cleanup(srv.Close)
	return srv.URL
}

func overflowPolicy(t *testing.T, urls ...string) *OverflowPolicy {
	t.Helper()
	keyFile := filepath.Join(t.TempDir(), "key")
	if err := os.WriteFile(keyFile, []byte("partner-secret\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	p := &OverflowPolicy{Allow: []ResidencyRule{{Namespaces: []string{"team-a"}, Regions: []string{"eu"}}}}
	for i, u := range urls {
		p.Providers = append(p.Providers, OverflowProvider{Name: "p" + string(rune('1'+i)), URL: u, Region: "eu",
			APIKeyFile: keyFile, Models: map[string]string{"chat": "partner-chat"}, CostInputPer1M: 0.25, CostOutputPer1M: 0.5})
	}
	return p
}

func chat(gw *Gateway, key string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(`{"model":"chat","messages":[]}`))
	req.Header.Set("Authorization", "Bearer "+key)
	w := httptest.NewRecorder()
	gw.ServeHTTP(w, req)
	return w
}

func TestOverflowOnLocalFailureIsAuthenticatedAndMetered(t *testing.T) {
	for status, reason := range map[int]string{503: OverflowUnavailable, 429: OverflowSaturated, 0: OverflowUnavailable} {
		local := "http://127.0.0.1:1" // nothing listens: connection refused
		if status != 0 {
			local = statusServer(t, status)
		}
		var down, redirecting, up partner
		gw, _, reg := newGateway(t, localRoute(local))
		gw.Overflow = overflowPolicy(t, down.server(t, 500), redirecting.server(t, http.StatusFound), up.server(t, 200))

		w := chat(gw, keyA)
		if w.Code != http.StatusOK || !strings.Contains(w.Body.String(), `"from":"partner"`) ||
			w.Header().Get("X-Gryvia-Overflow") != reason {
			t.Fatalf("local %d: %d %v %s", status, w.Code, w.Header(), w.Body)
		}
		if len(up.auth) != 1 || up.auth[0] != "Bearer partner-secret" ||
			!strings.HasPrefix(up.bodies[0], "/v1/chat/completions ") || !strings.Contains(up.bodies[0], `"model":"partner-chat"`) {
			t.Fatalf("provider saw %v %v", up.auth, up.bodies)
		}
		if got := testutil.ToFloat64(gw.Meter.overflowed.WithLabelValues("team-a", "chat", "p3", reason)); got != 1 {
			t.Fatalf("overflow counter = %v", got)
		}
		if n, _ := testutil.GatherAndCount(reg, "gryvia_llm_overflow_failures_total"); n != 2 {
			t.Fatalf("failure series = %d", n)
		}
		c := newFakeClient()
		if err := gw.Meter.Flush(context.Background(), c, gw.now()); err != nil {
			t.Fatal(err)
		}
		recs := usageRecords(t, c, "team-a")
		if len(recs) != 1 {
			t.Fatalf("records = %d", len(recs))
		}
		spec := recs[0].Object["spec"].(map[string]interface{})
		// 1M in and 2M out: the tenant pays the local price (1 + 4), the provider charges 0.25 + 1.
		if spec["provider"] != "p3" || fmt.Sprint(spec["cost"]) != "5" || fmt.Sprint(spec["providerCost"]) != "1.25" {
			t.Fatalf("spec = %v", spec)
		}
	}
}

func TestOverflowKeepsTheLocalAnswerWhenNothingElseMayOrCanServe(t *testing.T) {
	var up, down partner
	gw, _, _ := newGateway(t, func(string) []Route {
		u := statusServer(t, 503)
		return []Route{{Model: "chat", Namespace: "team-a", Service: "chat", Upstream: u, ServedModel: "chat", Shared: true}}
	})
	// team-b may use the shared model but no residency rule lets its prompts leave.
	gw.Overflow = overflowPolicy(t, up.server(t, 200))
	if w := chat(gw, keyB); w.Code != 503 || !strings.Contains(w.Body.String(), "local trouble") || len(up.bodies) != 0 {
		t.Fatalf("team-b: %d %s, provider requests %d", w.Code, w.Body, len(up.bodies))
	}
	// A failing provider's error is not shown to the caller.
	gw.Overflow = overflowPolicy(t, down.server(t, 401))
	if w := chat(gw, keyA); w.Code != 503 || !strings.Contains(w.Body.String(), "local trouble") || w.Header().Get("X-Gryvia-Overflow") != "" {
		t.Fatalf("team-a: %d %s", w.Code, w.Body)
	}
	// Other local errors are the caller's business and stay local.
	gw, _, _ = newGateway(t, localRoute(statusServer(t, 400)))
	gw.Overflow = overflowPolicy(t, up.server(t, 200))
	if w := chat(gw, keyA); w.Code != 400 || len(up.bodies) != 0 {
		t.Fatalf("400: %d, provider requests %d", w.Code, len(up.bodies))
	}
}

type wakes struct {
	mu sync.Mutex
	n  int
	ch chan struct{}
}

func (a *wakes) Wake(context.Context, string, string, time.Time) error {
	a.mu.Lock()
	a.n++
	a.mu.Unlock()
	a.ch <- struct{}{}
	return nil
}
func (a *wakes) Touch(context.Context, string, string, time.Time) error { return nil }

func TestColdModelIsServedByAProviderWhileItWakes(t *testing.T) {
	var up partner
	gw, local, _ := newGateway(t, func(u string) []Route {
		return []Route{{Model: "chat", Namespace: "team-a", Service: "chat", Upstream: u, ServedModel: "chat",
			ScaleToZero: true, Phase: PhaseScaledToZero, ColdStart: time.Minute, Idle: time.Minute}}
	})
	gw.Meter = NewMeter(prometheus.NewRegistry(), "gw-1")
	a := &wakes{ch: make(chan struct{}, 4)}
	gw.Activator = a
	gw.Overflow = overflowPolicy(t, up.server(t, 200))
	w := chat(gw, keyA)
	if w.Code != 200 || w.Header().Get("X-Gryvia-Overflow") != OverflowCold || len(local.bodies) != 0 {
		t.Fatalf("%d %v, local requests %d", w.Code, w.Header(), len(local.bodies))
	}
	select {
	case <-a.ch:
	case <-time.After(5 * time.Second):
		t.Fatal("the local model was not woken")
	}
}
