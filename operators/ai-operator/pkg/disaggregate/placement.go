package disaggregate

import (
	"fmt"
	"math"
)

type Worker struct {
	ID, Tenant, Model, Revision, Role string
	Ready                             bool
	FreeTokens                        int64
	QueueMillis                       float64
}
type Link struct {
	From, To                      string
	BytesPerSecond, LatencyMillis float64
}
type Request struct {
	Tenant, Model, Revision             string
	PromptTokens, DecodeTokens, KVBytes int64
	MaxMillis                           float64
}
type Placement struct {
	Prefill, Decode string
	EstimatedMillis float64
}

func valid(v float64) bool { return !math.IsNaN(v) && !math.IsInf(v, 0) && v >= 0 }

// Select estimates queue and transport delay only, not end-to-end inference latency.
// A successful result is advisory and does not reserve workers.
func Select(r Request, workers []Worker, links []Link) (Placement, bool, error) {
	if r.Tenant == "" || r.Model == "" || r.Revision == "" || r.PromptTokens <= 0 || r.DecodeTokens <= 0 || r.KVBytes <= 0 || !valid(r.MaxMillis) {
		return Placement{}, false, fmt.Errorf("invalid request")
	}
	seen := map[string]bool{}
	eligible := map[string]Worker{}
	for _, w := range workers {
		if w.ID == "" || seen[w.ID] || w.FreeTokens < 0 || !valid(w.QueueMillis) {
			return Placement{}, false, fmt.Errorf("invalid worker")
		}
		seen[w.ID] = true
		if w.Ready && w.Tenant == r.Tenant && w.Model == r.Model && w.Revision == r.Revision {
			eligible[w.ID] = w
		}
	}
	best := Placement{}
	found := false
	pairs := map[[2]string]bool{}
	for _, l := range links {
		key := [2]string{l.From, l.To}
		if l.From == "" || l.To == "" || l.From == l.To || pairs[key] || !valid(l.BytesPerSecond) || l.BytesPerSecond == 0 || !valid(l.LatencyMillis) {
			return Placement{}, false, fmt.Errorf("invalid link")
		}
		pairs[key] = true
		p, pok := eligible[l.From]
		d, dok := eligible[l.To]
		if !pok || !dok || p.Role != "prefill" || d.Role != "decode" || p.FreeTokens < r.PromptTokens || d.FreeTokens < r.PromptTokens || d.FreeTokens-r.PromptTokens < r.DecodeTokens {
			continue
		}
		delay := p.QueueMillis + d.QueueMillis + l.LatencyMillis + float64(r.KVBytes)/l.BytesPerSecond*1000
		if !valid(delay) || delay > r.MaxMillis {
			continue
		}
		if !found || delay < best.EstimatedMillis || (delay == best.EstimatedMillis && (p.ID < best.Prefill || (p.ID == best.Prefill && d.ID < best.Decode))) {
			best = Placement{p.ID, d.ID, delay}
			found = true
		}
	}
	return best, found, nil
}
