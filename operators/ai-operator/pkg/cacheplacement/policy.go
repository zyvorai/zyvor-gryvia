// Package cacheplacement ranks eligible inference workers using cache locality.
package cacheplacement

import (
	"fmt"
	"sort"
)

type Request struct {
	Tenant, Model, Revision, Adapter, PrefixDigest string
	Tokens                                         int64
}
type Worker struct {
	ID, Tenant, Model, Revision, Adapter string
	Ready                                bool
	FreeTokens, QueuedTokens             int64
	CachedPrefixes                       map[string]int64
}
type Candidate struct {
	ID                         string
	CachedTokens, QueuedTokens int64
}

// Rank never considers cache entries belonging to another tenant or model revision.
// Cache hits are hints, not authorization or reservations.
func Rank(r Request, workers []Worker) ([]Candidate, error) {
	if r.Tenant == "" || r.Model == "" || r.Revision == "" || r.Tokens <= 0 {
		return nil, fmt.Errorf("invalid request")
	}
	seen := map[string]bool{}
	result := []Candidate{}
	for _, w := range workers {
		if w.ID == "" || seen[w.ID] || w.FreeTokens < 0 || w.QueuedTokens < 0 {
			return nil, fmt.Errorf("invalid worker inventory")
		}
		seen[w.ID] = true
		if !w.Ready || w.Tenant != r.Tenant || w.Model != r.Model || w.Revision != r.Revision || w.Adapter != r.Adapter {
			continue
		}
		hit := int64(0)
		if r.PrefixDigest != "" {
			hit = w.CachedPrefixes[r.PrefixDigest]
		}
		if hit < 0 || hit > r.Tokens {
			return nil, fmt.Errorf("invalid cache hint")
		}
		if r.Tokens-hit > w.FreeTokens {
			continue
		}
		result = append(result, Candidate{w.ID, hit, w.QueuedTokens})
	}
	sort.Slice(result, func(i, j int) bool {
		a, b := result[i], result[j]
		if a.CachedTokens != b.CachedTokens {
			return a.CachedTokens > b.CachedTokens
		}
		if a.QueuedTokens != b.QueuedTokens {
			return a.QueuedTokens < b.QueuedTokens
		}
		return a.ID < b.ID
	})
	return result, nil
}
