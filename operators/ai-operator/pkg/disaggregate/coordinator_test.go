// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package disaggregate

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

var testScope = Scope{Namespace: "team-a", Pool: "chat", Model: "chat", Revision: "v3"}
var testChat = []byte(`{"model":"engine-chat","messages":[{"role":"user","content":"hello"}],"max_tokens":16,"stream":true}`)

func testConfig(pre, dec string) Config {
	return Config{Pools: []PoolConfig{{
		Scope: testScope, ServedModel: "engine-chat", KVBytesPerToken: 1024, TemplateOverheadTokens: 32,
		MaxQueueTransferMillis: 100, RequireRDMA: true, LeaseSeconds: 30,
		Workers: []WorkerConfig{
			{ID: "p", Role: "prefill", URL: pre, AllowHTTP: true, TokenCapacity: 1000, KVCapacityBytes: 1024000, MaxInflight: 1},
			{ID: "d", Role: "decode", URL: dec, AllowHTTP: true, TokenCapacity: 1000, KVCapacityBytes: 1024000, MaxInflight: 1},
		},
		Links: []LinkConfig{{From: "p", To: "d", Transport: "rdma", BytesPerSecond: 1e9, LatencyMillis: 1}},
	}}}
}

func newTestCoordinator(t *testing.T, cfg Config, now func() time.Time) *Coordinator {
	t.Helper()
	c, err := NewCoordinator(cfg, &http.Client{Timeout: 5 * time.Second}, now)
	if err != nil {
		t.Fatal(err)
	}
	return c
}

func observation(cfg WorkerConfig, at time.Time) Inventory {
	return Inventory{Scope: testScope, WorkerID: cfg.ID, Role: cfg.Role, Ready: true,
		ObservedAt: at, FreeTokens: cfg.TokenCapacity, FreeKVBytes: cfg.KVCapacityBytes,
		AvailableSlots: cfg.MaxInflight, QueueMillis: 1}
}

func populateInventory(c *Coordinator, now time.Time) {
	p := c.pools[testScope]
	for _, w := range p.workers {
		w.inventory, w.valid = observation(w.cfg, now), true
	}
}

func TestStrictDisaggregateConfiguration(t *testing.T) {
	cfg := testConfig("http://p", "http://d")
	raw, _ := json.Marshal(cfg)
	if _, err := ParseConfig(raw); err != nil {
		t.Fatal(err)
	}
	for _, mutate := range []func(*Config){
		func(c *Config) { c.Pools[0].Workers[1].URL = c.Pools[0].Workers[0].URL },
		func(c *Config) { c.Pools[0].Workers[0].AllowHTTP = false },
		func(c *Config) { c.Pools[0].Workers[0].URL = "https://p/path" },
		func(c *Config) { c.Pools[0].Workers[0].TokenCapacity = 0 },
		func(c *Config) { c.Pools[0].Links[0].Transport = "tcp" },
		func(c *Config) { c.Pools[0].Links[0].To = "p" },
		func(c *Config) { c.Pools[0].Links[0].BytesPerSecond = 0 },
		func(c *Config) { c.Pools[0].KVBytesPerToken = 0 },
		func(c *Config) { c.Pools[0].LeaseSeconds = 5 },
	} {
		bad := testConfig("http://p", "http://d")
		mutate(&bad)
		if _, err := NewCoordinator(bad, nil, nil); err == nil {
			t.Fatalf("invalid configuration accepted: %+v", bad)
		}
	}
	if _, err := ParseConfig(append(raw, []byte(" {}")...)); err == nil {
		t.Fatal("trailing configuration accepted")
	}
	if _, err := ParseConfig([]byte(`{"pools":[],"unknown":true}`)); err == nil {
		t.Fatal("unknown configuration accepted")
	}
}

