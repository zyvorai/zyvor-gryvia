// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"container/list"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"math"
	"net/url"
	"strconv"
	"sync"
	"time"
)

const (
	AnnotationRoutingPool        = "gryvia.io/llm-routing-pool"
	AnnotationRoutingRevision    = "gryvia.io/llm-routing-revision"
	AnnotationRoutingMaxInflight = "gryvia.io/llm-routing-max-inflight"
	AnnotationRoutingMaxWork     = "gryvia.io/llm-routing-max-work"

	maxPoolRoutes     = 4096
	maxPoolAffinity   = 8192
	poolAffinityTTL   = 5 * time.Minute
	poolStateTTL      = 10 * time.Minute
	poolFailureLimit  = 3
	poolCooldown      = 30 * time.Second
	poolAffinitySlack = 0.15
	maxOutputHint     = 1 << 20
	defaultOutputHint = 1024
)

type poolRouteID struct {
	namespace, service, uid string
}

func (r Route) poolID() poolRouteID {
	return poolRouteID{r.Namespace, r.Service, r.UID}
}

func parsePoolLimit(raw string, max int64) int64 {
	n, err := strconv.ParseInt(raw, 10, 64)
	if err != nil || n < 1 || n > max {
		return 0
	}
	return n
}

// poolCompatible keeps routing inside an already-authorized namespace and
// explicit model revision. Do not mix differently priced or differently
// exposed services, even when someone reuses a pool name.
func poolCompatible(anchor, candidate Route, key Key) bool {
	return key.CanUse(candidate) && anchor.Namespace == candidate.Namespace &&
		anchor.Pool == candidate.Pool && anchor.PoolRevision == candidate.PoolRevision &&
		anchor.Model == candidate.Model && anchor.ServedModel == candidate.ServedModel &&
		anchor.Shared == candidate.Shared && anchor.PriceIn == candidate.PriceIn &&
		anchor.PriceOut == candidate.PriceOut && candidate.poolConfigured()
}

func (r Route) poolConfigured() bool {
	u, err := url.Parse(r.Upstream)
	return !r.disaggregated() && r.PoolSafe && modelNameRE.MatchString(r.Pool) && modelNameRE.MatchString(r.PoolRevision) &&
		r.UID != "" && r.Namespace != "" && r.Service != "" && r.PoolMaxInflight > 0 &&
		r.PoolMaxInflight <= 1024 && r.PoolMaxWork > 0 && r.PoolMaxWork <= 1_000_000_000 &&
		err == nil && (u.Scheme == "http" || u.Scheme == "https") && u.Host != "" &&
		u.User == nil && u.RawQuery == "" && u.Fragment == "" &&
		!r.ScaleToZero && !math.IsNaN(r.PriceIn) && !math.IsNaN(r.PriceOut) &&
		!math.IsInf(r.PriceIn, 0) && !math.IsInf(r.PriceOut, 0) && r.PriceIn >= 0 && r.PriceOut >= 0
}

// workEstimate is a bounded gateway work proxy, not a tokenizer or a GPU
// memory reservation. Include the serialized request, output cap and
// completion fanout; never silently wrap or accept nonintegral hints.
func workEstimate(path string, encoded []byte, body map[string]interface{}) (int64, error) {
	read := func(name string, fallback, limit int64) (int64, error) {
		raw, ok := body[name]
		if !ok || raw == nil {
			return fallback, nil
		}
		n, ok := raw.(float64)
		if !ok || math.IsNaN(n) || math.IsInf(n, 0) || math.Trunc(n) != n || n < 1 || n > float64(limit) {
			return 0, fmt.Errorf("%s must be an integer between 1 and %d for pool routing", name, limit)
		}
		return int64(n), nil
	}
	input := max(int64(1), 1+(int64(len(encoded))-1)/4)
	if path == "/v1/embeddings" {
		return input, nil
	}
	output, err := read("max_tokens", 0, maxOutputHint)
	if err != nil {
		return 0, err
	}
	completion, err := read("max_completion_tokens", 0, maxOutputHint)
	if err != nil {
		return 0, err
	}
	output = max(output, completion)
	if output == 0 {
		output = defaultOutputHint
	}
	n, err := read("n", 1, 128)
	if err != nil {
		return 0, err
	}
	best, err := read("best_of", 1, 128)
	if err != nil {
		return 0, err
	}
	// Classical completions accepts a batch of prompts, each of which can
	// generate n/best_of outputs. A flat numeric token-ID array is one prompt.
	prompts := int64(1)
	if path == "/v1/completions" {
		if batch, ok := body["prompt"].([]interface{}); ok && len(batch) > 0 {
			if _, tokens := batch[0].(float64); !tokens {
				if len(batch) > 128 {
					return 0, fmt.Errorf("pool routing supports at most 128 prompts per completion request")
				}
				prompts = int64(len(batch))
			}
		}
	}
	fanout := max(n, best)
	if input > math.MaxInt64/fanout-output*prompts {
		return 0, fmt.Errorf("estimated pool work overflows")
	}
	return (input + output*prompts) * fanout, nil
}

