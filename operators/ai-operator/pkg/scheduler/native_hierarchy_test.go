// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"errors"
	"math"
	"testing"
	"time"
)

func hierarchy(t *testing.T) *NativeQueueEngine {
	t.Helper()
	e, err := NewNativeQueueEngine([]NativeQueuePolicy{
		{Name: "research", GuaranteeGPU: 4000, MaxGPU: 6000, Borrow: true},
		{Name: "vision", Parent: "research", GuaranteeGPU: 2000, Borrow: true},
		{Name: "language", Parent: "research", GuaranteeGPU: 2000, Borrow: true},
		{Name: "production", GuaranteeGPU: 4000, Borrow: true},
	})
	if err != nil {
		t.Fatal(err)
	}
	return e
}

func TestHierarchicalAdmissionUsesAggregateCeiling(t *testing.T) {
	e := hierarchy(t)
	allocs := []NativeAllocation{{WorkloadID: "v", Queue: "vision", GPU: 5000}}
	w := NativeWorkload{ID: "n", Queue: "language", Replicas: 4, MinAvailable: 1, GPUPerPod: 500}
	p, err := e.PlanAdmission(w, allocs, 8000)
	if err != nil || p.NeedGPU != 1000 {
		t.Fatalf("plan=%+v err=%v", p, err)
	}
	w.MinAvailable = 3
	if _, err := e.PlanAdmission(w, allocs, 8000); !errors.Is(err, ErrQuotaExceeded) {
		t.Fatalf("ancestor ceiling skipped: %v", err)
	}
	if got := e.Snapshot(allocs)["research"].UsedGPU; got != 5000 {
		t.Fatalf("aggregate usage=%d", got)
	}
}

func TestHierarchicalFairnessPrioritizesUnderusedDepartment(t *testing.T) {
	e := hierarchy(t)
	now := time.Now()
	waiting := []NativeWorkload{
		{ID: "a", Queue: "language", Replicas: 1, GPUPerPod: 1000, CreatedAt: now},
		{ID: "b", Queue: "production", Replicas: 1, GPUPerPod: 1000, CreatedAt: now.Add(time.Second)},
	}
	allocs := []NativeAllocation{{WorkloadID: "v", Queue: "vision", GPU: 4000}}
	ordered, err := e.Order(waiting, allocs)
	if err != nil || ordered[0].Queue != "production" {
		t.Fatalf("order=%+v err=%v", ordered, err)
	}
}

func TestHierarchyRejectsBadPolicyAndNonLeaf(t *testing.T) {
	for _, policies := range [][]NativeQueuePolicy{
		{{Name: "a", Parent: "missing"}},
		{{Name: "a", Parent: "a"}},
		{{Name: "a", Parent: "b"}, {Name: "b", Parent: "a"}},
	} {
		if _, err := NewNativeQueueEngine(policies); !errors.Is(err, ErrQueuePolicy) {
			t.Fatalf("invalid hierarchy accepted: %+v", policies)
		}
	}
	e := hierarchy(t)
	w := NativeWorkload{ID: "n", Queue: "research", Replicas: 1, GPUPerPod: 1000}
	if _, err := e.PlanAdmission(w, nil, 1000); !errors.Is(err, ErrQueuePolicy) {
		t.Fatalf("internal queue accepted: %v", err)
	}
}

func TestHierarchyPreemptionProtectsAncestor(t *testing.T) {
	e := hierarchy(t)
	allocs := []NativeAllocation{
		{WorkloadID: "v", Queue: "vision", GPU: 3000, Preemptible: true},
		{WorkloadID: "l", Queue: "language", GPU: 1000},
	}
	w := NativeWorkload{ID: "p", Queue: "production", Replicas: 1, GPUPerPod: 1000, Priority: 5}
	if p, err := e.PlanAdmission(w, allocs, 0); !errors.Is(err, ErrNoPreemptionPlan) {
		t.Fatalf("department guarantee violated: %+v %v", p, err)
	}
}

func TestHierarchyAncestorBorrowingDisabled(t *testing.T) {
	e, err := NewNativeQueueEngine([]NativeQueuePolicy{
		{Name: "parent", GuaranteeGPU: 2000},
		{Name: "a", Parent: "parent", Borrow: true},
		{Name: "b", Parent: "parent", Borrow: true},
	})
	if err != nil {
		t.Fatal(err)
	}
	w := NativeWorkload{ID: "n", Queue: "a", Replicas: 1, GPUPerPod: 1000}
	if _, err := e.PlanAdmission(w, []NativeAllocation{{Queue: "b", GPU: 1500}}, 8000); !errors.Is(err, ErrGangUnsatisfied) {
		t.Fatalf("ancestor borrowing bypass: %v", err)
	}
}

func TestHierarchyAccountingFailsClosed(t *testing.T) {
	e := hierarchy(t)
	w := NativeWorkload{ID: "n", Queue: "language", Replicas: 1, GPUPerPod: 1000}
	for _, allocs := range [][]NativeAllocation{
		{{Queue: "deleted", GPU: 1000}},
		{{Queue: "vision", GPU: math.MaxInt64}, {Queue: "production", GPU: 1}},
	} {
		if _, err := e.PlanAdmission(w, allocs, 1000); !errors.Is(err, ErrQueuePolicy) {
			t.Fatalf("invalid accounting accepted: %+v", allocs)
		}
	}
}
