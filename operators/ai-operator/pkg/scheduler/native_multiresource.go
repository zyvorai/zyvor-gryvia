// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"fmt"
	"math"
	"time"
)

// NativeResources uses integer units throughout. GPU is read from the existing
// GPU reservation for accounting; GPUMilli here is used as a share denominator.
type NativeResources struct {
	GPUMilli  int64 `json:"gpuMilli"`
	CPUMilli  int64 `json:"cpuMilli"`
	MemoryMiB int64 `json:"memoryMiB"`
	VRAMMiB   int64 `json:"vramMiB"`
}

func (r NativeResources) values() [4]int64 {
	return [4]int64{r.GPUMilli, r.CPUMilli, r.MemoryMiB, r.VRAMMiB}
}

func nativeResources(v [4]int64) NativeResources {
	return NativeResources{GPUMilli: v[0], CPUMilli: v[1], MemoryMiB: v[2], VRAMMiB: v[3]}
}

// Scale validates resource requests before multiplying by a replica count.
func (r NativeResources) Scale(n int64) (NativeResources, error) {
	v := r.values()
	for i, x := range v {
		if n < 0 || x < 0 || (x > 0 && n > math.MaxInt64/x) {
			return NativeResources{}, fmt.Errorf("%w: invalid resource product", ErrQueuePolicy)
		}
		v[i] = x * n
	}
	return nativeResources(v), nil
}

func (r NativeResources) add(other NativeResources) (NativeResources, error) {
	v, o := r.values(), other.values()
	for i, x := range v {
		if x < 0 || o[i] < 0 || o[i] > math.MaxInt64-x {
			return NativeResources{}, fmt.Errorf("%w: resource accounting overflow or negative request", ErrQueuePolicy)
		}
		v[i] += o[i]
	}
	return nativeResources(v), nil
}

// ConfigureFairShare enables weighted dominant-resource ordering using explicit
// administrator-supplied common denominators. Zero dimensions are ignored.
// The zero vector retains the historical guarantee-weighted GPU ordering.
func (e *NativeQueueEngine) ConfigureFairShare(capacity NativeResources, holdAfter time.Duration) error {
	if _, err := capacity.Scale(1); err != nil {
		return err
	}
	if capacity != (NativeResources{}) && capacity.GPUMilli == 0 {
		return fmt.Errorf("%w: dominantCapacity needs positive gpuMilli", ErrQueuePolicy)
	}
	if holdAfter < 0 {
		return fmt.Errorf("%w: negative backfillHoldAfter", ErrQueuePolicy)
	}
	e.FairShareCapacity, e.BackfillHoldAfter = capacity, holdAfter
	return nil
}

func (e *NativeQueueEngine) resourceUsage(allocs []NativeAllocation) (map[string]NativeResources, error) {
	out := map[string]NativeResources{}
	if e.FairShareCapacity == (NativeResources{}) {
		return out, nil
	}
	for _, a := range allocs {
		if a.GPU <= 0 {
			continue
		}
		r := a.Resources
		r.GPUMilli = a.GPU
		path, ok := e.paths[a.Queue]
		if !ok {
			return nil, fmt.Errorf("%w: unknown allocation queue %q", ErrQueuePolicy, a.Queue)
		}
		for _, name := range path {
			next, err := out[name].add(r)
			if err != nil {
				return nil, err
			}
			out[name] = next
		}
	}
	return out, nil
}

func (e *NativeQueueEngine) share(name string, gpu map[string]int64, resources map[string]NativeResources) float64 {
	p := e.Policies[name]
	if e.FairShareCapacity == (NativeResources{}) {
		return dominantShare(p, gpu[name])
	}
	var maxShare float64
	v, c := resources[name].values(), e.FairShareCapacity.values()
	for i, cap := range c {
		if cap > 0 {
			maxShare = math.Max(maxShare, float64(v[i])/float64(cap))
		}
	}
	return maxShare / p.Weight
}

// HoldForBackfill is an opt-in anti-starvation guard, not a predicted start
// time reservation. It holds later candidates only when the older candidate
// fits the aggregate GPU capacity and current queue caps but not current free
// capacity. It neither reserves nodes nor kills running work.
func (e *NativeQueueEngine) HoldForBackfill(w NativeWorkload, allocs []NativeAllocation, freeGPU, totalGPU int64, now time.Time) bool {
	if e.BackfillHoldAfter <= 0 || w.CreatedAt.IsZero() || now.Sub(w.CreatedAt) < e.BackfillHoldAfter {
		return false
	}
	normalized, err := normalizeNativeWorkload(w)
	if err != nil {
		return false
	}
	fullNeed := int64(normalized.Replicas) * normalized.GPUPerPod
	if fullNeed <= freeGPU || fullNeed > totalGPU {
		return false
	}
	// Ask the ordinary admission engine whether the job could fit with free
	// capacity, keeping the observed subtree quotas unchanged.
	plan, err := e.PlanAdmission(normalized, allocs, totalGPU)
	return err == nil && plan.Allow && plan.NeedGPU == fullNeed
}
