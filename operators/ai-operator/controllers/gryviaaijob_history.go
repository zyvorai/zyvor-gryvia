// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"time"

	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const (
	ConditionRuntimeEstimate       = "WorkloadRuntimeEstimate"
	ConditionRightsizing           = "WorkloadRightsizing"
	ConditionAdaptiveFragmentation = "AdaptiveFragmentation"
)

type historicalPlacement struct {
	profile     string
	samples     int
	unavailable bool
}

func adaptiveRequested(job *gryviav1.GryviaAIJob) bool {
	return job.Annotations[scheduler.AnnotationAdaptiveFragmentation] == "true" &&
		job.Annotations[scheduler.AnnotationPlacementStrategy] == scheduler.StrategyFragmentation &&
		job.Annotations[scheduler.AnnotationFragmentationProfile] == ""
}

func historyCondition(job *gryviav1.GryviaAIJob, typ string, status metav1.ConditionStatus, reason, message string) bool {
	return meta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{
		Type: typ, Status: status, Reason: reason, Message: message, ObservedGeneration: job.Generation,
	})
}

// refreshWorkloadHistory writes advisory conditions ahead of native admission,
// including for queued jobs. A history read failure never prevents scheduling.
func (r *GryviaAIJobReconciler) refreshWorkloadHistory(ctx context.Context, job *gryviav1.GryviaAIJob, now time.Time) (historicalPlacement, error) {
	var result historicalPlacement
	family := job.Annotations[scheduler.AnnotationWorkloadFamily]
	adaptive := adaptiveRequested(job)
	if family == "" && !adaptive &&
		meta.FindStatusCondition(job.Status.Conditions, ConditionRuntimeEstimate) == nil &&
		meta.FindStatusCondition(job.Status.Conditions, ConditionRightsizing) == nil &&
		meta.FindStatusCondition(job.Status.Conditions, ConditionAdaptiveFragmentation) == nil {
		return result, nil
	}
	base := job.DeepCopy()
	changed := false
	if family == "" {
		changed = meta.RemoveStatusCondition(&job.Status.Conditions, ConditionRuntimeEstimate) || changed
		changed = meta.RemoveStatusCondition(&job.Status.Conditions, ConditionRightsizing) || changed
	}
	if !adaptive {
		changed = meta.RemoveStatusCondition(&job.Status.Conditions, ConditionAdaptiveFragmentation) || changed
	}
	if family != "" || adaptive {
		var jobs gryviav1.GryviaAIJobList
		eligible := scheduler.FixedHistoryShape(job)
		readable := true
		if eligible && (adaptive || scheduler.ValidWorkloadFamily(job)) {
			if err := r.List(ctx, &jobs, client.InNamespace(job.Namespace)); err != nil {
				readable = false
				r.Log.Info("workload history unavailable; using default placement", "namespace", job.Namespace)
			}
		}
		if family != "" {
			switch {
			case !scheduler.ValidWorkloadFamily(job):
				changed = historyCondition(job, ConditionRuntimeEstimate, metav1.ConditionFalse, "InvalidFamily", "workload-family must be a DNS label") || changed
				changed = historyCondition(job, ConditionRightsizing, metav1.ConditionUnknown, "InvalidFamily", "no matching utilization history") || changed
			case !eligible:
				changed = historyCondition(job, ConditionRuntimeEstimate, metav1.ConditionFalse, "UnsupportedShape", "history requires a fixed-width run-to-completion GPU job") || changed
				changed = historyCondition(job, ConditionRightsizing, metav1.ConditionUnknown, "UnsupportedShape", "no comparable fixed-width GPU observations") || changed
			case !readable:
				changed = historyCondition(job, ConditionRuntimeEstimate, metav1.ConditionUnknown, "HistoryUnavailable", "cannot read retained workload history") || changed
				changed = historyCondition(job, ConditionRightsizing, metav1.ConditionUnknown, "HistoryUnavailable", "cannot read retained utilization history") || changed
			default:
				h := scheduler.EstimateWorkloadHistory(job, jobs.Items, now)
				if h.Samples >= scheduler.HistoryMinSamples {
					msg := fmt.Sprintf("%d successful matching runs; elapsed p50=%s, p90=%s; advisory only, not a queue ETA or deadline", h.Samples, h.P50.Round(time.Second), h.P90.Round(time.Second))
					changed = historyCondition(job, ConditionRuntimeEstimate, metav1.ConditionTrue, "HistoricalEstimate", msg) || changed
				} else {
					msg := fmt.Sprintf("%d matching successful runs; need at least %d", h.Samples, scheduler.HistoryMinSamples)
					changed = historyCondition(job, ConditionRuntimeEstimate, metav1.ConditionUnknown, "InsufficientHistory", msg) || changed
				}
				if h.ReviewRightsizing {
					msg := fmt.Sprintf("%d final GPU-utilization snapshots at or below 30%%; benchmark a smaller shape separately; memory and throughput not established", h.UtilizationSamples)
					changed = historyCondition(job, ConditionRightsizing, metav1.ConditionTrue, "BenchmarkOpportunity", msg) || changed
				} else if h.UtilizationSamples < scheduler.RightsizingMinSamples || h.UtilizationSamples != h.Samples {
					msg := fmt.Sprintf("%d valid final snapshots across %d matching runs; insufficient complete utilization coverage", h.UtilizationSamples, h.Samples)
					changed = historyCondition(job, ConditionRightsizing, metav1.ConditionUnknown, "InsufficientTelemetry", msg) || changed
				} else {
					changed = historyCondition(job, ConditionRightsizing, metav1.ConditionFalse, "NoBenchmarkSignal", "no conservative smaller-shape benchmark signal from final snapshots") || changed
				}
			}
		}
		if adaptive {
			result.unavailable = !readable || !eligible
			if !result.unavailable {
				result.profile, result.samples = scheduler.AdaptiveFragmentationProfile(job, jobs.Items, now)
			}
		}
	}
	if changed {
		// Do not overwrite queue or lifecycle conditions changed concurrently.
		if err := r.Status().Patch(ctx, job, client.MergeFromWithOptions(base, client.MergeFromWithOptimisticLock{})); err != nil {
			return result, err
		}
	}
	return result, nil
}

// placementJob supplies derived weights only to the built-in scoring call.
// The stored annotation, pod template, resource requests and admission state
// are never mutated.
func (result historicalPlacement) placementJob(job *gryviav1.GryviaAIJob) *gryviav1.GryviaAIJob {
	if !adaptiveRequested(job) {
		return job
	}
	if result.profile == "" {
		reason := "InsufficientHistory"
		if result.unavailable {
			reason = "HistoryUnavailable"
		}
		historyCondition(job, ConditionAdaptiveFragmentation, metav1.ConditionFalse, reason,
			fmt.Sprintf("%d eligible wider successful runs; using default fragmentation weights", result.samples))
		return job
	}
	historyCondition(job, ConditionAdaptiveFragmentation, metav1.ConditionTrue, "LearnedWidths",
		fmt.Sprintf("%d eligible wider successful runs; applied per-node width:weight profile %s", result.samples, result.profile))
	copy := job.DeepCopy()
	copy.Annotations[scheduler.AnnotationFragmentationProfile] = result.profile
	return copy
}
