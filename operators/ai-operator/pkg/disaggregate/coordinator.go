// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package disaggregate

import (
	"context"
	"encoding/json"
	"fmt"
	"math"
	"net/http"
	"sync"
	"time"
)

const (
	InventoryPath      = "/v1/gryvia/worker"
	PrefillPath        = "/v1/gryvia/prefill"
	DecodePath         = "/v1/gryvia/decode"
	ReleasePath        = "/v1/gryvia/release"
	InventoryFreshness = 20 * time.Second
	RefreshInterval    = 5 * time.Second
)

type Inventory struct {
	Scope
	WorkerID       string    `json:"workerID"`
	Role           string    `json:"role"`
	Ready          bool      `json:"ready"`
	ObservedAt     time.Time `json:"observedAt"`
	FreeTokens     int64     `json:"freeTokens"`
	FreeKVBytes    int64     `json:"freeKVBytes"`
	AvailableSlots int64     `json:"availableSlots"`
	QueueMillis    float64   `json:"queueMillis"`
}

type workerState struct {
	cfg                     WorkerConfig
	inventory               Inventory
	valid                   bool
	tokens, kvBytes, active int64
	quarantineUntil         time.Time
}

type poolState struct {
	cfg     PoolConfig
	workers map[string]*workerState
}

type Coordinator struct {
	mu        sync.Mutex
	refreshMu sync.Mutex
	pools     map[Scope]*poolState
	client    *http.Client
	now       func() time.Time
}

func NewCoordinator(cfg Config, client *http.Client, now func() time.Time) (*Coordinator, error) {
	if err := validateConfig(cfg); err != nil {
		return nil, err
	}
	if client == nil {
		client = &http.Client{Timeout: 10 * time.Minute}
	}
	local := *client
	local.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	if now == nil {
		now = time.Now
	}
	c := &Coordinator{pools: map[Scope]*poolState{}, client: &local, now: now}
	for _, pc := range cfg.Pools {
		// Copy slices so a caller cannot mutate routes after validation.
		pc.Workers = append([]WorkerConfig(nil), pc.Workers...)
		pc.Links = append([]LinkConfig(nil), pc.Links...)
		p := &poolState{cfg: pc, workers: map[string]*workerState{}}
		for _, w := range pc.Workers {
			p.workers[w.ID] = &workerState{cfg: w}
		}
		c.pools[pc.Scope] = p
	}
	return c, nil
}

func validInventory(inv Inventory, scope Scope, cfg WorkerConfig, now time.Time) bool {
	age := now.Sub(inv.ObservedAt)
	return inv.Scope == scope && inv.WorkerID == cfg.ID && inv.Role == cfg.Role && inv.Ready &&
		!inv.ObservedAt.IsZero() && age >= -time.Second && age <= InventoryFreshness &&
		inv.FreeTokens >= 0 && inv.FreeTokens <= maxTokens &&
		inv.FreeKVBytes >= 0 && inv.FreeKVBytes <= maxKVBytes &&
		inv.AvailableSlots >= 0 && inv.AvailableSlots <= 1024 &&
		valid(inv.QueueMillis) && inv.QueueMillis <= 600000
}

// Refresh fetches fresh engine-side inventories concurrently with a bounded
// fanout. Failed, invalid or stale observations make that worker unavailable;
// they do not erase outstanding reservations.
func (c *Coordinator) Refresh(ctx context.Context) {
	c.refreshMu.Lock()
	defer c.refreshMu.Unlock()
	type task struct {
		scope  Scope
		worker *workerState
	}
	var tasks []task
	for scope, p := range c.pools {
		for _, w := range p.workers {
			tasks = append(tasks, task{scope, w})
		}
	}
	sem := make(chan struct{}, 16)
	var wg sync.WaitGroup
	for _, t := range tasks {
		wg.Add(1)
		go func(t task) {
			defer wg.Done()
			select {
			case sem <- struct{}{}:
				defer func() { <-sem }()
			case <-ctx.Done():
				return
			}
			limited, cancel := context.WithTimeout(ctx, 2*time.Second)
			defer cancel()
			var inv Inventory
			err := c.readInventory(limited, t.worker.cfg, &inv)
			c.mu.Lock()
			t.worker.inventory = inv
			t.worker.valid = err == nil && validInventory(inv, t.scope, t.worker.cfg, c.now())
			c.mu.Unlock()
		}(t)
	}
	wg.Wait()
}

