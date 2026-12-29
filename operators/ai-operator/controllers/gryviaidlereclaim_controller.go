// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"time"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

const (
	// AnnotationIdleReclaim set to "false" on a job exempts it from idle-GPU reclaim.
	AnnotationIdleReclaim = "gryvia.io/idle-reclaim"
	// AnnotationIdleSince records when the job's GPUs were first seen idle. It is stored on the job
	// so the idle window survives an operator restart.
	AnnotationIdleSince = "gryvia.io/idle-since"
	// AnnotationIdleSeen is the latest idle observation; a long gap restarts the window.
	AnnotationIdleSeen = "gryvia.io/idle-seen"
	// AnnotationIdleWarnedAt records when the job was warned; the grace period counts from it.
	AnnotationIdleWarnedAt = "gryvia.io/idle-warned-at"
	// AnnotationIdleSuspendedAt marks a suspension made by idle reclaim (not by a user).
	AnnotationIdleSuspendedAt = "gryvia.io/idle-suspended-at"
	// AnnotationIdleKeepUntil (RFC3339) is the "keep running" request: no idle action before then.
	// The API gateway sets it, together with AnnotationIdleKeptBy.
	AnnotationIdleKeepUntil = "gryvia.io/idle-keep-until"
	// AnnotationIdleKeptBy names who asked to keep the job running.
	AnnotationIdleKeptBy = "gryvia.io/idle-kept-by"

	// ConditionIdleGPU is True while a running job has been warned or suspended for idle GPUs, and
	// Unknown when its GPU activity cannot be measured.
	ConditionIdleGPU = "IdleGPU"

	// Actions in status.idleHistory.
	IdleActionWarned    = "Warned"
	IdleActionSuspended = "Suspended"
	IdleActionResumed   = "Resumed"
	IdleActionKept      = "Kept"
	IdleActionRecovered = "Recovered"
	IdleActionCancelled = "Cancelled"

	maxIdleHistory      = 20
	idleRecheckInterval = time.Minute
)

// GryviaIdleReclaimReconciler warns about running jobs that hold GPUs without using them. After
// Window of measured idleness it sets the IdleGPU condition, records a warning and emits an event.
// With Suspend it sets spec.suspend once the job has stayed idle for Grace after that warning,
// which releases its GPUs; resume by clearing spec.suspend. A "keep running" request holds it off.
//
// A job whose activity cannot be measured is never judged idle.
type GryviaIdleReclaimReconciler struct {
	client.Client
	Scheme   *runtime.Scheme
	Recorder EventRecorder

	// Activity measures GPU use; nil reads status.metrics.
	Activity GPUActivitySource
	// Threshold is the utilization percentage below which a job counts as idle.
	Threshold float64
	// Window is how long a job must stay below Threshold before it is warned.
	Window time.Duration
	// Grace is how long after the warning a job must stay idle before it is suspended.
	Grace time.Duration
	// Suspend makes the reconciler suspend a warned job instead of only reporting it.
	Suspend bool

	// Now is overridable for tests.
	Now func() time.Time
}

//+kubebuilder:rbac:groups=gryvia.io,resources=gryviaaijobs,verbs=get;list;watch;update;patch
//+kubebuilder:rbac:groups=gryvia.io,resources=gryviaaijobs/status,verbs=get;update;patch

func (r *GryviaIdleReclaimReconciler) now() time.Time {
	if r.Now != nil {
		return r.Now()
	}
	return time.Now()
}