func TestDemandBoundAndCompatibility(t *testing.T) {
	cfg := testConfig("http://p", "http://d").Pools[0]
	d, err := estimateDemand(cfg, testChat)
	if err != nil || d.DecodeTokens != 16 || d.PromptTokens != int64(len(testChat))+32 ||
		d.PromptKVBytes != d.PromptTokens*1024 || d.DecodeKVBytes != (d.PromptTokens+16)*1024 {
		t.Fatalf("demand: %+v %v", d, err)
	}
	for _, bad := range []string{
		`{"model":"wrong","messages":[{"role":"user","content":"hi"}],"max_tokens":10}`,
		`{"model":"engine-chat","messages":[{"role":"user","content":"hi"}]}`,
		`{"model":"engine-chat","messages":[{"role":"user","content":"hi"}],"max_tokens":-1}`,
		`{"model":"engine-chat","messages":[{"role":"user","content":[]}],"max_tokens":10}`,
		`{"model":"engine-chat","messages":[{"role":"tool","content":"hi"}],"max_tokens":10}`,
		`{"model":"engine-chat","messages":[{"role":"user","content":"hi"}],"max_tokens":10,"n":2}`,
		`{"model":"engine-chat","messages":[{"role":"user","content":"hi"}],"max_tokens":10,"tools":[]}`,
	} {
		if _, err := estimateDemand(cfg, []byte(bad)); err == nil {
			t.Fatalf("unsupported request accepted: %s", bad)
		}
	}
}

func TestAtomicPairAdmissionAndQuarantine(t *testing.T) {
	now := time.Now()
	c := newTestCoordinator(t, testConfig("http://p", "http://d"), func() time.Time { return now })
	populateInventory(c, now)
	p := c.pools[testScope]
	d, _ := estimateDemand(p.cfg, testChat)
	var wg sync.WaitGroup
	leases := make(chan *reservation, 32)
	for i := 0; i < 32; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if lease, reason := c.reserve(p, d, now); lease != nil {
				leases <- lease
			} else if reason != "no_capacity" {
				t.Errorf("unexpected rejection: %s", reason)
			}
		}()
	}
	wg.Wait()
	close(leases)
	if len(leases) != 1 {
		t.Fatalf("pair was not reserved atomically: %d", len(leases))
	}
	lease := <-leases
	if lease.prefill.active != 1 || lease.decode.active != 1 ||
		lease.prefill.kvBytes != d.PromptKVBytes || lease.decode.kvBytes != d.DecodeKVBytes {
		t.Fatal("pair budget mismatch")
	}
	lease.release(false, true)
	lease.release(true, true) // no duplicate release or fence removal
	if lease.prefill.active != 0 || lease.decode.active != 0 || lease.prefill.tokens != 0 || lease.decode.kvBytes != 0 {
		t.Fatal("release did not return reserved capacity")
	}
	if got, reason := c.reserve(p, d, now); got != nil || reason != "inventory_unavailable" {
		t.Fatalf("cleanup failure did not quarantine prefill: %s", reason)
	}
	now = lease.expires.Add(time.Second)
	populateInventory(c, now)
	lease, reason := c.reserve(p, d, now)
	if lease == nil {
		t.Fatalf("lease expiry and fresh inventory did not recover worker: %s", reason)
	}
	lease.release(true, true)
	p.workers["d"].inventory.FreeKVBytes = d.DecodeKVBytes - 1
	if got, reason := c.reserve(p, d, now); got != nil || reason != "no_capacity" {
		t.Fatalf("KV byte budget bypassed: %s", reason)
	}
	p.workers["d"].inventory.FreeKVBytes = 1024000
	p.workers["d"].inventory.ObservedAt = now.Add(-InventoryFreshness - time.Second)
	if got, reason := c.reserve(p, d, now); got != nil || reason != "inventory_unavailable" {
		t.Fatalf("stale inventory used: %s", reason)
	}
}

type adapterFixture struct {
	prefills, decodes, preRelease, decRelease atomic.Int32
	badTicket                                 atomic.Bool
	failRelease                               atomic.Bool
	badInventory                              atomic.Bool
	now                                       func() time.Time
}

