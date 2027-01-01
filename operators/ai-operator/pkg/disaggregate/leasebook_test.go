// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package disaggregate

import (
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func workerLease(i int, now time.Time) StageLease {
	return StageLease{Scope: testScope, RequestID: fmt.Sprintf("%032x", i), PrefillID: "p", DecodeID: "d",
		Transport: "rdma", ExpiresAt: now.Add(time.Minute),
		Demand: Demand{PromptTokens: 100, DecodeTokens: 50, PromptKVBytes: 1000, DecodeKVBytes: 1500}}
}

func TestWorkerLeaseBookGlobalAdmission(t *testing.T) {
	now := time.Now()
	w := WorkerConfig{ID: "d", Role: "decode", TokenCapacity: 250, KVCapacityBytes: 2500, MaxInflight: 8}
	b, err := NewLeaseBook(testScope, w)
	if err != nil {
		t.Fatal(err)
	}
	var wg sync.WaitGroup
	var accepted atomic.Int32
	leases := make(chan StageLease, 20)
	for i := 0; i < 20; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			l := workerLease(i, now)
			if b.Acquire(l, 150, 1500, now) == nil {
				accepted.Add(1)
				leases <- l
			}
		}(i)
	}
	wg.Wait()
	close(leases)
	if accepted.Load() != 1 {
		t.Fatalf("worker-global token and byte capacity overcommitted: %d", accepted.Load())
	}
	l := <-leases
	i := b.Inventory(now, true, 0)
	if i.FreeTokens != 100 || i.FreeKVBytes != 1000 || i.AvailableSlots != 7 {
		t.Fatalf("incorrect worker inventory: %+v", i)
	}
	wrong := l
	wrong.Revision = "foreign"
	if b.Release(wrong, now) == nil {
		t.Fatal("foreign revision released a lease")
	}
	if err := b.Release(l, now); err != nil {
		t.Fatal(err)
	}
	if err := b.Release(l, now); err != nil {
		t.Fatal(err)
	}
	if err := b.Acquire(l, 150, 1500, now); err == nil {
		t.Fatal("released ticket replayed before expiry")
	}
	i = b.Inventory(now, true, 0)
	if i.FreeTokens != 250 || i.FreeKVBytes != 2500 || i.AvailableSlots != 8 {
		t.Fatalf("release leaked or overcredited: %+v", i)
	}
}

func TestWorkerLeaseBookExpiryAndReleaseBeforeAcquire(t *testing.T) {
	now := time.Now()
	b, err := NewLeaseBook(testScope, WorkerConfig{ID: "p", Role: "prefill", TokenCapacity: 100, KVCapacityBytes: 1000, MaxInflight: 1})
	if err != nil {
		t.Fatal(err)
	}
	l := workerLease(1, now)
	if err := b.Release(l, now); err != nil {
		t.Fatal(err)
	}
	if b.Acquire(l, 100, 1000, now) == nil {
		t.Fatal("late request crossed release fence")
	}
	l = workerLease(2, now)
	if b.Acquire(l, 101, 1000, now) == nil {
		t.Fatal("actual tokens exceed lease")
	}
	if err := b.Acquire(l, 100, 1000, now); err != nil {
		t.Fatal(err)
	}
	at := l.ExpiresAt
	if i := b.Inventory(at, true, 1); i.FreeTokens != 100 || i.AvailableSlots != 1 {
		t.Fatalf("expired capacity not reclaimed: %+v", i)
	}
	if b.Acquire(l, 100, 1000, at) == nil {
		t.Fatal("expired lease was reacquired")
	}
}
