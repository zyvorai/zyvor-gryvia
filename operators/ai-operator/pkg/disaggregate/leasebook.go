// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package disaggregate

import (
	"encoding/hex"
	"fmt"
	"sync"
	"time"
)

const maxWorkerLeaseRecords = 8192

type workerLeaseRecord struct {
	lease         StageLease
	tokens, bytes int64
	released      bool
}

// LeaseBook is an adapter-side capacity fence for one worker process. All
// coordinators reaching that worker must use the same book. Engines must
// still enforce real GPU capacity and cancel their work at the lease deadline.
type LeaseBook struct {
	mu                    sync.Mutex
	scope                 Scope
	worker                WorkerConfig
	records               map[string]workerLeaseRecord
	active, tokens, bytes int64
}

func NewLeaseBook(scope Scope, worker WorkerConfig) (*LeaseBook, error) {
	if !identifier.MatchString(scope.Namespace) || !identifier.MatchString(scope.Pool) ||
		!identifier.MatchString(scope.Model) || !identifier.MatchString(scope.Revision) ||
		!identifier.MatchString(worker.ID) || (worker.Role != "prefill" && worker.Role != "decode") ||
		worker.TokenCapacity <= 0 || worker.TokenCapacity > maxTokens ||
		worker.KVCapacityBytes <= 0 || worker.KVCapacityBytes > maxKVBytes ||
		worker.MaxInflight <= 0 || worker.MaxInflight > 1024 {
		return nil, fmt.Errorf("invalid worker lease book configuration")
	}
	return &LeaseBook{scope: scope, worker: worker, records: map[string]workerLeaseRecord{}}, nil
}

func (b *LeaseBook) validLease(l StageLease) bool {
	_, err := hex.DecodeString(l.RequestID)
	return l.Scope == b.scope && len(l.RequestID) == 32 && err == nil &&
		identifier.MatchString(l.PrefillID) && identifier.MatchString(l.DecodeID) && l.PrefillID != l.DecodeID &&
		(l.Transport == "tcp" || l.Transport == "rdma") &&
		((b.worker.Role == "prefill" && l.PrefillID == b.worker.ID) || (b.worker.Role == "decode" && l.DecodeID == b.worker.ID)) &&
		l.Demand.PromptTokens > 0 && l.Demand.DecodeTokens > 0 && l.Demand.PromptTokens <= maxTokens &&
		l.Demand.DecodeTokens <= maxTokens-l.Demand.PromptTokens &&
		l.Demand.PromptKVBytes > 0 && l.Demand.DecodeKVBytes >= l.Demand.PromptKVBytes &&
		l.Demand.DecodeKVBytes <= maxKVBytes
}

func (b *LeaseBook) prune(now time.Time) {
	for id, record := range b.records {
		if now.Before(record.lease.ExpiresAt) {
			continue
		}
		if !record.released {
			b.active--
			b.tokens -= record.tokens
			b.bytes -= record.bytes
		}
		delete(b.records, id)
	}
}

// Acquire validates the coordinator lease and reserves actual measured stage
// demand against worker-local limits. The decode reservation must include the
// actual prompt plus the entire permitted output. Duplicate IDs, including
// released tickets before expiry, are rejected rather than replayed.
func (b *LeaseBook) Acquire(l StageLease, tokens, kvBytes int64, now time.Time) error {
	if !b.validLease(l) || !now.Before(l.ExpiresAt) || l.ExpiresAt.Sub(now) > time.Hour ||
		tokens <= 0 || kvBytes <= 0 {
		return fmt.Errorf("invalid or expired worker lease")
	}
	tokenBound, byteBound := l.Demand.PromptTokens, l.Demand.PromptKVBytes
	if b.worker.Role == "decode" {
		tokenBound += l.Demand.DecodeTokens
		byteBound = l.Demand.DecodeKVBytes
		if tokens <= l.Demand.DecodeTokens {
			return fmt.Errorf("decode reservation must include prompt and full output")
		}
	}
	if tokens > tokenBound || kvBytes > byteBound {
		return fmt.Errorf("actual stage demand exceeds coordinator lease")
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	b.prune(now)
	if _, exists := b.records[l.RequestID]; exists {
		return fmt.Errorf("worker lease already used")
	}
	if len(b.records) >= maxWorkerLeaseRecords || b.active >= b.worker.MaxInflight ||
		tokens > b.worker.TokenCapacity-b.tokens || kvBytes > b.worker.KVCapacityBytes-b.bytes {
		return fmt.Errorf("worker capacity unavailable")
	}
	b.records[l.RequestID] = workerLeaseRecord{lease: l, tokens: tokens, bytes: kvBytes}
	b.active++
	b.tokens += tokens
	b.bytes += kvBytes
	return nil
}

// Release is idempotent for an identical lease. Retain a tombstone until
// expiry so a late duplicate prefill/decode call cannot acquire it again.
// Call this only after engine work and transfer resources are actually freed.
func (b *LeaseBook) Release(l StageLease, now time.Time) error {
	if !b.validLease(l) {
		return fmt.Errorf("invalid worker release")
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	b.prune(now)
	record, ok := b.records[l.RequestID]
	if !ok {
		// A release may race ahead of a delayed stage request. Fence that
		// request ID until expiry even if no reservation was ever created.
		if now.Before(l.ExpiresAt) {
			if l.ExpiresAt.Sub(now) > time.Hour || len(b.records) >= maxWorkerLeaseRecords {
				return fmt.Errorf("worker release fence unavailable")
			}
			b.records[l.RequestID] = workerLeaseRecord{lease: l, released: true}
		}
		return nil
	}
	// JSON round trips discard monotonic clock metadata; compare instants.
	expected := record.lease
	expected.ExpiresAt = l.ExpiresAt
	if expected != l || !record.lease.ExpiresAt.Equal(l.ExpiresAt) {
		return fmt.Errorf("worker release does not match the reserved lease")
	}
	if !record.released {
		b.active--
		b.tokens -= record.tokens
		b.bytes -= record.bytes
		record.released = true
		b.records[l.RequestID] = record
	}
	return nil
}

// Inventory reports book headroom. Before exposing it, the engine adapter
// must clamp FreeTokens/FreeKVBytes/AvailableSlots to actual engine headroom
// and mark Ready false if the engine or transfer connector is unavailable.
func (b *LeaseBook) Inventory(now time.Time, ready bool, queueMillis float64) Inventory {
	b.mu.Lock()
	defer b.mu.Unlock()
	b.prune(now)
	return Inventory{Scope: b.scope, WorkerID: b.worker.ID, Role: b.worker.Role,
		Ready: ready && valid(queueMillis), ObservedAt: now,
		FreeTokens: b.worker.TokenCapacity - b.tokens, FreeKVBytes: b.worker.KVCapacityBytes - b.bytes,
		AvailableSlots: b.worker.MaxInflight - b.active, QueueMillis: queueMillis}
}
