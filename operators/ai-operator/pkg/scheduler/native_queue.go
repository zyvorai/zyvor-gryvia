// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"errors"
	"fmt"
	"math"
	"sort"
	"time"
)

const MilliGPU int64 = 1000

var (
	ErrQueuePolicy      = errors.New("invalid queue policy")
	ErrQuotaExceeded    = errors.New("GPU quota exceeded")
	ErrGangUnsatisfied  = errors.New("gang cannot be admitted")
	ErrNoPreemptionPlan = errors.New("no safe preemption plan")
)

type NativeQueuePolicy struct {
	Name         string
	Parent       string // optional organizational parent
	GuaranteeGPU int64  // milli-GPU
	MaxGPU       int64  // milli-GPU; 0 = no explicit ceiling
	Weight       float64
	Borrow       bool
	Preemptible  bool
}

type NativeWorkload struct {
	ID              string
	DeviceResource  string // exact capacity pool; empty is legacy NVIDIA
	Queue           string
	Priority        int32
	CreatedAt       time.Time
	Deadline        time.Time     // desired start; zero means unspecified
	RuntimeLimit    time.Duration // bounded batch execution; zero means unknown
	Replicas        int
	MinAvailable    int
	GPUPerPod       int64 // milli-GPU
	ResourcesPerPod NativeResources
	Preemptible     bool
}

type NativeAllocation struct {
	WorkloadID      string
	DeviceResource  string
	ExpectedRelease time.Time // estimated release, never an actual reservation release
	Queue           string
	Priority        int32
	GPU             int64
	Resources       NativeResources // declared non-GPU resources for the entire allocation
	Preemptible     bool
}

type QueueUsage struct {
	UsedGPU       int64
	Resources     NativeResources
	GuaranteedGPU int64
	MaxGPU        int64
	Weight        float64
	DominantShare float64
}

type PreemptionVictim struct {
	WorkloadID     string
	DeviceResource string
	Queue          string
	Priority       int32
	GPU            int64
}

type AdmissionPlan struct {
	Allow       bool
	NeedGPU     int64
	BorrowedGPU int64
	Victims     []PreemptionVictim
	Reason      string
}

type NativeQueueEngine struct {
	DRADrivers           map[string]bool // opt-in exclusive node-local DRA capacity pools
	Policies             map[string]NativeQueuePolicy
	paths                map[string][]string // root to leaf
	parents              map[string]bool
	FairShareCapacity    NativeResources
	BackfillHoldAfter    time.Duration
	DeadlineOrdering     bool
	PredictiveBackfill   bool
	BackfillSafetyMargin time.Duration
}

func NewNativeQueueEngine(policies []NativeQueuePolicy) (*NativeQueueEngine, error) {
	e := &NativeQueueEngine{Policies: map[string]NativeQueuePolicy{}}
	if len(policies) == 0 {
		return nil, fmt.Errorf("%w: no queues configured", ErrQueuePolicy)
	}
	for _, p := range policies {
		if p.Name == "" || p.GuaranteeGPU < 0 || p.MaxGPU < 0 {
			return nil, fmt.Errorf("%w: bad policy for %q", ErrQueuePolicy, p.Name)
		}
		if p.MaxGPU > 0 && p.GuaranteeGPU > p.MaxGPU {
			return nil, fmt.Errorf("%w: guarantee exceeds max for %s", ErrQueuePolicy, p.Name)
		}
		if _, exists := e.Policies[p.Name]; exists {
			return nil, fmt.Errorf("%w: duplicate queue %q", ErrQueuePolicy, p.Name)
		}
		if math.IsNaN(p.Weight) || math.IsInf(p.Weight, 0) {
			return nil, fmt.Errorf("%w: non-finite queue weight", ErrQueuePolicy)
		}
		if p.Weight <= 0 {
			p.Weight = 1
		}
		e.Policies[p.Name] = p
	}
	e.paths = make(map[string][]string, len(e.Policies))
	e.parents = make(map[string]bool)
	for name, p := range e.Policies {
		if p.Parent != "" {
			if _, ok := e.Policies[p.Parent]; !ok {
				return nil, fmt.Errorf("%w: unknown parent %q for %q", ErrQueuePolicy, p.Parent, name)
			}
			e.parents[p.Parent] = true
		}
		seen := map[string]bool{}
		var path []string
		for current := name; current != ""; current = e.Policies[current].Parent {
			if seen[current] {
				return nil, fmt.Errorf("%w: parent cycle at %q", ErrQueuePolicy, current)
			}
			seen[current] = true
			path = append([]string{current}, path...)
			if _, ok := e.Policies[current]; !ok {
				return nil, fmt.Errorf("%w: unknown ancestor %q", ErrQueuePolicy, current)
			}
		}
		e.paths[name] = path
	}
	return e, nil
}