func (f *adapterFixture) server(t *testing.T, role, id string) *httptest.Server {
	t.Helper()
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		if r.Header.Get("Authorization") != "" {
			t.Error("unexpected forwarded user credential")
		}
		switch r.URL.Path {
		case InventoryPath:
			inv := observation(WorkerConfig{ID: id, Role: role, TokenCapacity: 1000, KVCapacityBytes: 1024000, MaxInflight: 1}, f.now())
			if f.badInventory.Load() && role == "decode" {
				inv.Revision = "foreign"
			}
			_ = json.NewEncoder(w).Encode(inv)
		case PrefillPath:
			f.prefills.Add(1)
			var req PrefillRequest
			if role != "prefill" || json.NewDecoder(r.Body).Decode(&req) != nil ||
				req.Scope != testScope || req.PrefillID != "p" || req.DecodeID != "d" ||
				req.Transport != "rdma" || req.RequestID == "" || len(req.Request) == 0 {
				t.Error("invalid prefill request")
				w.WriteHeader(400)
				return
			}
			ticket := Ticket{Scope: req.Scope, RequestID: req.RequestID, PrefillID: req.PrefillID,
				DecodeID: req.DecodeID, Transport: req.Transport, TransferToken: "opaque-token",
				PromptTokens: 12, KVBytes: 12288, ExpiresAt: req.ExpiresAt}
			if f.badTicket.Load() {
				ticket.DecodeID = "foreign"
			}
			_ = json.NewEncoder(w).Encode(ticket)
		case DecodePath:
			f.decodes.Add(1)
			var req DecodeRequest
			if role != "decode" || json.NewDecoder(r.Body).Decode(&req) != nil || !ticketValid(req.Ticket, req.StageLease, f.now()) ||
				req.Ticket.TransferToken != "opaque-token" || !strings.Contains(string(req.Request), "hello") {
				t.Error("invalid decode request")
				w.WriteHeader(400)
				return
			}
			w.Header().Set("Content-Type", "text/event-stream")
			fmt.Fprint(w, "data: {\"choices\":[],\"usage\":{\"prompt_tokens\":12,\"completion_tokens\":3}}\n\ndata: [DONE]\n\n")
		case ReleasePath:
			var lease StageLease
			if json.NewDecoder(r.Body).Decode(&lease) != nil || lease.Scope != testScope || lease.RequestID == "" {
				t.Error("invalid release request")
				w.WriteHeader(400)
				return
			}
			if role == "prefill" {
				f.preRelease.Add(1)
				if f.failRelease.Load() {
					w.WriteHeader(503)
					return
				}
			} else {
				f.decRelease.Add(1)
			}
			w.WriteHeader(204)
		default:
			w.WriteHeader(404)
		}
	}))
	t.Cleanup(s.Close)
	return s
}

func dispatchStatus(t *testing.T, err error, want int) {
	t.Helper()
	var d *DispatchError
	if !errors.As(err, &d) || d.Status != want {
		t.Fatalf("expected dispatch status %d, got %v", want, err)
	}
}

