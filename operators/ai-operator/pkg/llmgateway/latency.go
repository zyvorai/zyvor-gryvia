// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"fmt"
	"math"
	"sort"
	"sync"
	"time"
)

// Latency tracking and targets.
//
// The gateway already exports latency histograms (see Meter.Latency). Prometheus quantiles are computed outside the
// process and minutes late, so routing cannot use them. LatencyTracker is fed from the same observation points and
// keeps a short sliding window of recent samples per target (a local model, or a provider's model) from which the
// gateway reads a quantile for each routing decision.
const (
	latencyWindow   = 2 * time.Minute // samples older than this are forgotten, so a diverted model is probed again
	latencySamples  = 256             // most recent samples kept per series
	defaultMinSamps = 20
	defaultPct      = 95.0

	// MetricTTFT and MetricDuration are what a LatencyTarget limits.
	MetricTTFT     = "ttft"
	MetricDuration = "duration"
)

type latencySample struct {
	at          time.Time
	ttft, total time.Duration
}

// LatencyTracker keeps recent latency samples by series key. The zero value is not usable; use NewLatencyTracker.
// All methods are safe for concurrent use and for a nil receiver.
type LatencyTracker struct {
	mu     sync.Mutex
	series map[string][]latencySample
}

func NewLatencyTracker() *LatencyTracker {
	return &LatencyTracker{series: map[string][]latencySample{}}
}

func localSeries(namespace, model string) string { return "local/" + namespace + "/" + model }
func providerSeries(provider, model string) string {
	return "provider/" + provider + "/" + model
}

// Observe records one successful reply. ttft is 0 for replies that were not streamed.
func (t *LatencyTracker) Observe(series string, ttft, total time.Duration, now time.Time) {
	if t == nil {
		return
	}
	t.mu.Lock()
	defer t.mu.Unlock()
	s := append(t.series[series], latencySample{at: now, ttft: ttft, total: total})
	if len(s) > latencySamples {
		s = s[len(s)-latencySamples:]
	}
	t.series[series] = s
}

// Quantile is the pct percentile (nearest rank) of the metric over the samples of the last latencyWindow, with
// the number of samples used. ttft only counts streamed replies. ok is false with fewer than minSamples samples.
func (t *LatencyTracker) Quantile(series, metric string, pct float64, minSamples int, now time.Time) (time.Duration, int, bool) {
	if t == nil {
		return 0, 0, false
	}
	t.mu.Lock()
	var vals []time.Duration
	for _, s := range t.series[series] {
		if now.Sub(s.at) > latencyWindow {
			continue
		}
		v := s.total
		if metric == MetricTTFT {
			if s.ttft <= 0 {
				continue
			}
			v = s.ttft
		}
		vals = append(vals, v)
	}
	t.mu.Unlock()
	if len(vals) == 0 || len(vals) < max(minSamples, 1) {
		return 0, len(vals), false
	}
	sort.Slice(vals, func(i, j int) bool { return vals[i] < vals[j] })
	rank := int(math.Ceil(pct/100*float64(len(vals)))) - 1
	return vals[min(max(rank, 0), len(vals)-1)], len(vals), true
}

// LatencyTarget asks that a model's observed latency stays under MaxMs; when it does not, requests may be routed to
// another replica or an overflow provider that is faster.
type LatencyTarget struct {
	// Namespaces are the key namespaces the target applies to ("*" for any).
	Namespaces []string `json:"namespaces"`
	// Models limits it to these local models; empty means every model.
	Models []string `json:"models,omitempty"`
	// Metric is "ttft" (streamed replies, the default) or "duration" (whole reply).
	Metric string `json:"metric,omitempty"`
	// Percentile is 1 to 100 (default 95).
	Percentile float64 `json:"percentile,omitempty"`
	// MaxMs is the limit in milliseconds.
	MaxMs int64 `json:"maxMs"`
	// MinSamples is how many recent samples a decision needs (default 20); with fewer, the target is not enforced.
	MinSamples int `json:"minSamples,omitempty"`
}

func (lt LatencyTarget) validate(i int) error {
	if len(lt.Namespaces) == 0 || lt.MaxMs <= 0 {
		return fmt.Errorf("latency target %d: needs namespaces (\"*\" for any) and a positive maxMs", i)
	}
	if lt.Metric != "" && lt.Metric != MetricTTFT && lt.Metric != MetricDuration {
		return fmt.Errorf("latency target %d: metric must be %q or %q", i, MetricTTFT, MetricDuration)
	}
	if lt.Percentile != 0 && (lt.Percentile < 1 || lt.Percentile > 100) {
		return fmt.Errorf("latency target %d: percentile must be between 1 and 100", i)
	}
	if lt.MinSamples < 0 {
		return fmt.Errorf("latency target %d: minSamples must not be negative", i)
	}
	return nil
}

