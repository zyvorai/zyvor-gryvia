// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"testing"
	"time"
)

func TestDeadlineOrderingOptIn(t *testing.T) {
	e, err := NewNativeQueueEngine([]NativeQueuePolicy{{Name: "q", Borrow: true}})
	if err != nil {
		t.Fatal(err)
	}
	now := time.Unix(10000, 0)
	jobs := []NativeWorkload{
		{ID: "old", Queue: "q", Replicas: 1, GPUPerPod: 1000, CreatedAt: now},
		{ID: "late", Queue: "q", Replicas: 1, GPUPerPod: 1000, CreatedAt: now.Add(time.Minute), Deadline: now.Add(time.Hour)},
		{ID: "urgent", Queue: "q", Replicas: 1, GPUPerPod: 1000, CreatedAt: now.Add(2 * time.Minute), Deadline: now.Add(30 * time.Minute)},
		{ID: "priority", Queue: "q", Priority: 1, Replicas: 1, GPUPerPod: 1000, CreatedAt: now},
	}
	for _, enabled := range []bool{false, true} {
		e.DeadlineOrdering = enabled
		order, err := e.Order(jobs, nil)
		if err != nil {
			t.Fatal(err)
		}
		want := []string{"priority", "old", "late", "urgent"}
		if enabled {
			want = []string{"priority", "urgent", "late", "old"}
		}
		for i, id := range want {
			if order[i].ID != id {
				t.Fatalf("enabled=%v position=%d: want %s, got %+v", enabled, i, id, order)
			}
		}
	}
}

func TestPredictStartRespectsQuotaAndUnknownReleases(t *testing.T) {
	e, err := NewNativeQueueEngine([]NativeQueuePolicy{
		{Name: "root", MaxGPU: 4000, Borrow: true},
		{Name: "q", Parent: "root", Borrow: true},
		{Name: "other", Borrow: true},
	})
	if err != nil {
		t.Fatal(err)
	}
	e.PredictiveBackfill = true
	e.BackfillSafetyMargin = 5 * time.Minute
	now := time.Unix(10000, 0)
	w := NativeWorkload{ID: "head", Queue: "q", Replicas: 3, GPUPerPod: 1000}
	a := []NativeAllocation{
		{WorkloadID: "early", Queue: "other", GPU: 2000, ExpectedRelease: now.Add(10 * time.Minute)},
		{WorkloadID: "quota", Queue: "q", GPU: 2000, ExpectedRelease: now.Add(20 * time.Minute)},
		{WorkloadID: "unknown", Queue: "other", GPU: 1000},
	}
	at, ok := e.PredictStart(w, a, 6000, now)
	if !ok || !at.Equal(now.Add(25*time.Minute)) {
		t.Fatalf("quota release must determine estimated start, got %v %v", at, ok)
	}
	a[1].ExpectedRelease = now.Add(-time.Minute)
	if _, ok := e.PredictStart(w, a, 6000, now); ok {
		t.Fatal("overdue jobs must not be assumed released")
	}
	w.Replicas = 5
	if _, ok := e.PredictStart(w, a, 6000, now); ok {
		t.Fatal("impossible subtree quota must not reserve a window")
	}
}

func TestPredictStartHandlesOvercommitAndSimultaneousReleases(t *testing.T) {
	e, err := NewNativeQueueEngine([]NativeQueuePolicy{{Name: "q", Borrow: true}})
	if err != nil {
		t.Fatal(err)
	}
	e.PredictiveBackfill = true
	now := time.Unix(10000, 0)
	a := []NativeAllocation{
		{WorkloadID: "a", Queue: "q", GPU: 2000, ExpectedRelease: now.Add(time.Minute)},
		{WorkloadID: "b", Queue: "q", GPU: 1000, ExpectedRelease: now.Add(2 * time.Minute)},
		{WorkloadID: "c", Queue: "q", GPU: 1000, ExpectedRelease: now.Add(2 * time.Minute)},
		{WorkloadID: "d", Queue: "q", GPU: 2000},
	}
	w := NativeWorkload{ID: "head", Queue: "q", Replicas: 2, GPUPerPod: 1000}
	if at, ok := e.PredictStart(w, a, 4000, now); !ok || !at.Equal(now.Add(2*time.Minute)) {
		t.Fatalf("must subtract initial overcommit and group same-time releases: %v %v", at, ok)
	}
	e.PredictiveBackfill = false
	if _, ok := e.PredictStart(w, a, 4000, now); ok {
		t.Fatal("prediction must be opt-in")
	}
}

func TestPredictiveBackfillWindow(t *testing.T) {
	e := &NativeQueueEngine{PredictiveBackfill: true, BackfillSafetyMargin: 5 * time.Minute}
	now := time.Unix(10000, 0)
	w := NativeWorkload{ID: "short", Queue: "q", Replicas: 2, GPUPerPod: 1000, RuntimeLimit: 10 * time.Minute}
	p := AdmissionPlan{Allow: true, NeedGPU: 2000}
	if !e.CanPredictivelyBackfill(w, p, now, now.Add(15*time.Minute)) {
		t.Fatal("bounded full allocation exactly within window should fit")
	}
	if e.CanPredictivelyBackfill(w, p, now, now.Add(15*time.Minute-time.Second)) {
		t.Fatal("must reject overrun")
	}
	p.Victims = []PreemptionVictim{{WorkloadID: "victim"}}
	if e.CanPredictivelyBackfill(w, p, now, now.Add(time.Hour)) {
		t.Fatal("backfill must not preempt")
	}
	p.Victims = nil
	p.NeedGPU = 1000
	if e.CanPredictivelyBackfill(w, p, now, now.Add(time.Hour)) {
		t.Fatal("partial backfill must not admit")
	}
	p.NeedGPU = 2000
	w.RuntimeLimit = 0
	if e.CanPredictivelyBackfill(w, p, now, now.Add(time.Hour)) {
		t.Fatal("unbounded jobs cannot backfill")
	}
}