func normalizeNativeWorkload(w NativeWorkload) (NativeWorkload, error) {
	if w.ID == "" || w.Queue == "" || w.Replicas <= 0 || w.GPUPerPod <= 0 {
		return w, fmt.Errorf("%w: workload fields", ErrQueuePolicy)
	}
	if int64(w.Replicas) > math.MaxInt64/w.GPUPerPod {
		return w, fmt.Errorf("%w: GPU request overflows", ErrQueuePolicy)
	}
	if _, err := w.ResourcesPerPod.Scale(int64(w.Replicas)); err != nil {
		return w, err
	}
	if w.MinAvailable == 0 {
		w.MinAvailable = w.Replicas
	}
	if w.MinAvailable < 1 || w.MinAvailable > w.Replicas {
		return w, fmt.Errorf("%w: minAvailable", ErrQueuePolicy)
	}
	if w.CreatedAt.IsZero() {
		w.CreatedAt = time.Now()
	}
	return w, nil
}

// usageByQueue includes descendants so sibling queues cannot bypass a departmental cap.
// Unknown active queues fail closed at admission after a policy change.
func (e *NativeQueueEngine) usageByQueue(allocs []NativeAllocation) (map[string]int64, error) {
	out := map[string]int64{}
	var total int64
	for _, a := range allocs {
		if a.GPU <= 0 {
			continue
		}
		if total > math.MaxInt64-a.GPU {
			return nil, fmt.Errorf("%w: allocation total overflow", ErrQueuePolicy)
		}
		total += a.GPU
		path, ok := e.paths[a.Queue]
		if !ok {
			return nil, fmt.Errorf("%w: active allocation in unknown queue %q", ErrQueuePolicy, a.Queue)
		}
		for _, name := range path {
			if out[name] > math.MaxInt64-a.GPU {
				return nil, fmt.Errorf("%w: allocation usage overflow", ErrQueuePolicy)
			}
			out[name] += a.GPU
		}
	}
	return out, nil
}

// ValidateQueue rejects internal organizational nodes as submission targets.
func (e *NativeQueueEngine) ValidateQueue(name string) error {
	if _, ok := e.Policies[name]; !ok || e.parents[name] {
		return fmt.Errorf("%w: queue %q is not a configured leaf", ErrQueuePolicy, name)
	}
	return nil
}

func (e *NativeQueueEngine) compareShare(a, b string, used map[string]int64, resources map[string]NativeResources) int {
	pa, pb := e.paths[a], e.paths[b]
	for i := 0; i < len(pa) && i < len(pb); i++ {
		if pa[i] == pb[i] {
			continue
		}
		sa := e.share(pa[i], used, resources)
		sb := e.share(pb[i], used, resources)
		if sa < sb {
			return -1
		}
		if sa > sb {
			return 1
		}
		// Internal siblings need a stable order to keep the comparator transitive.
		if len(e.parents) > 0 {
			if pa[i] < pb[i] {
				return -1
			}
			return 1
		}
		return 0
	}
	return 0
}