func (lt LatencyTarget) metric() string {
	if lt.Metric == "" {
		return MetricTTFT
	}
	return lt.Metric
}

func (lt LatencyTarget) pct() float64 {
	if lt.Percentile == 0 {
		return defaultPct
	}
	return lt.Percentile
}

func (lt LatencyTarget) minSamples() int {
	if lt.MinSamples == 0 {
		return defaultMinSamps
	}
	return lt.MinSamples
}

func (lt LatencyTarget) limit() time.Duration { return time.Duration(lt.MaxMs) * time.Millisecond }

// targetFor is the first target that applies to a key namespace and local model, if any.
func (p *OverflowPolicy) targetFor(ns, model string) (LatencyTarget, bool) {
	if p == nil {
		return LatencyTarget{}, false
	}
	for _, lt := range p.LatencyTargets {
		if matchesAny(lt.Namespaces, ns) && (len(lt.Models) == 0 || matchesAny(lt.Models, model)) {
			return lt, true
		}
	}
	return LatencyTarget{}, false
}

// latencyState reads a series against a target: its quantile, whether it is known, and whether it breaches.
func (g *Gateway) latencyState(series string, lt LatencyTarget, now time.Time) (q time.Duration, known, breach bool) {
	q, _, known = g.Latency.Quantile(series, lt.metric(), lt.pct(), lt.minSamples(), now)
	return q, known, known && q > lt.limit()
}

// latencyProviders returns the providers to try for a request whose local model misses its latency target, best
// first: only providers allowed by the residency rules, whose own observed latency is known to be within the target
// (or not yet known), ordered by observed quantile with the unknown after the known-good ones. Empty when the local
// model meets its target, has too little data, or no provider qualifies.
func (g *Gateway) latencyProviders(ns string, route Route, now time.Time) []OverflowProvider {
	lt, ok := g.Overflow.targetFor(ns, route.Model)
	if !ok || g.Latency == nil {
		return nil
	}
	localQ, _, breach := g.latencyState(localSeries(route.Namespace, route.Model), lt, now)
	if !breach {
		return nil
	}
	type scored struct {
		p     OverflowProvider
		q     time.Duration
		known bool
	}
	var cands []scored
	for _, p := range g.Overflow.eligible(ns, route.Model, OverflowLatency) {
		q, known, bad := g.latencyState(providerSeries(p.Name, route.Model), lt, now)
		if bad || (known && q >= localQ) {
			continue
		}
		cands = append(cands, scored{p, q, known})
	}
	sort.SliceStable(cands, func(i, j int) bool {
		if cands[i].known != cands[j].known {
			return cands[i].known
		}
		return cands[i].known && cands[i].q < cands[j].q
	})
	out := make([]OverflowProvider, len(cands))
	for i, c := range cands {
		out[i] = c.p
	}
	return out
}

// pickRoute is pick with a latency preference between shared replicas: a key's own namespace still wins, but when
// several namespaces publish the model as shared, the one that meets the latency target (or is not yet measured) and
// has the lowest observed quantile is used.
func (g *Gateway) pickRoute(routes []Route, k Key, model string, now time.Time) (Route, bool) {
	best, ok := pick(routes, k, model)
	if !ok || best.Namespace == k.Namespace || g.Latency == nil {
		return best, ok
	}
	lt, has := g.Overflow.targetFor(k.Namespace, model)
	if !has {
		return best, ok
	}
	var cands []Route
	for _, r := range routes {
		if r.Model == model && r.Shared {
			cands = append(cands, r)
		}
	}
	if len(cands) < 2 {
		return best, ok
	}
	var chosen Route
	var chosenQ time.Duration
	found := false
	for _, r := range cands {
		q, known, bad := g.latencyState(localSeries(r.Namespace, r.Model), lt, now)
		if bad {
			continue
		}
		if !known {
			q = 0 // unmeasured replicas are tried before measured ones so every replica gets samples
		}
		if !found || q < chosenQ {
			chosen, chosenQ, found = r, q, true
		}
	}
	if !found {
		return best, ok // every replica misses the target: keep the default
	}
	return chosen, true
}
