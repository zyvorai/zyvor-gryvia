// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"strconv"
	"strings"
	"time"

	appsv1 "k8s.io/api/apps/v1"
	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const (
	ConditionNativePreemptionDraining = "NativePreemptionDraining"
	cmPreemptionBaseline              = "preemptionBaselineStep"
	preemptionCheckpointMaxAge        = 5 * time.Minute
)

func guardedPreemptionEligible(job *gryviav1.GryviaAIJob) bool {
	cp := job.Status.Checkpoint
	return job.UID != "" && job.Status.Phase == PhaseRunning && job.DeletionTimestamp.IsZero() &&
		job.Annotations[AnnotationCancel] != "true" && job.Annotations[AnnotationNativePreemptible] == "true" &&
		cp != nil && cp.Guard != "" && cp.StatusConfigMap == checkpointStatusName(job)
}

// nativeVictim reads the current object and verifies the planned allocation has
// not changed. The eventual status mutation also has a resource-version check.
func (r *GryviaAIJobReconciler) nativeVictim(ctx context.Context, v scheduler.PreemptionVictim, by *gryviav1.GryviaAIJob) (*gryviav1.GryviaAIJob, error) {
	ns, name, ok := strings.Cut(v.WorkloadID, "/")
	if !ok || ns == "" || name == "" {
		return nil, fmt.Errorf("invalid native preemption victim %q", v.WorkloadID)
	}
	var victim gryviav1.GryviaAIJob
	if err := r.Get(ctx, types.NamespacedName{Namespace: ns, Name: name}, &victim); err != nil {
		return nil, err
	}
	a, active, err := NativeAllocationFromAIJob(&victim)
	if err != nil {
		return nil, err
	}
	if !active || !a.Preemptible || a.Queue != v.Queue || a.GPU != v.GPU ||
		scheduler.NativeDeviceKey(a.DeviceResource) != scheduler.NativeDeviceKey(v.DeviceResource) ||
		scheduler.NativeDeviceKey(a.DeviceResource) != string(scheduler.AcceleratorResource(by)) || a.Priority != v.Priority || a.Priority >= by.Spec.Priority || !victim.DeletionTimestamp.IsZero() ||
		victim.Annotations[AnnotationCancel] == "true" {
		return nil, fmt.Errorf("native preemption victim %s changed; replan", v.WorkloadID)
	}
	return &victim, nil
}

// preemptionCheckpoint requests a new durable commit through the existing
// checkpoint status protocol. Only a fresh, advanced trainer-reported step for
// this requester can unlock preemption. Never overwrite another open request,
// including a resize request. Reports are not independent storage attestation.
func (r *GryviaAIJobReconciler) preemptionCheckpoint(ctx context.Context, victim, by *gryviav1.GryviaAIJob, now time.Time, request bool) (bool, error) {
	if !guardedPreemptionEligible(victim) || by.UID == "" || victim.UID == by.UID {
		return false, nil
	}
	var cm corev1.ConfigMap
	if err := r.Get(ctx, types.NamespacedName{Namespace: victim.Namespace, Name: victim.Status.Checkpoint.StatusConfigMap}, &cm); err != nil {
		return false, client.IgnoreNotFound(err)
	}
	if !metav1.IsControlledBy(&cm, victim) {
		return false, nil
	}
	reason := fmt.Sprintf("native preemption %s:%d -> %s", by.UID, by.Generation, victim.UID)
	asked, aerr := time.Parse(time.RFC3339, cm.Data[cmRequestedAt])
	committed, cerr := time.Parse(time.RFC3339, cm.Data[cmCommittedAt])
	step, serr := strconv.ParseInt(cm.Data[cmCommittedStep], 10, 64)
	baseline, berr := strconv.ParseInt(cm.Data[cmPreemptionBaseline], 10, 64)
	if cm.Data[cmRequestReason] == reason && aerr == nil && berr == nil {
		if cerr == nil && serr == nil && step >= 0 && step > baseline && committed.After(asked) &&
			!committed.After(now) && now.Sub(committed) <= preemptionCheckpointMaxAge {
			return true, nil
		}
		// Wait for the trainer to report a strictly newer commit. An answered
		// but expired request can be refreshed; no deadline forces eviction.
		if cerr != nil || !committed.After(asked) || now.Sub(committed) <= preemptionCheckpointMaxAge {
			return false, nil
		}
	}
	if !request || (aerr == nil && (cerr != nil || !committed.After(asked))) {
		return false, nil
	}
	if cm.Data == nil {
		cm.Data = map[string]string{}
	}
	if serr != nil || step < 0 {
		step = -1
	}
	cm.Data[cmRequestedAt] = now.UTC().Format(time.RFC3339)
	cm.Data[cmRequestReason] = reason
	cm.Data[cmPreemptionBaseline] = strconv.FormatInt(step, 10)
	if err := r.Update(ctx, &cm); err != nil {
		return false, err
	}
	return false, nil
}

// prepareNativePreemption checks every victim before staging any eviction.
// A multi-victim plan may request several checkpoints, but marks no workload
// preempted until all current reports are ready.
func (r *GryviaAIJobReconciler) prepareNativePreemption(ctx context.Context, victims []scheduler.PreemptionVictim, by *gryviav1.GryviaAIJob) (bool, error) {
	now := time.Now()
	allReady := true
	for _, v := range victims {
		victim, err := r.nativeVictim(ctx, v, by)
		if err != nil {
			return false, err
		}
		ready, err := r.preemptionCheckpoint(ctx, victim, by, now, true)
		if err != nil {
			return false, err
		}
		allReady = allReady && ready
	}
	return allReady, nil
}

// nativePreemptionDrained waits for the owned workload objects to disappear
// and all labeled nonterminal pods (including Terminating pods) to disappear.
// Background deletion alone is not proof that device capacity has returned.
func (r *GryviaAIJobReconciler) nativePreemptionDrained(ctx context.Context, job *gryviav1.GryviaAIJob) (bool, error) {
	objects := []client.Object{
		&batchv1.Job{ObjectMeta: metav1.ObjectMeta{Name: job.Name, Namespace: job.Namespace}},
		&appsv1.StatefulSet{ObjectMeta: metav1.ObjectMeta{Name: r.getStatefulSetName(job), Namespace: job.Namespace}},
	}
	for _, obj := range objects {
		err := r.Get(ctx, client.ObjectKeyFromObject(obj), obj)
		if err == nil && metav1.IsControlledBy(obj, job) {
			return false, nil
		}
		if err != nil && !apierrors.IsNotFound(err) {
			return false, err
		}
	}
	var pods corev1.PodList
	if err := r.List(ctx, &pods, client.InNamespace(job.Namespace), client.MatchingLabels{"gryvia.io/job": job.Name}); err != nil {
		return false, err
	}
	for _, pod := range pods.Items {
		if pod.Status.Phase != corev1.PodSucceeded && pod.Status.Phase != corev1.PodFailed {
			return false, nil
		}
	}
	return true, nil
}
