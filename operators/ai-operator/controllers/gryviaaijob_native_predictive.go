// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"math"
	"time"

	batchv1 "k8s.io/api/batch/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const AnnotationQueueDeadline = "gryvia.io/queue-deadline"

func nativeBatchRuntime(seconds *int64) time.Duration {
	if seconds == nil || *seconds <= 0 || *seconds > math.MaxInt64/int64(time.Second) {
		return 0
	}
	return time.Duration(*seconds) * time.Second
}

// A new batch Job's deadline is a runtime estimate, not a guaranteed GPU
// release. Existing workloads, suspended jobs and services are not candidates.
func (r *GryviaAIJobReconciler) enrichNativePending(ctx context.Context, job *gryviav1.GryviaAIJob, w *scheduler.NativeWorkload, e *scheduler.NativeQueueEngine) error {
	if e.DeadlineOrdering {
		if raw := job.Annotations[AnnotationQueueDeadline]; raw != "" {
			deadline, err := time.Parse(time.RFC3339, raw)
			if err != nil || deadline.IsZero() {
				return fmt.Errorf("%s must be a nonzero RFC3339 timestamp", AnnotationQueueDeadline)
			}
			w.Deadline = deadline
		}
	}
	if !e.PredictiveBackfill || scheduler.UsesDRA(job) || job.Spec.Suspend || job.Labels[LabelKueueQueue] != "" {
		return nil
	}
	seconds, err := job.Spec.TimeoutSeconds()
	if err != nil || nativeBatchRuntime(seconds) == 0 {
		return nil
	}
	kind, err := r.resolveWorkloadKind(ctx, job)
	if err != nil || kind != gryviav1.WorkloadKindJob {
		return nil
	}
	var existing batchv1.Job
	if !apierrors.IsNotFound(r.Get(ctx, types.NamespacedName{Namespace: job.Namespace, Name: job.Name}, &existing)) {
		return nil
	}
	w.RuntimeLimit = nativeBatchRuntime(seconds)
	return nil
}

func nativeExpectedRelease(job *gryviav1.GryviaAIJob, batch *batchv1.Job, now time.Time) time.Time {
	if job.UID == "" || !metav1.IsControlledBy(batch, job) || job.Spec.Suspend ||
		job.Status.Phase != PhaseRunning || !job.DeletionTimestamp.IsZero() ||
		!batch.DeletionTimestamp.IsZero() || (batch.Spec.Suspend != nil && *batch.Spec.Suspend) ||
		batch.Status.StartTime == nil || batch.Status.StartTime.IsZero() ||
		batch.Status.StartTime.Time.After(now) {
		return time.Time{}
	}
	runtime := nativeBatchRuntime(batch.Spec.ActiveDeadlineSeconds)
	if runtime == 0 {
		return time.Time{}
	}
	at := batch.Status.StartTime.Time.Add(runtime)
	if !at.After(now) {
		return time.Time{} // overdue is unknown, never assume released
	}
	return at
}
