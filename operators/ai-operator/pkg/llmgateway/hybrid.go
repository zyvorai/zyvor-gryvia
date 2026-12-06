// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"net/url"
	"sort"
	"strings"
	"unicode"
)

// Retrieval modes of POST /v1/retrieve.
const (
	ModeVector  = "vector"
	ModeKeyword = "keyword"
	ModeHybrid  = "hybrid"
)

const (
	maxKeywordTerms   = 8
	maxKeywordPool    = 200
	maxVectorPool     = 100
	rrfK              = 60.0 // reciprocal rank fusion constant
	bm25K1, bm25B     = 1.2, 0.75
	minKeywordTermLen = 2
)

var stopwords = map[string]bool{
	"the": true, "and": true, "for": true, "are": true, "but": true, "not": true, "you": true, "all": true, "can": true,
	"was": true, "how": true, "what": true, "when": true, "why": true, "who": true, "with": true, "this": true,
	"that": true, "from": true, "have": true, "has": true, "its": true, "our": true, "does": true, "into": true,
	"of": true, "to": true, "in": true, "is": true, "it": true, "on": true, "or": true, "an": true, "as": true,
	"at": true, "be": true, "by": true, "do": true, "if": true, "no": true, "so": true,
}

// tokenize lowercases s and splits it into letter and digit runs.
func tokenize(s string) []string {
	return strings.FieldsFunc(strings.ToLower(s), func(r rune) bool { return !unicode.IsLetter(r) && !unicode.IsDigit(r) })
}

// queryTerms are the distinct searchable words of a query, in order, without stop words.
func queryTerms(q string) []string {
	seen := map[string]bool{}
	var out []string
	for _, w := range tokenize(q) {
		if len([]rune(w)) < minKeywordTermLen || stopwords[w] || seen[w] {
			continue
		}
		seen[w] = true
		out = append(out, w)
		if len(out) == maxKeywordTerms {
			break
		}
	}
	return out
}

// termVariants are the spellings sent to the store for one term. A store without a full-text index on `text`
// compares case-sensitively, so the lower-case, capitalised and upper-case forms are all asked for; ranking is
// redone here on lower-cased tokens.
func termVariants(t string) []string {
	r := []rune(t)
	title := string(unicode.ToUpper(r[0])) + string(r[1:])
	return []string{t, title, strings.ToUpper(t)}
}

// scroll fetches up to limit chunks that contain any of the terms, unranked (the store returns them in id order).
func (g *Gateway) scroll(ctx context.Context, idx Index, terms []string, limit int) ([]RetrieveHit, error) {
	var should []map[string]interface{}
	for _, t := range terms {
		for _, v := range termVariants(t) {
			should = append(should, map[string]interface{}{"key": "text", "match": map[string]string{"text": v}})
		}
	}
	body, _ := json.Marshal(map[string]interface{}{
		"filter": map[string]interface{}{"should": should}, "limit": limit, "with_payload": true, "with_vector": false,
	})
	u := fmt.Sprintf("%s/collections/%s/points/scroll", idx.StoreURL, url.PathEscape(idx.Collection))
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, u, bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", "application/json")
	if idx.StoreKey != "" {
		req.Header.Set("api-key", idx.StoreKey)
	}
	resp, err := g.client().Do(req)
	if err != nil {
		return nil, fmt.Errorf("store unavailable")
	}
	defer resp.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(resp.Body, maxStoreReply))
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("store returned %d", resp.StatusCode)
	}
	var out struct {
		Result struct {
			Points []struct {
				Payload map[string]interface{} `json:"payload"`
			} `json:"points"`
		} `json:"result"`
	}
	if err := json.Unmarshal(raw, &out); err != nil {
		return nil, fmt.Errorf("store reply is not JSON")
	}
	hits := make([]RetrieveHit, 0, len(out.Result.Points))
	for _, p := range out.Result.Points {
		h := RetrieveHit{}
		h.Text, _ = p.Payload["text"].(string)
		h.Source, _ = p.Payload["source"].(string)
		if c, ok := p.Payload["chunk"].(float64); ok {
			h.Chunk = int64(c)
		}
		hits = append(hits, h)
	}
	return hits, nil
}

// bm25Rank scores the candidates against the terms (BM25 with idf and average length taken over the candidates,
// not the whole collection), drops those matching no term, and returns them best first.
func bm25Rank(cands []RetrieveHit, terms []string) []RetrieveHit {
	n := float64(len(cands))
	if n == 0 {
		return nil
	}
	tfs := make([]map[string]int, len(cands))
	lens := make([]float64, len(cands))
	df := map[string]int{}
	var total float64
	for i, c := range cands {
		toks := tokenize(c.Text)
		lens[i] = float64(len(toks))
		total += lens[i]
		tf := map[string]int{}
		for _, tk := range toks {
			tf[tk]++
		}
		tfs[i] = tf
		for _, t := range terms {
			if tf[t] > 0 {
				df[t]++
			}
		}
	}
	avg := math.Max(total/n, 1)
	type scored struct {
		h RetrieveHit
		s float64
	}
	var ranked []scored
	for i, c := range cands {
		var s float64
		for _, t := range terms {
			f := float64(tfs[i][t])
			if f == 0 {
				continue
			}
			idf := math.Log(1 + (n-float64(df[t])+0.5)/(float64(df[t])+0.5))
			s += idf * f * (bm25K1 + 1) / (f + bm25K1*(1-bm25B+bm25B*lens[i]/avg))
		}
		if s > 0 {
			c.Score = s
			ranked = append(ranked, scored{c, s})
		}
	}
	sort.SliceStable(ranked, func(i, j int) bool { return ranked[i].s > ranked[j].s })
	out := make([]RetrieveHit, len(ranked))
	for i, r := range ranked {
		out[i] = r.h
	}
	return out
}

func hitKey(h RetrieveHit) string { return fmt.Sprintf("%s#%d", h.Source, h.Chunk) }

// fuseRRF merges ranked lists with reciprocal rank fusion: each hit scores the sum of 1/(rrfK+rank) over the lists
// it appears in. It needs no common score scale, which cosine similarity and BM25 do not have. via names the lists
// in the same order.
func fuseRRF(lists [][]RetrieveHit, via []string, topK int) []RetrieveHit {
	byKey := map[string]*RetrieveHit{}
	var order []string
	for li, list := range lists {
		for rank, h := range list {
			k := hitKey(h)
			e, ok := byKey[k]
			if !ok {
				c := h
				c.Score = 0
				e = &c
				byKey[k] = e
				order = append(order, k)
			}
			e.Score += 1 / (rrfK + float64(rank+1))
			e.Via = append(e.Via, via[li])
		}
	}
	out := make([]RetrieveHit, 0, len(order))
	for _, k := range order {
		out = append(out, *byKey[k])
	}
	sort.SliceStable(out, func(i, j int) bool { return out[i].Score > out[j].Score })
	if len(out) > topK {
		out = out[:topK]
	}
	return out
}