type poolState struct {
	active, work        int64
	failures            int
	epoch               uint64
	openUntil, lastUsed time.Time
}

type affinityEntry struct {
	key     [32]byte
	id      poolRouteID
	expires time.Time
}

// PoolRouter owns only bounded, process-local state. Its random HMAC key
// prevents storing or exporting reusable prompt digests.
type PoolRouter struct {
	mu       sync.Mutex
	secret   [32]byte
	states   map[poolRouteID]*poolState
	affinity map[[32]byte]*list.Element
	lru      *list.List
}

func NewPoolRouter() (*PoolRouter, error) {
	r := &PoolRouter{states: map[poolRouteID]*poolState{}, affinity: map[[32]byte]*list.Element{}, lru: list.New()}
	if _, err := rand.Read(r.secret[:]); err != nil {
		return nil, fmt.Errorf("initialize routing affinity: %w", err)
	}
	return r, nil
}

// prefixKey uses only a bounded, exact leading system/developer message
// sequence. No raw message is retained. Arbitrary user prompts, multimodal
// content and tool schemas are deliberately not used as affinity evidence.
func (r *PoolRouter) prefixKey(key Key, route Route, path string, body map[string]interface{}) ([32]byte, bool) {
	var digest [32]byte
	if path != "/v1/chat/completions" || body["tools"] != nil || body["functions"] != nil ||
		body["adapter"] != nil || body["lora_request"] != nil {
		return digest, false
	}
	messages, ok := body["messages"].([]interface{})
	if !ok || len(messages) == 0 {
		return digest, false
	}
	type prefixMessage struct{ Role, Content string }
	var prefix []prefixMessage
	size := 0
	for _, item := range messages {
		m, ok := item.(map[string]interface{})
		if !ok {
			return digest, false
		}
		role, _ := m["role"].(string)
		if role != "system" && role != "developer" {
			break
		}
		content, ok := m["content"].(string)
		if !ok || content == "" || len(m) != 2 || len(prefix) >= 4 || len(content) > 16384-size {
			return digest, false
		}
		size += len(content)
		prefix = append(prefix, prefixMessage{role, content})
	}
	if size < 64 {
		return digest, false
	}
	// JSON array framing avoids ambiguous string concatenation. The caller
	// namespace and tenant are independent of the shared service namespace.
	scope, _ := json.Marshal([]interface{}{key.Namespace, key.Tenant, route.Namespace, route.Pool,
		route.Model, route.ServedModel, route.PoolRevision, prefix})
	mac := hmac.New(sha256.New, r.secret[:])
	_, _ = mac.Write(scope)
	copy(digest[:], mac.Sum(nil))
	return digest, true
}

type poolOutcome int

const (
	poolNeutral poolOutcome = iota
	poolHealthy
	poolFailed
)

type poolLease struct {
	router    *PoolRouter
	id        poolRouteID
	work      int64
	epoch     uint64
	prefix    [32]byte
	hasPrefix bool
	once      sync.Once
}

func (r *PoolRouter) forget(e *list.Element) {
	delete(r.affinity, e.Value.(affinityEntry).key)
	r.lru.Remove(e)
}

func (r *PoolRouter) remember(key [32]byte, id poolRouteID, now time.Time) {
	if e := r.affinity[key]; e != nil {
		e.Value = affinityEntry{key, id, now.Add(poolAffinityTTL)}
		r.lru.MoveToFront(e)
		return
	}
	if len(r.affinity) >= maxPoolAffinity {
		r.forget(r.lru.Back())
	}
	r.affinity[key] = r.lru.PushFront(affinityEntry{key, id, now.Add(poolAffinityTTL)})
}