type Demand struct {
	PromptTokens  int64 `json:"promptTokens"`
	DecodeTokens  int64 `json:"decodeTokens"`
	PromptKVBytes int64 `json:"promptKVBytes"`
	DecodeKVBytes int64 `json:"decodeKVBytes"`
}

// estimateDemand requires a bounded explicit output allowance. Input work
// uses serialized request bytes plus configured template overhead, not a
// claim about actual engine tokenization. The prefill adapter must validate
// the actual token count against this conservative provisional reservation.
func estimateDemand(p PoolConfig, raw []byte) (Demand, error) {
	var body map[string]json.RawMessage
	if len(raw) > 16<<20 || json.Unmarshal(raw, &body) != nil || body == nil {
		return Demand{}, fmt.Errorf("invalid or oversized request")
	}
	var model string
	if json.Unmarshal(body["model"], &model) != nil || model != p.ServedModel {
		return Demand{}, fmt.Errorf("request model does not match configured served model")
	}
	var messages []struct {
		Role    string          `json:"role"`
		Content json.RawMessage `json:"content"`
	}
	if json.Unmarshal(body["messages"], &messages) != nil || len(messages) == 0 {
		return Demand{}, fmt.Errorf("disaggregation requires text chat messages")
	}
	for _, m := range messages {
		var text string
		if (m.Role != "system" && m.Role != "developer" && m.Role != "user" && m.Role != "assistant") ||
			json.Unmarshal(m.Content, &text) != nil || string(m.Content) == "null" {
			return Demand{}, fmt.Errorf("disaggregation supports text-only chat messages")
		}
	}
	for _, field := range []string{"tools", "functions", "tool_choice", "function_call", "adapter", "lora_request"} {
		if v := body[field]; len(v) != 0 && string(v) != "null" {
			return Demand{}, fmt.Errorf("disaggregation does not support %s", field)
		}
	}
	for _, field := range []string{"n", "best_of"} {
		if v := body[field]; len(v) != 0 && string(v) != "null" {
			var n int64
			if json.Unmarshal(v, &n) != nil || n != 1 {
				return Demand{}, fmt.Errorf("disaggregation requires %s=1", field)
			}
		}
	}
	var output int64
	for _, field := range []string{"max_tokens", "max_completion_tokens"} {
		if v := body[field]; len(v) != 0 && string(v) != "null" {
			var n int64
			if json.Unmarshal(v, &n) != nil || n <= 0 || n > maxTokens {
				return Demand{}, fmt.Errorf("%s must be a positive bounded integer", field)
			}
			output = max(output, n)
		}
	}
	prompt := int64(len(raw)) + p.TemplateOverheadTokens
	if output == 0 || prompt <= 0 || prompt > maxTokens || output > maxTokens-prompt ||
		p.KVBytesPerToken <= 0 || prompt+output > maxKVBytes/p.KVBytesPerToken {
		return Demand{}, fmt.Errorf("explicit output and KV demand must fit configured bounds")
	}
	return Demand{prompt, output, prompt * p.KVBytesPerToken, (prompt + output) * p.KVBytesPerToken}, nil
}

type reservation struct {
	coordinator     *Coordinator
	pool            *poolState
	prefill, decode *workerState
	link            LinkConfig
	demand          Demand
	expires         time.Time
	once            sync.Once
}

