package disaggregate

import "testing"

func TestSelect(t *testing.T) {
	r := Request{"a", "m", "v", 100, 50, 1000000, 20}
	p := Worker{"p", "a", "m", "v", "prefill", true, 100, 1}
	d := Worker{"d", "a", "m", "v", "decode", true, 150, 2}
	other := d
	other.ID = "other"
	other.Tenant = "b"
	links := []Link{{"p", "d", 100000000, 1}, {"p", "other", 1000000000, 0}}
	got, ok, err := Select(r, []Worker{p, d, other}, links)
	if err != nil || !ok || got.Decode != "d" || got.EstimatedMillis != 14 {
		t.Fatalf("got %v %v %v", got, ok, err)
	}
	r.MaxMillis = 13
	if _, ok, err := Select(r, []Worker{p, d}, links); ok || err != nil {
		t.Fatal("budget not enforced")
	}
	r.MaxMillis = 20
	d.FreeTokens = 149
	if _, ok, err := Select(r, []Worker{p, d}, links); ok || err != nil {
		t.Fatal("capacity not enforced")
	}
}
func TestInvalidLink(t *testing.T) {
	r := Request{"a", "m", "v", 100, 50, 1000000, 20}
	if _, _, err := Select(r, nil, []Link{{"p", "d", 0, 1}}); err == nil {
		t.Fatal("invalid bandwidth accepted")
	}
}