func TestDisaggregateLiveProtocolAndStreamReservation(t *testing.T) {
	f := &adapterFixture{now: time.Now}
	p, d := f.server(t, "prefill", "p"), f.server(t, "decode", "d")
	c := newTestCoordinator(t, testConfig(p.URL, d.URL), time.Now)
	ctx := context.Background()
	// No dispatch before authenticated adapter inventory arrives.
	_, err := c.Dispatch(ctx, testScope, "/v1/chat/completions", testChat)
	dispatchStatus(t, err, http.StatusServiceUnavailable)
	c.Refresh(ctx)
	resp, err := c.Dispatch(ctx, testScope, "/v1/chat/completions", testChat)
	if err != nil {
		t.Fatal(err)
	}
	if f.prefills.Load() != 1 || f.decodes.Load() != 1 || f.preRelease.Load() != 0 {
		t.Fatal("stage ordering or premature cleanup")
	}
	_, err = c.Dispatch(ctx, testScope, "/v1/chat/completions", testChat)
	dispatchStatus(t, err, http.StatusTooManyRequests)
	raw, err := io.ReadAll(resp.Body)
	if err != nil || !strings.Contains(string(raw), "[DONE]") {
		t.Fatalf("decode stream not preserved: %s %v", raw, err)
	}
	_ = resp.Body.Close()
	_ = resp.Body.Close()
	if f.preRelease.Load() != 1 || f.decRelease.Load() != 1 {
		t.Fatal("stream close must release both stages exactly once")
	}
	resp, err = c.Dispatch(ctx, testScope, "/v1/chat/completions", testChat)
	if err != nil {
		t.Fatal("capacity did not recover", err)
	}
	_ = resp.Body.Close()
	foreign := testScope
	foreign.Namespace = "other"
	_, err = c.Dispatch(ctx, foreign, "/v1/chat/completions", testChat)
	dispatchStatus(t, err, http.StatusServiceUnavailable)
	if f.prefills.Load() != 2 || f.decodes.Load() != 2 {
		t.Fatal("rejected dispatch reached a worker")
	}
}

func TestDisaggregateBadTicketAndCleanupFailure(t *testing.T) {
	f := &adapterFixture{now: time.Now}
	p, d := f.server(t, "prefill", "p"), f.server(t, "decode", "d")
	c := newTestCoordinator(t, testConfig(p.URL, d.URL), time.Now)
	ctx := context.Background()
	c.Refresh(ctx)
	f.badTicket.Store(true)
	f.failRelease.Store(true)
	_, err := c.Dispatch(ctx, testScope, "/v1/chat/completions", testChat)
	dispatchStatus(t, err, http.StatusBadGateway)
	if f.decodes.Load() != 0 || f.preRelease.Load() != 1 || f.decRelease.Load() != 1 {
		t.Fatal("invalid ticket reached decode or cleanup was skipped")
	}
	f.badTicket.Store(false)
	f.failRelease.Store(false)
	c.Refresh(ctx)
	_, err = c.Dispatch(ctx, testScope, "/v1/chat/completions", testChat)
	dispatchStatus(t, err, http.StatusServiceUnavailable)
	if f.prefills.Load() != 1 {
		t.Fatal("fresh inventory removed remote cleanup quarantine")
	}
}

func TestDisaggregateCancellationAndForeignInventory(t *testing.T) {
	f := &adapterFixture{now: time.Now}
	p, d := f.server(t, "prefill", "p"), f.server(t, "decode", "d")
	c := newTestCoordinator(t, testConfig(p.URL, d.URL), time.Now)
	f.badInventory.Store(true)
	c.Refresh(context.Background())
	_, err := c.Dispatch(context.Background(), testScope, "/v1/chat/completions", testChat)
	dispatchStatus(t, err, http.StatusServiceUnavailable)
	f.badInventory.Store(false)
	c.Refresh(context.Background())
	ctx, cancel := context.WithCancel(context.Background())
	resp, err := c.Dispatch(ctx, testScope, "/v1/chat/completions", testChat)
	if err != nil {
		cancel()
		t.Fatal(err)
	}
	cancel()
	// context cancellation triggers cleanup even before explicit Close.
	deadline := time.Now().Add(3 * time.Second)
	for f.preRelease.Load() != 1 || f.decRelease.Load() != 1 {
		if time.Now().After(deadline) {
			t.Fatal("cancellation did not release both stages")
		}
		time.Sleep(10 * time.Millisecond)
	}
	_ = resp.Body.Close()
	if f.preRelease.Load() != 1 || f.decRelease.Load() != 1 {
		t.Fatal("cancellation plus close released twice")
	}
}
