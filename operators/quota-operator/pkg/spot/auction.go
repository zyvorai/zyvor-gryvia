// Package spot implements a pure allocation policy, not a reservation service.
package spot

import (
	"fmt"
	"sort"
)

type Bid struct {
	ID                  string
	Tenant              string
	GPUs                int
	MaxMicrosPerGPUHour int64
	CheckpointReady     bool
}

type Award struct {
	ID               string
	Tenant           string
	GPUs             int
	MicrosPerGPUHour int64
}

// Allocate applies a pay-as-bid policy with atomic gang allocation and tenant caps.
// Prices are integer microcurrency units; callers must enforce authorization and reservations.
func Allocate(capacity int, floor int64, caps map[string]int, bids []Bid) ([]Award, error) {
	if capacity < 0 || floor < 0 {
		return nil, fmt.Errorf("invalid capacity or floor")
	}
	for tenant, cap := range caps {
		if tenant == "" || cap < 0 {
			return nil, fmt.Errorf("invalid tenant cap")
		}
	}
	ordered := append([]Bid(nil), bids...)
	seen := map[string]bool{}
	for _, b := range ordered {
		if b.ID == "" || b.Tenant == "" || b.GPUs <= 0 || b.MaxMicrosPerGPUHour < 0 || seen[b.ID] {
			return nil, fmt.Errorf("invalid or duplicate bid")
		}
		seen[b.ID] = true
	}
	sort.Slice(ordered, func(i, j int) bool {
		if ordered[i].MaxMicrosPerGPUHour != ordered[j].MaxMicrosPerGPUHour {
			return ordered[i].MaxMicrosPerGPUHour > ordered[j].MaxMicrosPerGPUHour
		}
		return ordered[i].ID < ordered[j].ID
	})
	used := map[string]int{}
	awards := []Award{}
	for _, b := range ordered {
		cap, ok := caps[b.Tenant]
		if !ok || !b.CheckpointReady || b.MaxMicrosPerGPUHour < floor || b.GPUs > capacity || b.GPUs > cap-used[b.Tenant] {
			continue
		}
		capacity -= b.GPUs
		used[b.Tenant] += b.GPUs
		awards = append(awards, Award{b.ID, b.Tenant, b.GPUs, b.MaxMicrosPerGPUHour})
	}
	return awards, nil
}
