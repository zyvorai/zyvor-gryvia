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
	"testing"

	"github.com/prometheus/client_golang/prometheus/testutil"
)

type chunk struct {
	text, source string
	chunk        int
}

// hybridBackend is a stand-in embeddings server and Qdrant over a small corpus. Vector search returns the fixed
// nearest chunks; scroll applies the request's `should` text matches as case-sensitive substring matches, the way a
// store without a full-text index does.
type hybridBackend struct {
	mu          sync.Mutex
	corpus      []chunk
	nearest     []int // corpus indexes returned by vector search, best first
	embeds      int
	scrollBody  map[string]interface{}
	scrollCalls int
	searchCalls int
	scrollCode  int
}

func (b *hybridBackend) server(t *testing.T) *httptest.Server {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]interface{}
		_ = json.NewDecoder(r.Body).Decode(&body)
		b.mu.Lock()
		defer b.mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		payload := func(c chunk) string {
			return fmt.Sprintf(`"payload":{"text":%q,"source":%q,"chunk":%d}`, c.text, c.source, c.chunk)
		}
		switch {
		case r.URL.Path == "/v1/embeddings":
			b.embeds++
			fmt.Fprint(w, `{"data":[{"embedding":[0.1,0.2]}],"usage":{"prompt_tokens":4}}`)
		case strings.HasSuffix(r.URL.Path, "/points/search"):
			b.searchCalls++
			var parts []string
			for i, ci := range b.nearest {
				parts = append(parts, fmt.Sprintf(`{"score":%v,%s}`, 0.9-0.1*float64(i), payload(b.corpus[ci])))
			}
			fmt.Fprintf(w, `{"result":[%s]}`, strings.Join(parts, ","))
		case strings.HasSuffix(r.URL.Path, "/points/scroll"):
			b.scrollCalls++
			b.scrollBody = body
			if b.scrollCode != 0 {
				w.WriteHeader(b.scrollCode)
				return
			}
			filter, _ := body["filter"].(map[string]interface{})
			should, _ := filter["should"].([]interface{})
			var parts []string
			for _, c := range b.corpus {
				for _, cond := range should {
					want := cond.(map[string]interface{})["match"].(map[string]interface{})["text"].(string)
					if strings.Contains(c.text, want) {
						parts = append(parts, fmt.Sprintf(`{"id":"x",%s}`, payload(c)))
						break
					}
				}
			}
			fmt.Fprintf(w, `{"result":{"points":[%s],"next_page_offset":null}}`, strings.Join(parts, ","))
		default:
			w.WriteHeader(404)
		}
	}))
	t.Cleanup(srv.Close)
	return srv
}

func newHybridGateway(t *testing.T) (*Gateway, *hybridBackend) {
	t.Helper()
	be := &hybridBackend{
		corpus: []chunk{
			{"Quotas cap the GPU hours of each tenant team.", "faq.md", 2},
			{"Budgets are reviewed monthly by finance.", "budgets.md", 0},
			{"Error code E1042 means the node was drained for maintenance.", "errors.md", 0},
			{"Rotate keys every quarter.", "keys.md", 1},
		},
		nearest: []int{0, 1, 3},
	}
	srv := be.server(t)
	gw, _, _ := newGateway(t, func(string) []Route {
		return []Route{{Model: "embed", Namespace: "platform", Service: "embed", Upstream: srv.URL, ServedModel: "bge", Shared: true}}
	})
	gw.Indexes = staticIndexes{"team-a/kb": {Namespace: "team-a", Name: "kb", EmbedModel: "embed", StoreURL: srv.URL, Collection: "kb", StoreKey: "sk", Queryable: true}}
	return gw, be
}

type retrieveOut struct {
	Mode string           `json:"mode"`
	Data []RetrieveHit    `json:"data"`
	Use  map[string]int64 `json:"usage"`
}

func retrieveCall(t *testing.T, gw *Gateway, body string) (retrieveOut, int) {
	t.Helper()
	rec := call(t, gw, "POST", "/v1/retrieve", keyA, body)
	var out retrieveOut
	_ = json.Unmarshal(rec.Body.Bytes(), &out)
	return out, rec.Code
}

func TestHybridFindsAKeywordOnlyHitAndRanksOverlapFirst(t *testing.T) {
	gw, be := newHybridGateway(t)
	out, code := retrieveCall(t, gw, `{"index":"kb","query":"E1042 quotas","topK":4,"mode":"hybrid"}`)
	if code != 200 || out.Mode != ModeHybrid {
		t.Fatalf("%d %+v", code, out)
	}
	got := map[string][]string{}
	for _, h := range out.Data {
		got[h.Source] = h.Via
	}
	// errors.md is not among the vector neighbours: only the keyword search finds an identifier like E1042.
	if v := got["errors.md"]; len(v) != 1 || v[0] != ModeKeyword {
		t.Fatalf("errors.md via %v in %+v", v, out.Data)
	}
	// faq.md is first for the vector search and matches "quotas" (capitalised in the text) by keyword: both lists.
	if out.Data[0].Source != "faq.md" || len(out.Data[0].Via) != 2 {
		t.Fatalf("top hit %+v", out.Data[0])
	}
	if be.embeds != 1 || out.Use["prompt_tokens"] != 4 {
		t.Fatalf("embeddings %d usage %v", be.embeds, out.Use)
	}
	if v := testutil.ToFloat64(gw.Meter.tokens.WithLabelValues("team-a", "embed", "input")); v != 4 {
		t.Fatalf("embedding tokens metered %v", v)
	}
	// The scroll asked for the terms in three spellings, with the store key, limited to the pool size.
	filter := be.scrollBody["filter"].(map[string]interface{})["should"].([]interface{})
	if len(filter) != 6 || be.scrollBody["limit"] != float64(40) || be.scrollBody["with_vector"] != false {
		t.Fatalf("scroll body %v", be.scrollBody)
	}
}

