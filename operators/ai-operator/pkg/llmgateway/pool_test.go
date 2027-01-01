// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

var poolNow = time.Date(2026, 12, 31, 10, 0, 0, 0, time.UTC)

func testPool(t *testing.T) *PoolRouter {
	t.Helper()
	p, err := NewPoolRouter()
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func poolRoute(name, upstream string) Route {
	return Route{Model: "chat", Namespace: "team-a", Service: name, UID: name + "-uid", Upstream: upstream,
		ServedModel: "chat-v3", Pool: "chat", PoolRevision: "v3", PoolMaxInflight: 4, PoolMaxWork: 10000,
		PoolReady: true, PoolSafe: true, PriceIn: 1, PriceOut: 2}
}

func poolKey() Key { return Key{Namespace: "team-a", Tenant: "tenant-a"} }

func poolBody(t *testing.T, raw string) map[string]interface{} {
	t.Helper()
	var body map[string]interface{}
	if err := json.Unmarshal([]byte(raw), &body); err != nil {
		t.Fatal(err)
	}
	return body
}

func TestPoolWorkEstimate(t *testing.T) {
	for _, tc := range []struct {
		path, body string
		want       int64
		bad        bool
	}{
		{"/v1/chat/completions", `{"max_tokens":100}`, 110, false},
		{"/v1/chat/completions", `{"max_tokens":100,"max_completion_tokens":150,"n":2}`, 320, false},
		{"/v1/chat/completions", `{}`, 1034, false},
		{"/v1/completions", `{"prompt":["a","b"],"max_tokens":100,"best_of":2}`, 420, false},
		{"/v1/completions", `{"prompt":[1,2,3],"max_tokens":100}`, 110, false},
		{"/v1/embeddings", `{}`, 10, false},
		{"/v1/chat/completions", `{"max_tokens":-1}`, 0, true},
		{"/v1/chat/completions", `{"max_tokens":1.1}`, 0, true},
		{"/v1/chat/completions", `{"n":129}`, 0, true},
		{"/v1/chat/completions", `{"max_completion_tokens":"100"}`, 0, true},
	} {
		got, err := workEstimate(tc.path, make([]byte, 40), poolBody(t, tc.body))
		if (err != nil) != tc.bad || got != tc.want {
			t.Fatalf("%s %s: work=%d err=%v, wanted %d", tc.path, tc.body, got, err, tc.want)
		}
	}
}

func TestPoolAtomicReservationsAndIsolation(t *testing.T) {
	p := testPool(t)
	a, b := poolRoute("a", "http://a"), poolRoute("b", "http://b")
	a.PoolMaxInflight, b.PoolMaxInflight = 1, 1
	a.PoolMaxWork, b.PoolMaxWork = 100, 100
	foreign := b
	foreign.Namespace, foreign.Shared, foreign.Service = "foreign", true, "foreign"
	revision := b
	revision.Service, revision.PoolRevision = "revision", "v4"
	price := b
	price.Service, price.PriceIn = "price", 0
	stale := b
	stale.Service, stale.PoolReady = "stale", false
	unsafe := b
	unsafe.Service, unsafe.PoolSafe = "canary", false
	routes := []Route{foreign, revision, price, stale, unsafe, b, a}
	var digest [32]byte
	var wg sync.WaitGroup
	var acquired atomic.Int32
	leases := make(chan *poolLease, 20)
	for i := 0; i < 20; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			chosen, lease, why := p.acquire(a, routes, poolKey(), 60, digest, false, poolNow)
			if lease == nil {
				if why != "saturated" {
					t.Errorf("unexpected rejection: %s", why)
				}
				return
			}
			if chosen.Service != "a" && chosen.Service != "b" {
				t.Errorf("cross-boundary route selected: %+v", chosen)
			}
			acquired.Add(1)
			leases <- lease
		}()
	}
	wg.Wait()
	close(leases)
	if acquired.Load() != 2 {
		t.Fatalf("expected exactly two concurrent reservations, got %d", acquired.Load())
	}
	for lease := range leases {
		lease.finish(poolNow, poolNeutral, false)
		lease.finish(poolNow, poolFailed, false) // idempotent release
	}
	_, lease, _ := p.acquire(a, routes, poolKey(), 100, digest, false, poolNow)
	if lease == nil {
		t.Fatal("completed reservations not released")
	}
	lease.finish(poolNow, poolHealthy, false)
	for _, state := range p.states {
		if state.active != 0 || state.work != 0 || state.failures != 0 {
			t.Fatalf("leaked reservation or duplicate release: %+v", state)
		}
	}
}

