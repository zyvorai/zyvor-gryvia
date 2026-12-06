package cacheplacement

import "testing"

func TestRank(t *testing.T) {
	r := Request{Tenant: "a", Model: "m", Revision: "v1", Adapter: "lora", PrefixDigest: "hash", Tokens: 100}
	w := Worker{ID: "warm", Tenant: "a", Model: "m", Revision: "v1", Adapter: "lora", Ready: true, FreeTokens: 50, CachedPrefixes: map[string]int64{"hash": 60}}
	cold := w
	cold.ID = "cold"
	cold.FreeTokens = 100
	cold.CachedPrefixes = nil
	other := w
	other.ID = "other"
	other.Tenant = "b"
	adapter := w
	adapter.ID = "adapter"
	adapter.Adapter = "different"
	got, err := Rank(r, []Worker{cold, other, adapter, w})
	if err != nil || len(got) != 2 || got[0].ID != "warm" || got[1].ID != "cold" {
		t.Fatalf("got %v %v", got, err)
	}
}
func TestCapacityAndInvalid(t *testing.T) {
	r := Request{Tenant: "a", Model: "m", Revision: "v1", Tokens: 100}
	w := Worker{ID: "x", Tenant: "a", Model: "m", Revision: "v1", Ready: true, FreeTokens: 99}
	got, err := Rank(r, []Worker{w})
	if err != nil || len(got) != 0 {
		t.Fatalf("got %v %v", got, err)
	}
	if _, err := Rank(r, []Worker{w, w}); err == nil {
		t.Fatal("duplicate worker accepted")
	}
}
