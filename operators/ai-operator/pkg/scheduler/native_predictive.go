// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"math"
	"sort"
	"time"
)

// PredictStart estimates when the complete requested shape could fit without
// eviction. Only future, explicitly known releases participate; the live
// allocations are never modified. This is an aggregate quota/capacity forecast,
// not a guarantee of placement or timely Kubernetes pod termination.
func (e *NativeQueueEngine) PredictStart(w NativeWorkload, allocs []NativeAllocation, totalGPU int64, now time.Time) (time.Time, bool) {
	if !e.PredictiveBackfill || totalGPU <= 0 || e.BackfillSafetyMargin < 0 {
		return time.Time{}, false
	}
	w, err := normalizeNativeWorkload(w)
	if err != nil {
		return time.Time{}, false
	}
	need := int64(w.Replicas) * w.GPUPerPod
	fits := func(remaining []NativeAllocation, free int64) bool {
		p, err := e.PlanAdmission(w, remaining, free)
		return err == nil && p.Allow && p.NeedGPU == need && len(p.Victims) == 0
	}
	if !fits(nil, totalGPU) {
		return time.Time{}, false // impossible even if all jobs finish
	}
	used := int64(0)
	seen := map[string]bool{}
	var releases []time.Time
	for _, a := range allocs {
		if a.WorkloadID == "" || seen[a.WorkloadID] || a.GPU < 0 {
			return time.Time{}, false
		}
		seen[a.WorkloadID] = true
		if NativeDeviceKey(a.DeviceResource) == NativeDeviceKey(w.DeviceResource) {
			if a.GPU > math.MaxInt64-used {
				return time.Time{}, false
			}
			used += a.GPU
		}
		if a.ExpectedRelease.After(now) {
			releases = append(releases, a.ExpectedRelease.Add(e.BackfillSafetyMargin))
		}
	}
	free := func(used int64) int64 {
		if used >= totalGPU {
			return 0
		}
		return totalGPU - used
	}
	if fits(allocs, free(used)) {
		return time.Time{}, false // already fits; no backfill needed
	}
	sort.Slice(releases, func(i, j int) bool { return releases[i].Before(releases[j]) })
	for i, at := range releases {
		if i > 0 && at.Equal(releases[i-1]) {
			continue
		}
		remaining := make([]NativeAllocation, 0, len(allocs))
		left := used
		for _, a := range allocs {
			if a.ExpectedRelease.After(now) && !a.ExpectedRelease.Add(e.BackfillSafetyMargin).After(at) {
				if NativeDeviceKey(a.DeviceResource) == NativeDeviceKey(w.DeviceResource) {
					left -= a.GPU
				}
				continue
			}
			remaining = append(remaining, a)
		}
		if fits(remaining, free(left)) {
			return at, true
		}
	}
	return time.Time{}, false
}

// CanPredictivelyBackfill permits only full, non-preempting admissions with
// a known batch runtime and an additional launch/termination safety margin.
func (e *NativeQueueEngine) CanPredictivelyBackfill(w NativeWorkload, p AdmissionPlan, now, protectedStart time.Time) bool {
	normalized, err := normalizeNativeWorkload(w)
	if err != nil || !e.PredictiveBackfill || normalized.RuntimeLimit <= 0 ||
		e.BackfillSafetyMargin < 0 || !protectedStart.After(now) ||
		!p.Allow || len(p.Victims) != 0 || p.NeedGPU != int64(normalized.Replicas)*normalized.GPUPerPod {
		return false
	}
	return !now.Add(normalized.RuntimeLimit).Add(e.BackfillSafetyMargin).After(protectedStart)
}