// Reconcile implements reconcile.Reconciler.
func (r *GryviaIdleReclaimReconciler) Reconcile(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	job := &gryviav1.GryviaAIJob{}
	if err := r.Get(ctx, req.NamespacedName, job); err != nil {
		return ctrl.Result{}, client.IgnoreNotFound(err)
	}
	again := ctrl.Result{RequeueAfter: idleRecheckInterval}
	noGPUs := job.Spec.GPUs == 0 && (job.Spec.Distributed == nil || job.Spec.Distributed.GpusPerNode == 0)
	if job.Status.Phase != PhaseRunning || job.Annotations[AnnotationIdleReclaim] == "false" || noGPUs {
		return ctrl.Result{}, r.clear(ctx, job)
	}
	now := r.now()

	suspendedAt := job.Annotations[AnnotationIdleSuspendedAt]
	if job.Spec.Suspend {
		// Nothing to measure. The status write may have failed when the job was suspended.
		if at, err := time.Parse(time.RFC3339, suspendedAt); err == nil {
			return ctrl.Result{}, r.recordSuspended(ctx, job, at)
		}
		return ctrl.Result{}, nil // suspended by someone else
	}
	if suspendedAt != "" {
		addIdleEvent(job, IdleActionResumed, "Resumed after an idle suspension", "", now)
		if err := r.Status().Update(ctx, job); err != nil {
			return ctrl.Result{}, err
		}
		return again, r.clear(ctx, job)
	}

	if until, ok := keepUntil(job, now); ok {
		if recordKept(job, until, now) {
			if err := r.Status().Update(ctx, job); err != nil {
				return ctrl.Result{}, err
			}
		}
		return ctrl.Result{RequeueAfter: minDuration(idleRecheckInterval, until.Sub(now)+time.Second)}, r.clear(ctx, job)
	}

	source := r.Activity
	if source == nil {
		source = StatusActivity{}
	}
	percent, ok, why := source.JobActivity(ctx, job, now)
	if !ok {
		if err := patchAnnotations(ctx, r.Client, job, clearedIdleClock()); err != nil {
			return ctrl.Result{}, err
		}
		return again, r.setCondition(ctx, job, metav1.ConditionUnknown, "NoGPUTelemetry", "Not judging idleness: "+why)
	}
	if percent >= r.Threshold {
		if job.Annotations[AnnotationIdleWarnedAt] != "" {
			addIdleEvent(job, IdleActionRecovered, fmt.Sprintf("GPUs busy again (%.0f%%)", percent), "", now)
			if err := r.Status().Update(ctx, job); err != nil {
				return ctrl.Result{}, err
			}
		}
		return again, r.clear(ctx, job)
	}

	since, set := idleClock(job.Annotations, AnnotationIdleSince, AnnotationIdleSeen, now)
	if since.Equal(now) {
		if set == nil {
			set = map[string]string{}
		}
		set[AnnotationIdleWarnedAt] = "" // a new idle stretch earns a new warning
	}
	if err := patchAnnotations(ctx, r.Client, job, set); err != nil {
		return ctrl.Result{}, err
	}
	if idleFor := now.Sub(since); idleFor < r.Window {
		if apimeta.FindStatusCondition(job.Status.Conditions, ConditionIdleGPU) != nil {
			apimeta.RemoveStatusCondition(&job.Status.Conditions, ConditionIdleGPU)
			if err := r.Status().Update(ctx, job); err != nil {
				return ctrl.Result{}, err
			}
		}
		return ctrl.Result{RequeueAfter: minDuration(idleRecheckInterval, r.Window-idleFor)}, nil
	}

	idle := fmt.Sprintf("GPU utilization %.0f%% has been below %.0f%% since %s", percent, r.Threshold, since.UTC().Format(time.RFC3339))
	warnedAt, warnErr := time.Parse(time.RFC3339, job.Annotations[AnnotationIdleWarnedAt])
	if warnErr != nil {
		return again, r.warn(ctx, job, idle, now)
	}
	if !r.Suspend || now.Sub(warnedAt) < r.Grace {
		return again, nil
	}
	if ok, err := r.suspendable(ctx, job); err != nil || !ok {
		return again, err
	}

	// Optimistic lock: a "keep running" request that arrived meanwhile must win.
	patch := client.MergeFromWithOptions(job.DeepCopy(), client.MergeFromWithOptimisticLock{})
	job.Spec.Suspend = true
	job.Annotations[AnnotationIdleSuspendedAt] = now.UTC().Format(time.RFC3339)
	if err := r.Patch(ctx, job, patch); err != nil {
		return ctrl.Result{}, err
	}
	if r.Recorder != nil {
		r.Recorder.Event(job, corev1.EventTypeWarning, "IdleGPUSuspended", "suspended to release idle GPUs: "+idle)
	}
	return again, r.recordSuspended(ctx, job, now)
}

// warn records the warning that starts the grace period. Status goes first: if the annotation patch
// fails the job is warned again, never suspended unwarned.
func (r *GryviaIdleReclaimReconciler) warn(ctx context.Context, job *gryviav1.GryviaAIJob, idle string, now time.Time) error {
	msg := idle
	if r.Suspend {
		ok, err := r.suspendable(ctx, job)
		if err != nil {
			return err
		}
		if ok {
			msg += fmt.Sprintf("; the job is suspended at %s if it stays idle. Use \"keep running\" to prevent this",
				now.Add(r.Grace).UTC().Format(time.RFC3339))
		} else {
			msg += "; this job cannot be suspended (Kueue-managed or not a batch Job), so nothing is done"
		}
	}
	apimeta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{
		Type: ConditionIdleGPU, Status: metav1.ConditionTrue, Reason: "IdleWarning", Message: msg,
		ObservedGeneration: job.Generation,
	})
	addIdleEvent(job, IdleActionWarned, msg, "", now)
	if err := r.Status().Update(ctx, job); err != nil {
		return err
	}
	if r.Recorder != nil {
		r.Recorder.Event(job, corev1.EventTypeWarning, "IdleGPU", msg)
	}
	return patchAnnotations(ctx, r.Client, job, map[string]string{AnnotationIdleWarnedAt: now.UTC().Format(time.RFC3339)})
}