// finish releases a reservation exactly once, including cancellations and
// upstream errors. A breaker opens on repeated upstream failures; after
// cooldown a single in-flight probe can close it.
func (l *poolLease) finish(now time.Time, outcome poolOutcome, learn bool) {
	if l == nil {
		return
	}
	l.once.Do(func() {
		r := l.router
		r.mu.Lock()
		defer r.mu.Unlock()
		s := r.states[l.id]
		s.active--
		s.work -= l.work
		s.lastUsed = now
		// An older concurrent success must not close a breaker opened by
		// newer failures. Only a lease from the current epoch can change it.
		if l.epoch != s.epoch {
			return
		}
		switch outcome {
		case poolHealthy:
			s.failures, s.openUntil = 0, time.Time{}
			if learn && l.hasPrefix {
				r.remember(l.prefix, l.id, now)
			}
		case poolFailed:
			s.failures = min(s.failures+1, poolFailureLimit)
			if s.failures >= poolFailureLimit {
				s.openUntil = now.Add(poolCooldown)
				s.epoch++
			}
		}
	})
}

type poolCandidate struct {
	route    Route
	id       poolRouteID
	pressure float64
}

func (r *PoolRouter) prune(now time.Time) {
	if len(r.states) < maxPoolRoutes {
		return
	}
	for id, s := range r.states {
		if s.active == 0 && !now.Before(s.openUntil) && now.Sub(s.lastUsed) >= poolStateTTL {
			delete(r.states, id)
		}
	}
}

// acquire chooses and reserves under one lock. No eligible candidate means
// explicit local load shedding, not permission to try a different namespace
// or send data to an external provider.
func (r *PoolRouter) acquire(anchor Route, routes []Route, key Key, work int64, prefix [32]byte, hasPrefix bool, now time.Time) (Route, *poolLease, string) {
	if !anchor.poolConfigured() || !key.CanUse(anchor) || work <= 0 {
		return Route{}, nil, "invalid_pool"
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	r.prune(now)
	var preferred poolRouteID
	if hasPrefix {
		if e := r.affinity[prefix]; e != nil {
			entry := e.Value.(affinityEntry)
			if now.Before(entry.expires) {
				preferred = entry.id
				r.lru.MoveToFront(e)
			} else {
				r.forget(e)
			}
		}
	}
	var best, affinity poolCandidate
	found, foundAffinity, ready := false, false, false
	breakerBlocked, capacityBlocked := false, false
	seen := map[poolRouteID]bool{}
	for _, candidate := range routes {
		if !poolCompatible(anchor, candidate, key) || !candidate.PoolReady {
			continue
		}
		ready = true
		id := candidate.poolID()
		if seen[id] {
			continue
		}
		seen[id] = true
		if work > candidate.PoolMaxWork {
			capacityBlocked = true
			continue
		}
		s := r.states[id]
		if s == nil {
			if len(r.states) >= maxPoolRoutes {
				capacityBlocked = true
				continue
			}
			s = &poolState{}
		}
		// When an open breaker expires, admit only one probe at a time.
		if now.Before(s.openUntil) || (!s.openUntil.IsZero() && s.active > 0) {
			breakerBlocked = true
			continue
		}
		if s.active >= candidate.PoolMaxInflight || s.work > candidate.PoolMaxWork-work {
			capacityBlocked = true
			continue
		}
		c := poolCandidate{candidate, id, math.Max(float64(s.active+1)/float64(candidate.PoolMaxInflight),
			float64(s.work+work)/float64(candidate.PoolMaxWork))}
		if !found || c.pressure < best.pressure || (c.pressure == best.pressure && candidate.Service < best.route.Service) {
			best, found = c, true
		}
		if hasPrefix && preferred == id {
			affinity, foundAffinity = c, true
		}
	}
	if !found {
		if !ready {
			return Route{}, nil, "no_ready_route"
		}
		if breakerBlocked && !capacityBlocked {
			return Route{}, nil, "circuit_open"
		}
		return Route{}, nil, "saturated"
	}
	decision := "pressure"
	if foundAffinity && affinity.pressure <= best.pressure+poolAffinitySlack {
		best, decision = affinity, "affinity"
	}
	s := r.states[best.id]
	if s == nil {
		s = &poolState{}
		r.states[best.id] = s
	}
	s.active++
	s.work += work
	s.lastUsed = now
	return best.route, &poolLease{router: r, id: best.id, work: work, epoch: s.epoch, prefix: prefix, hasPrefix: hasPrefix}, decision
}
