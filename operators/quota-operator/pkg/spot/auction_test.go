package spot

import "testing"

func TestAllocate(t *testing.T) {
	bids := []Bid{{"a", "x", 3, 100, true}, {"b", "y", 2, 90, true}, {"c", "x", 1, 80, true}, {"d", "z", 1, 1000, false}}
	got, err := Allocate(4, 50, map[string]int{"x": 2, "y": 2, "z": 2}, bids)
	if err != nil || len(got) != 2 || got[0].ID != "b" || got[1].ID != "c" {
		t.Fatalf("got %v, %v", got, err)
	}
}
func TestInvalid(t *testing.T) {
	b := Bid{"a", "x", 1, 100, true}
	if _, err := Allocate(2, 0, map[string]int{"x": 2}, []Bid{b, b}); err == nil {
		t.Fatal("duplicate accepted")
	}
}
func TestTieAndFloor(t *testing.T) {
	got, err := Allocate(1, 10, map[string]int{"x": 2}, []Bid{{"z", "x", 1, 10, true}, {"a", "x", 1, 10, true}, {"b", "x", 1, 9, true}})
	if err != nil || len(got) != 1 || got[0].ID != "a" {
		t.Fatalf("got %v, %v", got, err)
	}
}
