// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

func idemCall(h http.Handler, key, idem, body string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+key)
	if idem != "" {
		req.Header.Set("Idempotency-Key", idem)
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	return rec
}

const idemBody = `{"model":"chat","messages":[{"role":"user","content":"hi"}]}`

func TestIdempotentRepeatReturnsStoredReplyAndDoesNotBillTwice(t *testing.T) {
	gw, up, reg := newGateway(t, defaultRoutes)
	gw.Idempotency = NewIdempotencyStore(time.Hour, 10)

	first := idemCall(gw, keyA, "k-1", idemBody)
	// Same body with different key order and whitespace is the same request.
	second := idemCall(gw, keyA, "k-1", `{ "messages":[{"content":"hi","role":"user"}], "model":"chat" }`)
	if first.Code != 200 || second.Code != 200 {
		t.Fatalf("codes %d %d", first.Code, second.Code)
	}
	if first.Body.String() != second.Body.String() {
		t.Fatalf("replay differs:\n%s\n%s", first.Body, second.Body)
	}
	if second.Header().Get("Idempotent-Replayed") != "true" || first.Header().Get("Idempotent-Replayed") != "" {
		t.Fatalf("replay header: %v / %v", first.Header(), second.Header())
	}
	if second.Header().Get("Content-Type") != "application/json" || second.Header().Get("X-Gryvia-Model-Namespace") != "team-a" {
		t.Fatalf("headers not replayed: %v", second.Header())
	}
	if len(up.bodies) != 1 {
		t.Fatalf("upstream called %d times, want 1", len(up.bodies))
	}
	if got := testutil.ToFloat64(gw.Meter.tokens.WithLabelValues("team-a", "chat", "output")); got != 5 {
		t.Fatalf("output tokens billed = %v, want 5 (once)", got)
	}
	if got := testutil.ToFloat64(gw.Meter.replays.WithLabelValues("team-a")); got != 1 {
		t.Fatalf("replays = %v", got)
	}
	_ = reg
}

func TestIdempotencyKeyWithDifferentBodyIsAnError(t *testing.T) {
	gw, up, _ := newGateway(t, defaultRoutes)
	gw.Idempotency = NewIdempotencyStore(time.Hour, 10)
	idemCall(gw, keyA, "k-1", idemBody)
	rec := idemCall(gw, keyA, "k-1", `{"model":"chat","messages":[{"role":"user","content":"other"}]}`)
	if rec.Code != http.StatusUnprocessableEntity || !strings.Contains(rec.Body.String(), "different request") {
		t.Fatalf("got %d %s", rec.Code, rec.Body)
	}
	if len(up.bodies) != 1 {
		t.Fatalf("a conflicting request reached the upstream")
	}
}

func TestIdempotencyKeysAreScopedPerNamespaceAndOptional(t *testing.T) {
	gw, up, _ := newGateway(t, func(url string) []Route {
		return []Route{{Model: "chat", Namespace: "platform", Service: "c", Upstream: url, ServedModel: "chat", Shared: true}}
	})
	gw.Idempotency = NewIdempotencyStore(time.Hour, 10)
	idemCall(gw, keyA, "same", idemBody)
	if rec := idemCall(gw, keyB, "same", idemBody); rec.Header().Get("Idempotent-Replayed") != "" {
		t.Fatal("another namespace got a replay")
	}
	idemCall(gw, keyA, "", idemBody)
	idemCall(gw, keyA, "", idemBody)
	if len(up.bodies) != 4 {
		t.Fatalf("upstream calls = %d, want 4", len(up.bodies))
	}
}

func TestIdempotencyKeyValidationAndDisabled(t *testing.T) {
	gw, up, _ := newGateway(t, defaultRoutes)
	// No store: the header is ignored.
	idemCall(gw, keyA, "k", idemBody)
	idemCall(gw, keyA, "k", idemBody)
	if len(up.bodies) != 2 {
		t.Fatalf("disabled store replayed")
	}
	gw.Idempotency = NewIdempotencyStore(time.Hour, 10)
	if rec := idemCall(gw, keyA, strings.Repeat("a", 256), idemBody); rec.Code != 400 {
		t.Fatalf("long key: %d", rec.Code)
	}
	if rec := idemCall(gw, keyA, "has space", idemBody); rec.Code != 400 {
		t.Fatalf("space key: %d", rec.Code)
	}
}