// reserve filters live inventories under one lock, applies both token and
// byte budgets, then invokes the existing pair planner. Capacity is reserved
// for both stages atomically; snapshots may already reflect part of our work,
// so deducting local reservations again is intentionally conservative.
func (c *Coordinator) reserve(p *poolState, d Demand, now time.Time) (*reservation, string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	workers := make([]Worker, 0, len(p.workers))
	links := make([]Link, 0, len(p.cfg.Links))
	prefillReady, decodeReady := false, false
	for _, w := range p.workers {
		i := w.inventory
		if !w.valid || !validInventory(i, p.cfg.Scope, w.cfg, now) || now.Before(w.quarantineUntil) {
			continue
		}
		prefillReady = prefillReady || w.cfg.Role == "prefill"
		decodeReady = decodeReady || w.cfg.Role == "decode"
		if w.active >= min(w.cfg.MaxInflight, i.AvailableSlots) {
			continue
		}
		free := min(w.cfg.TokenCapacity, i.FreeTokens) - w.tokens
		kv := min(w.cfg.KVCapacityBytes, i.FreeKVBytes) - w.kvBytes
		free = min(free, kv/p.cfg.KVBytesPerToken)
		if free <= 0 {
			continue
		}
		// Prefer less occupied workers on otherwise equal telemetry.
		delay := i.QueueMillis + float64(w.active)
		workers = append(workers, Worker{ID: w.cfg.ID, Tenant: p.cfg.Namespace, Model: p.cfg.Model,
			Revision: p.cfg.Revision, Role: w.cfg.Role, Ready: true, FreeTokens: free, QueueMillis: delay})
	}
	for _, l := range p.cfg.Links {
		if !p.cfg.RequireRDMA || l.Transport == "rdma" {
			links = append(links, Link{From: l.From, To: l.To, BytesPerSecond: l.BytesPerSecond, LatencyMillis: l.LatencyMillis})
		}
	}
	selected, ok, err := Select(Request{Tenant: p.cfg.Namespace, Model: p.cfg.Model, Revision: p.cfg.Revision,
		PromptTokens: d.PromptTokens, DecodeTokens: d.DecodeTokens, KVBytes: d.PromptKVBytes,
		MaxMillis: p.cfg.MaxQueueTransferMillis}, workers, links)
	if err != nil || !ok {
		if !prefillReady || !decodeReady {
			return nil, "inventory_unavailable"
		}
		return nil, "no_capacity"
	}
	pre, dec := p.workers[selected.Prefill], p.workers[selected.Decode]
	pre.tokens += d.PromptTokens
	pre.kvBytes += d.PromptKVBytes
	pre.active++
	dec.tokens += d.PromptTokens + d.DecodeTokens
	dec.kvBytes += d.DecodeKVBytes
	dec.active++
	seconds := p.cfg.LeaseSeconds
	if seconds == 0 {
		seconds = 600
	}
	var chosen LinkConfig
	for _, l := range p.cfg.Links {
		if l.From == selected.Prefill && l.To == selected.Decode {
			chosen = l
			break
		}
	}
	return &reservation{coordinator: c, pool: p, prefill: pre, decode: dec, link: chosen,
		demand: d, expires: now.Add(time.Duration(seconds) * time.Second)}, ""
}

func (r *reservation) release(prefillOK, decodeOK bool) {
	r.once.Do(func() {
		c := r.coordinator
		c.mu.Lock()
		defer c.mu.Unlock()
		r.prefill.tokens -= r.demand.PromptTokens
		r.prefill.kvBytes -= r.demand.PromptKVBytes
		r.prefill.active--
		r.decode.tokens -= r.demand.PromptTokens + r.demand.DecodeTokens
		r.decode.kvBytes -= r.demand.DecodeKVBytes
		r.decode.active--
		// If remote cleanup is uncertain, quarantine this worker until the
		// absolute adapter lease expires. A refresh must not clear this fence.
		if !prefillOK && r.expires.After(r.prefill.quarantineUntil) {
			r.prefill.quarantineUntil = r.expires
		}
		if !decodeOK && r.expires.After(r.decode.quarantineUntil) {
			r.decode.quarantineUntil = r.expires
		}
	})
}

// DispatchError exposes only a fixed reason, never worker URLs or tickets.
type DispatchError struct {
	Status int
	Reason string
}

func (e *DispatchError) Error() string { return "disaggregated inference: " + e.Reason }

func dispatchError(status int, reason string) error {
	return &DispatchError{Status: status, Reason: reason}
}

func safeActual(d Demand, actualTokens, actualBytes int64) bool {
	return actualTokens > 0 && actualTokens <= d.PromptTokens &&
		actualBytes > 0 && actualBytes <= d.PromptKVBytes &&
		actualTokens <= math.MaxInt64-d.DecodeTokens
}