func TestPoolAffinityScopedAndPressureBounded(t *testing.T) {
	p := testPool(t)
	a, b := poolRoute("a", "http://a"), poolRoute("b", "http://b")
	body := poolBody(t, `{"messages":[{"role":"system","content":"This long system prompt is shared only by requests from this authenticated tenant."},{"role":"user","content":"hello"}]}`)
	digest, ok := p.prefixKey(poolKey(), a, "/v1/chat/completions", body)
	if !ok {
		t.Fatal("eligible system prefix not recognized")
	}
	other := poolKey()
	other.Tenant = "other-tenant"
	if d, ok := p.prefixKey(other, a, "/v1/chat/completions", body); !ok || d == digest {
		t.Fatal("affinity leaked across authenticated tenant")
	}
	newRevision := a
	newRevision.PoolRevision = "v4"
	if d, ok := p.prefixKey(poolKey(), newRevision, "/v1/chat/completions", body); !ok || d == digest {
		t.Fatal("affinity reused across revision")
	}
	if _, ok := p.prefixKey(poolKey(), a, "/v1/embeddings", body); ok {
		t.Fatal("embeddings should not learn a chat prefix")
	}
	// Establish affinity to b while a is unavailable.
	_, warm, why := p.acquire(a, []Route{b}, poolKey(), 100, digest, true, poolNow)
	if warm == nil || why != "pressure" {
		t.Fatal("cold route not selected")
	}
	warm.finish(poolNow, poolHealthy, true)
	route, hit, why := p.acquire(a, []Route{a, b}, poolKey(), 100, digest, true, poolNow)
	if hit == nil || route.Service != "b" || why != "affinity" {
		t.Fatalf("warm route not preferred: %v %s", route, why)
	}
	// b is now busier by 25 percentage points (above affinity slack).
	route, next, why := p.acquire(a, []Route{a, b}, poolKey(), 100, digest, true, poolNow)
	if next == nil || route.Service != "a" || why != "pressure" {
		t.Fatalf("cache hint overrode pressure protection: %v %s", route, why)
	}
	hit.finish(poolNow, poolHealthy, true)
	next.finish(poolNow, poolNeutral, false)
	route, expired, why := p.acquire(a, []Route{a, b}, poolKey(), 100, digest, true, poolNow.Add(poolAffinityTTL))
	if expired == nil || route.Service != "a" || why != "pressure" {
		t.Fatal("expired cache hint influenced routing")
	}
	expired.finish(poolNow.Add(poolAffinityTTL), poolNeutral, false)
}

func TestPoolCircuitBreakerAndHalfOpen(t *testing.T) {
	p := testPool(t)
	a := poolRoute("a", "http://a")
	var digest [32]byte
	_, old, _ := p.acquire(a, []Route{a}, poolKey(), 1, digest, false, poolNow)
	if old == nil {
		t.Fatal("initial lease missing")
	}
	for i := 0; i < poolFailureLimit; i++ {
		_, lease, _ := p.acquire(a, []Route{a}, poolKey(), 1, digest, false, poolNow)
		if lease == nil {
			t.Fatalf("breaker opened too early on %d", i)
		}
		lease.finish(poolNow, poolFailed, false)
	}
	old.finish(poolNow, poolHealthy, false) // completion from before opening
	if _, lease, _ := p.acquire(a, []Route{a}, poolKey(), 1, digest, false, poolNow); lease != nil {
		t.Fatal("old success reopened a failed circuit")
	}
	later := poolNow.Add(poolCooldown)
	_, probe, _ := p.acquire(a, []Route{a}, poolKey(), 1, digest, false, later)
	if probe == nil {
		t.Fatal("cooldown did not admit a probe")
	}
	if _, lease, _ := p.acquire(a, []Route{a}, poolKey(), 1, digest, false, later); lease != nil {
		t.Fatal("multiple half-open probes admitted")
	}
	probe.finish(later, poolHealthy, false)
	_, recovered, _ := p.acquire(a, []Route{a}, poolKey(), 1, digest, false, later)
	if recovered == nil {
		t.Fatal("successful probe did not close breaker")
	}
	recovered.finish(later, poolNeutral, false)
}