func dominantShare(policy NativeQueuePolicy, used int64) float64 {
	den := policy.GuaranteeGPU
	if den <= 0 {
		den = policy.MaxGPU
	}
	if den <= 0 {
		den = MilliGPU
	}
	weight := policy.Weight
	if weight <= 0 {
		weight = 1
	}
	share := float64(used) / float64(den)
	// Queues still below guarantee get an explicit boost.
	if policy.GuaranteeGPU > 0 && used < policy.GuaranteeGPU {
		share *= 0.5
	}
	return share / weight
}

func (e *NativeQueueEngine) Snapshot(allocs []NativeAllocation) map[string]QueueUsage {
	used, err := e.usageByQueue(allocs)
	if err != nil {
		return nil
	}
	resources, err := e.resourceUsage(allocs)
	if err != nil {
		return nil
	}
	out := make(map[string]QueueUsage, len(e.Policies))
	for name, p := range e.Policies {
		out[name] = QueueUsage{
			UsedGPU: used[name], GuaranteedGPU: p.GuaranteeGPU, MaxGPU: p.MaxGPU,
			Resources: resources[name], Weight: p.Weight, DominantShare: e.share(name, used, resources),
		}
	}
	return out
}

// Order implements priority first, weighted dominant-resource fairness second, FIFO third.
// This is deliberately deterministic so the controller can recompute after restarts.
func (e *NativeQueueEngine) Order(pending []NativeWorkload, allocs []NativeAllocation) ([]NativeWorkload, error) {
	used, err := e.usageByQueue(allocs)
	if err != nil {
		return nil, err
	}
	resources, err := e.resourceUsage(allocs)
	if err != nil {
		return nil, err
	}
	out := append([]NativeWorkload(nil), pending...)
	for i := range out {
		w, err := normalizeNativeWorkload(out[i])
		if err != nil {
			return nil, err
		}
		if err := e.ValidateQueue(w.Queue); err != nil {
			return nil, err
		}
		out[i] = w
	}
	sort.SliceStable(out, func(i, j int) bool {
		if out[i].Priority != out[j].Priority {
			return out[i].Priority > out[j].Priority
		}
		if e.DeadlineOrdering && !out[i].Deadline.Equal(out[j].Deadline) {
			if out[i].Deadline.IsZero() {
				return false
			}
			if out[j].Deadline.IsZero() {
				return true
			}
			return out[i].Deadline.Before(out[j].Deadline)
		}
		if cmp := e.compareShare(out[i].Queue, out[j].Queue, used, resources); cmp != 0 {
			return cmp < 0
		}
		if out[i].CreatedAt.Equal(out[j].CreatedAt) {
			return out[i].ID < out[j].ID
		}
		return out[i].CreatedAt.Before(out[j].CreatedAt)
	})
	return out, nil
}