func TestIdempotencyStreamedReplyIsReplayedWithoutBillingTwice(t *testing.T) {
	gw, up, _ := newGateway(t, defaultRoutes)
	gw.Idempotency = NewIdempotencyStore(time.Hour, 10)
	body := `{"model":"chat","stream":true,"messages":[{"role":"user","content":"hi"}]}`
	first := idemCall(gw, keyA, "s-1", body)
	second := idemCall(gw, keyA, "s-1", body)
	if first.Body.String() != second.Body.String() || !strings.Contains(second.Body.String(), "[DONE]") {
		t.Fatalf("stream replay differs: %q vs %q", first.Body, second.Body)
	}
	if len(up.bodies) != 1 {
		t.Fatalf("upstream calls = %d", len(up.bodies))
	}
	if got := testutil.ToFloat64(gw.Meter.tokens.WithLabelValues("team-a", "chat", "output")); got != 3 {
		t.Fatalf("output tokens = %v", got)
	}
}

func TestIdempotencyServerErrorsAreNotStored(t *testing.T) {
	gw, _, _ := newGateway(t, func(string) []Route {
		return []Route{{Model: "chat", Namespace: "team-a", Service: "c", Upstream: "http://127.0.0.1:1", ServedModel: "chat"}}
	})
	gw.Idempotency = NewIdempotencyStore(time.Hour, 10)
	if rec := idemCall(gw, keyA, "e-1", idemBody); rec.Code != http.StatusBadGateway {
		t.Fatalf("got %d", rec.Code)
	}
	if gw.Idempotency.Len() != 0 {
		t.Fatal("a 502 was stored; a retry would never run again")
	}
}

func TestIdempotencyInFlightDuplicateIsRefusedNotRunTwice(t *testing.T) {
	release := make(chan struct{})
	var mu sync.Mutex
	calls := 0
	slow := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		calls++
		mu.Unlock()
		<-release
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"usage":{"prompt_tokens":1,"completion_tokens":1}}`))
	}))
	defer slow.Close()
	gw, _, _ := newGateway(t, func(string) []Route {
		return []Route{{Model: "chat", Namespace: "team-a", Service: "c", Upstream: slow.URL, ServedModel: "chat"}}
	})
	gw.Idempotency = NewIdempotencyStore(time.Hour, 10)
	done := make(chan *httptest.ResponseRecorder)
	go func() { done <- idemCall(gw, keyA, "f-1", idemBody) }()
	for gw.Idempotency.Len() == 0 {
		time.Sleep(time.Millisecond)
	}
	if rec := idemCall(gw, keyA, "f-1", idemBody); rec.Code != http.StatusConflict {
		t.Fatalf("in-flight duplicate: %d", rec.Code)
	}
	close(release)
	if rec := <-done; rec.Code != 200 {
		t.Fatalf("first: %d", rec.Code)
	}
	if rec := idemCall(gw, keyA, "f-1", idemBody); rec.Header().Get("Idempotent-Replayed") != "true" {
		t.Fatal("no replay after completion")
	}
	if calls != 1 {
		t.Fatalf("upstream calls %d", calls)
	}
}

func TestIdempotencyRetentionIsBounded(t *testing.T) {
	now := time.Date(2026, 10, 1, 0, 0, 0, 0, time.UTC)
	s := NewIdempotencyStore(time.Hour, 3)
	for _, k := range []string{"a", "b", "c"} {
		if st, _ := s.begin("ns", k, "fp", now); st != idemNew {
			t.Fatal(st)
		}
		s.finish("ns", k, &storedReply{status: 200, body: []byte("x")}, false)
		now = now.Add(time.Minute)
	}
	// Full: the entry closest to expiry (a) is evicted to admit d.
	if st, _ := s.begin("ns", "d", "fp", now); st != idemNew || s.Len() != 3 {
		t.Fatalf("state %v len %d", st, s.Len())
	}
	if st, _ := s.begin("ns", "a", "fp", now); st != idemNew {
		t.Fatalf("a should have been evicted, got %v", st)
	}
	// Expiry: after the TTL a key is new again.
	later := now.Add(2 * time.Hour)
	if st, _ := s.begin("ns", "b", "fp", later); st != idemNew {
		t.Fatalf("expired key state %v", st)
	}
	// A reply too large to keep leaves a marker, and a repeat is refused, not re-run.
	s.finish("ns", "b", nil, true)
	if st, _ := s.begin("ns", "b", "fp", later); st != idemUnstored {
		t.Fatalf("state %v", st)
	}
}