func TestPoolHardBounds(t *testing.T) {
	p := testPool(t)
	a := poolRoute("a", "http://a")
	var digest [32]byte
	for i := 0; i < maxPoolRoutes; i++ {
		p.states[poolRouteID{"ns", fmt.Sprint(i), "uid"}] = &poolState{active: 1, lastUsed: poolNow}
	}
	if _, lease, _ := p.acquire(a, []Route{a}, poolKey(), 1, digest, false, poolNow); lease != nil {
		t.Fatal("state limit bypassed")
	}
	for _, state := range p.states {
		state.active = 0
		state.lastUsed = poolNow.Add(-poolStateTTL)
	}
	_, recovered, _ := p.acquire(a, []Route{a}, poolKey(), 1, digest, false, poolNow)
	if recovered == nil || len(p.states) != 1 {
		t.Fatal("idle state was not reclaimed")
	}
	recovered.finish(poolNow, poolNeutral, false)
	for i := 0; i < maxPoolAffinity+1; i++ {
		digest[0], digest[1], digest[2] = byte(i), byte(i>>8), byte(i>>16)
		p.remember(digest, a.poolID(), poolNow)
	}
	if len(p.affinity) != maxPoolAffinity || p.lru.Len() != maxPoolAffinity {
		t.Fatal("unbounded affinity cache")
	}
}

func TestPoolRoutePublicationRequiresCurrentReadiness(t *testing.T) {
	svc := gryviav1.GryviaInferenceService{
		ObjectMeta: metav1.ObjectMeta{Name: "a", Namespace: "team-a", UID: "uid", Generation: 2, Annotations: map[string]string{
			AnnotationModel: "chat", AnnotationRoutingPool: "chat", AnnotationRoutingRevision: "v3",
			AnnotationRoutingMaxInflight: "4", AnnotationRoutingMaxWork: "10000",
		}},
		Status: gryviav1.GryviaInferenceServiceStatus{Endpoint: "http://a", ReadyReplicas: 1, Phase: "Ready",
			Conditions: []metav1.Condition{{Type: "InferenceReady", Status: metav1.ConditionTrue, ObservedGeneration: 1}}},
	}
	items := []gryviav1.GryviaInferenceService{svc}
	r := routesFrom(items, 0, 0)[0]
	if !r.poolConfigured() || r.PoolReady {
		t.Fatal("stale readiness accepted")
	}
	items[0].Status.Conditions[0].ObservedGeneration = 2
	r = routesFrom(items, 0, 0)[0]
	if !r.PoolReady {
		t.Fatal("current readiness not recognized")
	}
	items[0].Spec.Canary = &gryviav1.CanaryConfig{Enabled: true}
	if routesFrom(items, 0, 0)[0].poolConfigured() {
		t.Fatal("weighted canary bypass allowed")
	}
	items[0].Spec.Canary = nil
	items[0].Annotations[AnnotationRoutingMaxWork] = "0"
	if routesFrom(items, 0, 0)[0].poolConfigured() {
		t.Fatal("invalid capacity accepted")
	}
}