// PlanAdmission enforces minAvailable atomically. freeGPU is cluster-wide schedulable capacity
// after node filtering/holds. Existing placement still decides WHICH nodes.
func (e *NativeQueueEngine) PlanAdmission(w NativeWorkload, allocs []NativeAllocation, freeGPU int64) (AdmissionPlan, error) {
	var err error
	w, err = normalizeNativeWorkload(w)
	if err != nil {
		return AdmissionPlan{}, err
	}
	if err := e.ValidateQueue(w.Queue); err != nil {
		return AdmissionPlan{}, err
	}
	p := e.Policies[w.Queue]
	used, err := e.usageByQueue(allocs)
	if err != nil {
		return AdmissionPlan{}, err
	}
	resources, err := e.resourceUsage(allocs)
	if err != nil {
		return AdmissionPlan{}, err
	}
	minNeed := int64(w.MinAvailable) * w.GPUPerPod
	fullNeed := int64(w.Replicas) * w.GPUPerPod
	limit := fullNeed
	for _, name := range e.paths[w.Queue] {
		policy := e.Policies[name]
		// Subtraction avoids overflow when adding a large request to existing usage.
		if policy.MaxGPU > 0 {
			headroom := policy.MaxGPU - used[name]
			if headroom < minNeed {
				return AdmissionPlan{Reason: "queue max GPU exceeded: " + name}, ErrQuotaExceeded
			}
			if headroom < limit {
				limit = headroom
			}
		}
		if !policy.Borrow && policy.GuaranteeGPU > 0 {
			headroom := policy.GuaranteeGPU - used[name]
			if headroom < minNeed {
				return AdmissionPlan{Reason: "borrowing disabled and guarantee exhausted"}, ErrGangUnsatisfied
			}
			if headroom < limit {
				limit = headroom
			}
		}
	}
	if freeGPU < 0 {
		freeGPU = 0
	}
	if freeGPU >= minNeed {
		admit := limit
		if admit > freeGPU {
			admit = freeGPU
		}
		admit = (admit / w.GPUPerPod) * w.GPUPerPod
		borrowed := int64(0)
		if p.GuaranteeGPU > 0 && admit > p.GuaranteeGPU-used[w.Queue] {
			if used[w.Queue] > math.MaxInt64-admit {
				return AdmissionPlan{}, fmt.Errorf("%w: admission usage overflow", ErrQueuePolicy)
			}
			borrowed = used[w.Queue] + admit - p.GuaranteeGPU
		}
		return AdmissionPlan{Allow: true, NeedGPU: admit, BorrowedGPU: borrowed, Reason: "admitted"}, nil
	}

	// Native preemption is conservative: only lower-priority, explicitly preemptible
	// allocations are candidates. At equal priority we never evict.
	var candidates []PreemptionVictim
	for _, a := range allocs {
		if !a.Preemptible || a.Priority >= w.Priority || a.GPU <= 0 || NativeDeviceKey(a.DeviceResource) != NativeDeviceKey(w.DeviceResource) {
			continue
		}
		candidates = append(candidates, PreemptionVictim{
			WorkloadID: a.WorkloadID, DeviceResource: a.DeviceResource, Queue: a.Queue, Priority: a.Priority, GPU: a.GPU,
		})
	}
	sort.SliceStable(candidates, func(i, j int) bool {
		if candidates[i].Priority != candidates[j].Priority {
			return candidates[i].Priority < candidates[j].Priority
		}
		if cmp := e.compareShare(candidates[i].Queue, candidates[j].Queue, used, resources); cmp != 0 {
			return cmp > 0
		}
		return candidates[i].WorkloadID < candidates[j].WorkloadID
	})

	// Preserve another queue's guarantee unless the incoming workload stays within its own.
	// This prevents aggressive cross-team eviction. What earlier victims already took counts,
	// so several small allocations cannot add up to cutting into a guarantee.
	withinOwnGuarantee := minNeed <= p.GuaranteeGPU-used[w.Queue]
	reclaim := int64(0)
	taken := map[string]int64{}
	var victims []PreemptionVictim
	for _, v := range candidates {
		if v.Queue != w.Queue && !withinOwnGuarantee &&
			used[v.Queue]-taken[v.Queue]-v.GPU < e.Policies[v.Queue].GuaranteeGPU {
			continue
		}
		// In hierarchical mode protect every ancestor from net loss below its
		// guarantee. Shared ancestors receive the incoming allocation too.
		if len(e.parents) > 0 {
			protected := false
			for _, name := range e.paths[v.Queue] {
				credit := int64(0)
				for _, incoming := range e.paths[w.Queue] {
					if incoming == name {
						credit = minNeed
						break
					}
				}
				remaining := used[name] - taken[name] - v.GPU
				floor := e.Policies[name].GuaranteeGPU
				if used[name] < floor {
					floor = used[name]
				}
				if remaining < floor && credit < floor-remaining {
					protected = true
					break
				}
			}
			if protected {
				continue
			}
		}
		victims = append(victims, v)
		for _, name := range e.paths[v.Queue] {
			taken[name] += v.GPU
		}
		reclaim += v.GPU
		if reclaim >= minNeed-freeGPU {
			break
		}
	}
	if reclaim < minNeed-freeGPU {
		return AdmissionPlan{Reason: "insufficient capacity after safe preemption"}, ErrNoPreemptionPlan
	}
	return AdmissionPlan{Allow: true, NeedGPU: minNeed, Victims: victims, Reason: "admitted with preemption"}, nil
}
