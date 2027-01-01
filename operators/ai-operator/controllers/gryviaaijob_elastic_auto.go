// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"strconv"
	"time"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const (
	AnnotationElasticAutoscale = "gryvia.io/elastic-autoscale"
	AnnotationResizeCheckpoint = "gryvia.io/resize-checkpoint"
	ConditionElasticAutoscale  = "ElasticAutoscale"
	elasticResizeCooldown      = 5 * time.Minute
	cmResizeBaseline           = "resizeBaselineStep"
)

func elasticAutoscale(job *gryviav1.GryviaAIJob) bool {
	_, _, ok := job.Spec.Distributed.ElasticBounds()
	return ok && job.Annotations[AnnotationElasticAutoscale] == "true" && job.Spec.Distributed.Elastic.DesiredNodes == 0
}

// resizeTarget estimates available workers for opt-in automatic jobs. Existing
// quota/admission reserve distributed.nodes, so this never borrows past that
// upper bound. Shrink only if not all of the current workers are Ready.
func (r *GryviaAIJobReconciler) resizeTarget(ctx context.Context, job *gryviav1.GryviaAIJob, bj *batchv1.Job, current int32) (int32, bool) {
	report := func(reason, message string) (int32, bool) {
		r.updateCondition(job, ConditionElasticAutoscale, metav1.ConditionFalse, reason, message)
		return current, false
	}
	if r.KAIScheduler || r.VolcanoScheduler || bj.Labels[LabelKueueQueue] != "" ||
		job.Annotations[scheduler.AnnotationPinPlacement] == "true" || job.Annotations[scheduler.AnnotationGPUShare] != "" {
		return report("UnsupportedPlacement", "automatic resize requires built-in, unpinned whole-GPU or explicit MIG placement")
	}
	if !r.CheckpointGuard || job.Status.Checkpoint == nil {
		return report("CheckpointGuardRequired", "automatic resize requires an injected checkpoint guard")
	}
	if (bj.Spec.Suspend != nil && *bj.Spec.Suspend) || job.Spec.Suspend || current < 1 || bj.Status.Succeeded > 0 {
		return report("WorkloadNotResizable", "suspended, finishing or unstarted workload")
	}
	if st := job.Status.Elastic; st != nil && st.LastResizeTime != nil &&
		time.Since(st.LastResizeTime.Time) < elasticResizeCooldown {
		return report("Cooldown", "waiting five minutes after the previous resize")
	}
	min, _, _ := job.Spec.Distributed.ElasticBounds()
	n, err := scheduler.EstimateElasticWorkers(ctx, r.Client, job, bj, r.placementHeld(job))
	if err != nil {
		return report("CapacityUnknown", err.Error())
	}
	if n < min {
		return report("BelowMinimum", "eligible capacity is below minNodes; retaining current size")
	}
	if n < current && (bj.Status.Ready == nil || *bj.Status.Ready >= current) {
		return report("HealthyOrUnknown", "refusing to shrink a fully ready or unobserved worker group")
	}
	if n > current && (bj.Status.Ready == nil || *bj.Status.Ready < current) {
		return report("WorkersNotReady", "waiting for current workers before growing")
	}
	r.updateCondition(job, ConditionElasticAutoscale, metav1.ConditionTrue, "CapacityEstimated",
		fmt.Sprintf("eligible worker estimate %d (current %d)", n, current))
	return n, true
}

// awaitResizeCheckpoint uses the existing guard protocol. A timestamp newer
// than this request and an advanced committed step are required; an old
// checkpoint report never unlocks a resize. This is trainer-reported evidence,
// not independent verification of the checkpoint files.
func (r *GryviaAIJobReconciler) awaitResizeCheckpoint(ctx context.Context, job *gryviav1.GryviaAIJob, bj *batchv1.Job, current, want int32, now time.Time) (bool, error) {
	wait := func(reason, msg string) (bool, error) {
		r.updateCondition(job, ConditionResizeBlocked, metav1.ConditionTrue, reason, msg)
		return false, nil
	}
	cp := job.Status.Checkpoint
	if !r.CheckpointGuard || cp == nil || cp.StatusConfigMap != checkpointStatusName(job) {
		return wait("CheckpointGuardRequired", "resize requires the injected checkpoint guard and its status ConfigMap")
	}
	if bj.Spec.Suspend != nil && *bj.Spec.Suspend {
		return wait("Suspended", "cannot checkpoint a suspended Job")
	}
	var cm corev1.ConfigMap
	if err := r.Get(ctx, types.NamespacedName{Namespace: job.Namespace, Name: cp.StatusConfigMap}, &cm); err != nil {
		return false, err
	}
	if !metav1.IsControlledBy(&cm, job) {
		return wait("CheckpointOwnerMismatch", "checkpoint status ConfigMap is not owned by the Job")
	}
	// Include the resize counter and exact target to prevent stale reports
	// from an earlier membership change being accepted.
	reason := fmt.Sprintf("elastic resize %s %d:%d->%d", bj.UID, job.Status.Elastic.Resizes, current, want)
	asked, aerr := time.Parse(time.RFC3339, cm.Data[cmRequestedAt])
	committed, cerr := time.Parse(time.RFC3339, cm.Data[cmCommittedAt])
	step, serr := strconv.ParseInt(cm.Data[cmCommittedStep], 10, 64)
	baseline, berr := strconv.ParseInt(cm.Data[cmResizeBaseline], 10, 64)
	if cm.Data[cmRequestReason] == reason && aerr == nil && berr == nil {
		if cerr == nil && serr == nil && step > baseline && committed.After(asked) && !committed.After(now) {
			return true, nil
		}
		return wait("AwaitingCheckpoint", "waiting for a new committed checkpoint after the resize request")
	}
	if aerr == nil && (cerr != nil || !committed.After(asked)) {
		return wait("CheckpointInProgress", "another checkpoint request is still in progress")
	}
	if cm.Data == nil {
		cm.Data = map[string]string{}
	}
	if serr != nil || step < 0 {
		step = -1 // first valid commit may be step zero
	}
	cm.Data[cmRequestedAt] = now.UTC().Format(time.RFC3339)
	cm.Data[cmRequestReason] = reason
	cm.Data[cmResizeBaseline] = strconv.FormatInt(step, 10)
	if err := r.Update(ctx, &cm); err != nil {
		return false, err
	}
	return wait("AwaitingCheckpoint", "requested a fresh checkpoint before resizing")
}
