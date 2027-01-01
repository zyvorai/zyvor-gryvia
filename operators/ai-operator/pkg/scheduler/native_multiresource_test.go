// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"errors"
	"math"
	"testing"
	"time"
)

func TestNativeDominantResourceOrdering(t *testing.T) {
	e, err := NewNativeQueueEngine([]NativeQueuePolicy{
		{Name: "a", Weight: 1, Borrow: true},
		{Name: "b", Weight: 1, Borrow: true},
	})
	if err != nil {
		t.Fatal(err)
	}
	allocs := []NativeAllocation{
		{Queue: "a", GPU: 1000, Resources: NativeResources{CPUMilli: 8000, MemoryMiB: 1000}},
		{Queue: "b", GPU: 2000, Resources: NativeResources{CPUMilli: 1000, MemoryMiB: 2000}},
	}
	now := time.Now()
	pending := []NativeWorkload{
		{ID: "a", Queue: "a", Replicas: 1, GPUPerPod: 1000, CreatedAt: now},
		{ID: "b", Queue: "b", Replicas: 1, GPUPerPod: 1000, CreatedAt: now},
	}
	ordered, err := e.Order(pending, allocs)
	if err != nil || ordered[0].ID != "a" {
		t.Fatalf("legacy order=%+v err=%v", ordered, err)
	}
	if err := e.ConfigureFairShare(NativeResources{GPUMilli: 8000, CPUMilli: 10000, MemoryMiB: 10000}, 0); err != nil {
		t.Fatal(err)
	}
	ordered, err = e.Order(pending, allocs)
	if err != nil || ordered[0].ID != "b" {
		t.Fatalf("DRF order=%+v err=%v", ordered, err)
	}
	if got := e.Snapshot(allocs)["a"].DominantShare; got != 0.8 {
		t.Fatalf("share=%v", got)
	}
}

func TestNativeHierarchicalResourceUsage(t *testing.T) {
	e := hierarchy(t)
	if err := e.ConfigureFairShare(NativeResources{GPUMilli: 8000, VRAMMiB: 10000}, 0); err != nil {
		t.Fatal(err)
	}
	allocs := []NativeAllocation{
		{Queue: "vision", GPU: 1000, Resources: NativeResources{VRAMMiB: 3000}},
		{Queue: "language", GPU: 1000, Resources: NativeResources{VRAMMiB: 4000}},
	}
	usage := e.Snapshot(allocs)["research"]
	if usage.Resources.VRAMMiB != 7000 || usage.DominantShare != 0.7 {
		t.Fatalf("aggregate resource usage=%+v", usage)
	}
}

func TestNativeMultiresourceInvalidAccounting(t *testing.T) {
	e := hierarchy(t)
	if err := e.ConfigureFairShare(NativeResources{CPUMilli: 1000}, 0); !errors.Is(err, ErrQueuePolicy) {
		t.Fatalf("accepted missing GPU denominator: %v", err)
	}
	if err := e.ConfigureFairShare(NativeResources{GPUMilli: 8000, CPUMilli: 1000}, 0); err != nil {
		t.Fatal(err)
	}
	allocs := []NativeAllocation{
		{Queue: "vision", GPU: 1000, Resources: NativeResources{CPUMilli: math.MaxInt64}},
		{Queue: "language", GPU: 1000, Resources: NativeResources{CPUMilli: 1}},
	}
	if _, err := e.Order(nil, allocs); !errors.Is(err, ErrQueuePolicy) {
		t.Fatalf("overflow was accepted: %v", err)
	}
	if _, err := (NativeResources{MemoryMiB: math.MaxInt64}).Scale(2); err == nil {
		t.Fatal("replica product overflow was accepted")
	}
}

func TestNativeBackfillHold(t *testing.T) {
	e := hierarchy(t)
	if err := e.ConfigureFairShare(NativeResources{}, time.Hour); err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	head := NativeWorkload{ID: "head", Queue: "vision", Replicas: 4, GPUPerPod: 1000, CreatedAt: now.Add(-2 * time.Hour)}
	if !e.HoldForBackfill(head, nil, 1000, 8000, now) {
		t.Fatal("old capacity-blocked workload was bypassed")
	}
	head.CreatedAt = now.Add(-time.Minute)
	if e.HoldForBackfill(head, nil, 1000, 8000, now) {
		t.Fatal("young job blocked backfill")
	}
	head.CreatedAt = now.Add(-2 * time.Hour)
	if e.HoldForBackfill(head, nil, 1000, 2000, now) {
		t.Fatal("impossible job blocked backfill")
	}
	if e.HoldForBackfill(head, []NativeAllocation{{Queue: "language", GPU: 5000}}, 1000, 8000, now) {
		t.Fatal("quota-blocked job blocked unrelated backfill")
	}
}
