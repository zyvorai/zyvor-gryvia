// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

// Queue explanation categories of the native queue scheduler for a job that got a plan but cannot start.
const (
	categoryQuotaExhausted       = "QuotaExhausted"
	categoryInsufficientCapacity = "InsufficientCapacity"
)

// nativeQueueExplanation says why the native gate holds a job. The queue figures are filled only when the queue
// has a policy: nominal is its guarantee, inUse the GPUs of the admitted jobs in it and borrowed the part of
// inUse above the guarantee. The engine counts milli-GPU; a started GPU counts as a whole one.
func nativeQueueExplanation(category, message, queue string, engine *scheduler.NativeQueueEngine, allocs []scheduler.NativeAllocation) *gryviav1.QueueExplanation {
	out := &gryviav1.QueueExplanation{Category: category, Message: message}
	if engine == nil {
		return out
	}
	policy, ok := engine.Policies[queue]
	if !ok {
		return out
	}
	var used int64
	for _, a := range allocs {
		if a.Queue == queue && a.GPU > 0 {
			used += a.GPU
		}
	}
	whole := func(milli int64) int64 { return (milli + scheduler.MilliGPU - 1) / scheduler.MilliGPU }
	out.ClusterQueue = queue
	out.Nominal = whole(policy.GuaranteeGPU)
	out.InUse = whole(used)
	if policy.GuaranteeGPU > 0 && used > policy.GuaranteeGPU {
		out.Borrowed = whole(used - policy.GuaranteeGPU)
	}
	return out
}