func TestKeywordModeDoesNotEmbedOrMeterTokens(t *testing.T) {
	gw, be := newHybridGateway(t)
	out, code := retrieveCall(t, gw, `{"index":"kb","query":"how are budgets reviewed?","mode":"keyword","topK":2}`)
	if code != 200 || len(out.Data) != 1 || out.Data[0].Source != "budgets.md" || out.Data[0].Score <= 0 {
		t.Fatalf("%d %+v", code, out)
	}
	if be.embeds != 0 || be.searchCalls != 0 || out.Use["prompt_tokens"] != 0 {
		t.Fatalf("keyword mode embedded or vector-searched: embeds=%d search=%d", be.embeds, be.searchCalls)
	}
	if v := testutil.ToFloat64(gw.Meter.tokens.WithLabelValues("team-a", "embed", "input")); v != 0 {
		t.Fatalf("tokens metered %v", v)
	}
	// Stop words only: nothing to search for.
	if _, code := retrieveCall(t, gw, `{"index":"kb","query":"what is the","mode":"keyword"}`); code != 400 {
		t.Fatalf("stopword-only keyword query: %d", code)
	}
	// No hit at all is an empty list, not an error.
	if out, code := retrieveCall(t, gw, `{"index":"kb","query":"zzzzzz","mode":"keyword"}`); code != 200 || len(out.Data) != 0 {
		t.Fatalf("%d %+v", code, out)
	}
}

func TestHybridWithoutSearchableWordsFallsBackToVector(t *testing.T) {
	gw, be := newHybridGateway(t)
	out, code := retrieveCall(t, gw, `{"index":"kb","query":"what is it","mode":"hybrid"}`)
	if code != 200 || len(out.Data) != 3 || be.scrollCalls != 0 {
		t.Fatalf("%d %+v scrolls=%d", code, out.Data, be.scrollCalls)
	}
}

func TestDefaultAndVectorModesNeverScroll(t *testing.T) {
	gw, be := newHybridGateway(t)
	for _, body := range []string{`{"index":"kb","query":"quotas"}`, `{"index":"kb","query":"quotas","mode":"vector"}`} {
		out, code := retrieveCall(t, gw, body)
		if code != 200 || out.Mode != ModeVector || len(out.Data) != 3 || len(out.Data[0].Via) != 0 {
			t.Fatalf("%s: %d %+v", body, code, out)
		}
	}
	if be.scrollCalls != 0 {
		t.Fatal("vector mode used the keyword search")
	}
	if _, code := retrieveCall(t, gw, `{"index":"kb","query":"q","mode":"fuzzy"}`); code != 400 {
		t.Fatalf("unknown mode: %d", code)
	}
}

func TestHybridStoreErrorIsBadGateway(t *testing.T) {
	gw, be := newHybridGateway(t)
	be.scrollCode = 500
	if _, code := retrieveCall(t, gw, `{"index":"kb","query":"quotas","mode":"hybrid"}`); code != http.StatusBadGateway {
		t.Fatalf("hybrid with a failing keyword search: %d", code)
	}
	if _, code := retrieveCall(t, gw, `{"index":"kb","query":"quotas","mode":"keyword"}`); code != http.StatusBadGateway {
		t.Fatalf("keyword with a failing store: %d", code)
	}
}

func TestKeywordModeStillCountsAgainstKeyLimits(t *testing.T) {
	gw, _ := newHybridGateway(t)
	gw.Quotas = &denyQuota{}
	if _, code := retrieveCall(t, gw, `{"index":"kb","query":"quotas","mode":"keyword"}`); code != http.StatusTooManyRequests {
		t.Fatalf("%d", code)
	}
}

func TestQueryTermsAndBM25(t *testing.T) {
	if got := strings.Join(queryTerms("How do I reset the GPU-quota for E1042? quota"), ","); got != "reset,gpu,quota,e1042" {
		t.Fatalf("terms %q", got)
	}
	cands := []RetrieveHit{
		{Text: "alpha beta gamma", Source: "a"},
		{Text: "alpha alpha alpha delta", Source: "b"},
		{Text: "unrelated words only", Source: "c"},
		{Text: "rare identifier zx9 alpha", Source: "d"},
	}
	ranked := bm25Rank(cands, []string{"alpha", "zx9"})
	if len(ranked) != 3 || ranked[0].Source != "d" { // the rare term outweighs repetition of a common one
		t.Fatalf("%+v", ranked)
	}
	for _, r := range ranked {
		if r.Source == "c" {
			t.Fatal("a chunk matching no term was ranked")
		}
	}
}

func TestFuseRRF(t *testing.T) {
	v := []RetrieveHit{{Source: "a", Chunk: 0}, {Source: "b", Chunk: 0}, {Source: "c", Chunk: 0}}
	k := []RetrieveHit{{Source: "c", Chunk: 0}, {Source: "d", Chunk: 0}, {Source: "a", Chunk: 0}}
	out := fuseRRF([][]RetrieveHit{v, k}, []string{ModeVector, ModeKeyword}, 3)
	var order []string
	for _, h := range out {
		order = append(order, h.Source)
	}
	// a: 1/61+1/63, c: 1/63+1/61 (equal, a first by input order), then b (1/62) vs d (1/62): b first.
	if strings.Join(order, "") != "acb" || len(out) != 3 || len(out[0].Via) != 2 {
		t.Fatalf("%v %+v", order, out)
	}
	if one := fuseRRF([][]RetrieveHit{v}, []string{ModeVector}, 2); len(one) != 2 || one[0].Source != "a" {
		t.Fatalf("%+v", one)
	}
}