// suspendable reports whether spec.suspend releases the job's GPUs: only a batch Job that Kueue does
// not manage follows it.
func (r *GryviaIdleReclaimReconciler) suspendable(ctx context.Context, job *gryviav1.GryviaAIJob) (bool, error) {
	bj := &batchv1.Job{}
	if err := r.Get(ctx, client.ObjectKeyFromObject(job), bj); err != nil {
		return false, client.IgnoreNotFound(err)
	}
	return metav1.IsControlledBy(bj, job) && bj.Labels[LabelKueueQueue] == "", nil
}

// recordSuspended writes the suspension to the condition and history, once.
func (r *GryviaIdleReclaimReconciler) recordSuspended(ctx context.Context, job *gryviav1.GryviaAIJob, at time.Time) error {
	if c := apimeta.FindStatusCondition(job.Status.Conditions, ConditionIdleGPU); c != nil && c.Reason == "Suspended" {
		return nil
	}
	msg := "Suspended to release idle GPUs. \"Keep running\" or clearing spec.suspend resumes it"
	apimeta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{
		Type: ConditionIdleGPU, Status: metav1.ConditionTrue, Reason: "Suspended", Message: msg,
		ObservedGeneration: job.Generation,
	})
	addIdleEvent(job, IdleActionSuspended, msg, "", at)
	return r.Status().Update(ctx, job)
}

// setCondition writes IdleGPU when its status, reason or message changes.
func (r *GryviaIdleReclaimReconciler) setCondition(ctx context.Context, job *gryviav1.GryviaAIJob, status metav1.ConditionStatus, reason, msg string) error {
	if !apimeta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{
		Type: ConditionIdleGPU, Status: status, Reason: reason, Message: msg, ObservedGeneration: job.Generation,
	}) {
		return nil
	}
	return r.Status().Update(ctx, job)
}

func clearedIdleClock() map[string]string {
	return map[string]string{AnnotationIdleSince: "", AnnotationIdleSeen: "", AnnotationIdleWarnedAt: ""}
}

// clear drops the idle bookkeeping once a job is busy again, finished, kept or exempt. The history stays.
func (r *GryviaIdleReclaimReconciler) clear(ctx context.Context, job *gryviav1.GryviaAIJob) error {
	set := clearedIdleClock()
	if !job.Spec.Suspend {
		set[AnnotationIdleSuspendedAt] = ""
	}
	if err := patchAnnotations(ctx, r.Client, job, set); err != nil {
		return err
	}
	if apimeta.FindStatusCondition(job.Status.Conditions, ConditionIdleGPU) != nil {
		apimeta.RemoveStatusCondition(&job.Status.Conditions, ConditionIdleGPU)
		return r.Status().Update(ctx, job)
	}
	return nil
}

// SetupWithManager sets up the controller with the Manager.
func (r *GryviaIdleReclaimReconciler) SetupWithManager(mgr ctrl.Manager) error {
	return ctrl.NewControllerManagedBy(mgr).
		Named("gryvia-idle-reclaim").
		For(&gryviav1.GryviaAIJob{}).
		Complete(r)
}

// keepUntil returns the end of an active "keep running" request.
func keepUntil(job *gryviav1.GryviaAIJob, now time.Time) (time.Time, bool) {
	t, err := time.Parse(time.RFC3339, job.Annotations[AnnotationIdleKeepUntil])
	return t, err == nil && t.After(now)
}

// recordKept adds the "keep running" request to the history unless it is there already.
func recordKept(job *gryviav1.GryviaAIJob, until, now time.Time) bool {
	msg := "Kept running until " + until.UTC().Format(time.RFC3339)
	for _, e := range job.Status.IdleHistory {
		if e.Action == IdleActionKept && e.Message == msg {
			return false
		}
	}
	addIdleEvent(job, IdleActionKept, msg, job.Annotations[AnnotationIdleKeptBy], now)
	return true
}

// addIdleEvent appends to status.idleHistory, keeping the newest entries.
func addIdleEvent(job *gryviav1.GryviaAIJob, action, msg, by string, at time.Time) {
	h := append(job.Status.IdleHistory, gryviav1.IdleEvent{Time: metav1.NewTime(at), Action: action, Message: msg, By: by})
	if len(h) > maxIdleHistory {
		h = h[len(h)-maxIdleHistory:]
	}
	job.Status.IdleHistory = h
}