func TestGatewayPoolRoutesAndShedsWithoutRetry(t *testing.T) {
	var servedA, servedB atomic.Int32
	started := make(chan struct{}, 1)
	release := make(chan struct{})
	serverA := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if servedA.Add(1) == 1 {
			started <- struct{}{}
			select {
			case <-release:
			case <-r.Context().Done():
				return
			}
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"usage":{"prompt_tokens":10,"completion_tokens":2}}`)
	}))
	defer serverA.Close()
	serverB := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		servedB.Add(1)
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, `{"usage":{"prompt_tokens":10,"completion_tokens":2}}`)
	}))
	defer serverB.Close()
	a, b := poolRoute("a", serverA.URL), poolRoute("b", serverB.URL)
	a.PoolMaxInflight, b.PoolMaxInflight = 1, 1
	b.PoolReady = false
	reg := prometheus.NewRegistry()
	g := &Gateway{Source: staticSource{keys: map[string]Key{HashKey(keyA): poolKey()}, routes: []Route{a, b}},
		Meter: NewMeter(reg, "pool-test"), Pools: testPool(t), Now: func() time.Time { return poolNow },
		Overflow: &OverflowPolicy{
			Providers: []OverflowProvider{{Name: "overflow", URL: serverB.URL, Region: "local",
				Models: map[string]string{"chat": "chat"}, AllowHTTP: true}},
			Allow: []ResidencyRule{{Namespaces: []string{"team-a"}, Regions: []string{"local"}}},
			On:    []string{OverflowSaturated},
		},
	}
	done := make(chan *httptest.ResponseRecorder, 1)
	go func() { done <- call(t, g, "POST", "/v1/chat/completions", keyA, `{"model":"chat","max_tokens":10}`) }()
	select {
	case <-started:
	case <-time.After(5 * time.Second):
		close(release)
		t.Fatal("first upstream never received request")
	}
	// No available member. Neither a second local send nor overflow occurs.
	rec := call(t, g, "POST", "/v1/chat/completions", keyA, `{"model":"chat","max_tokens":10}`)
	if rec.Code != http.StatusTooManyRequests || rec.Header().Get("Retry-After") == "" ||
		servedA.Load() != 1 || servedB.Load() != 0 {
		close(release)
		t.Fatalf("pool did not shed: status %d, served %d/%d", rec.Code, servedA.Load(), servedB.Load())
	}
	close(release)
	select {
	case rec := <-done:
		if rec.Code != http.StatusOK {
			t.Fatalf("active request failed: %s", rec.Body.String())
		}
	case <-time.After(5 * time.Second):
		t.Fatal("active request did not release")
	}
	b.PoolReady = true
	// A remains a valid anchor but may temporarily have no capacity.
	g.Source = staticSource{keys: map[string]Key{HashKey(keyA): poolKey()}, routes: []Route{a, b}}
	_, held, _ := g.Pools.acquire(a, []Route{a}, poolKey(), 1, [32]byte{}, false, poolNow)
	if held == nil {
		t.Fatal("could not simulate active work")
	}
	defer held.finish(poolNow, poolNeutral, false)
	rec = call(t, g, "POST", "/v1/chat/completions", keyA, `{"model":"chat","max_tokens":10}`)
	if rec.Code != http.StatusOK || servedB.Load() != 1 {
		t.Fatalf("alternate ready route not served: %d %s", rec.Code, rec.Body.String())
	}
	if testutil.ToFloat64(g.Meter.poolDecisions.WithLabelValues("saturated")) != 1 {
		t.Fatal("load shedding not metered")
	}
	rec = call(t, g, "POST", "/v1/chat/completions", keyB, `{"model":"chat"}`)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("unauthenticated request reached pool: %d", rec.Code)
	}
	rec = call(t, g, "POST", "/v1/chat/completions", keyA, `{"model":"chat","max_tokens":-1}`)
	if rec.Code != http.StatusBadRequest || !strings.Contains(rec.Body.String(), "max_tokens") {
		t.Fatal("invalid work estimate accepted")
	}
}

func TestPoolGatewayDoesNotFollowRedirects(t *testing.T) {
	var reached atomic.Int32
	outside := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		reached.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	defer outside.Close()
	inside := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, outside.URL, http.StatusTemporaryRedirect)
	}))
	defer inside.Close()
	a := poolRoute("a", inside.URL)
	g := &Gateway{Source: staticSource{keys: map[string]Key{HashKey(keyA): poolKey()}, routes: []Route{a}},
		Meter: NewMeter(prometheus.NewRegistry(), "redirect-test"), Pools: testPool(t)}
	rec := call(t, g, "POST", "/v1/chat/completions", keyA, `{"model":"chat","max_tokens":10}`)
	if rec.Code != http.StatusTemporaryRedirect || reached.Load() != 0 {
		t.Fatalf("pooled upstream redirected a request outside the service: %d (%d calls)", rec.Code, reached.Load())
	}
}
