// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"math"
	"sort"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const ConditionDRAAllocated = "DRAAllocated"

// syncDRAAllocationStatus reports observed claim allocation, not predicted
// capacity or utilization. Status failures do not change scheduling/admission.
func (r *GryviaAIJobReconciler) syncDRAAllocationStatus(ctx context.Context, job *gryviav1.GryviaAIJob, batch *batchv1.Job) {
	if !scheduler.UsesDRA(job) || isTerminalPhase(job.Status.Phase) || batch.UID == "" {
		return
	}
	unavailable := func(err error) {
		r.updateCondition(job, ConditionDRAAllocated, metav1.ConditionUnknown, "ObservationUnavailable", err.Error())
	}
	var pods corev1.PodList
	if err := r.List(ctx, &pods, client.InNamespace(job.Namespace)); err != nil {
		unavailable(err)
		return
	}
	var claims []unstructured.Unstructured
	for i := range pods.Items {
		pod := &pods.Items[i]
		if !metav1.IsControlledBy(pod, batch) || pod.Status.Phase == corev1.PodSucceeded || pod.Status.Phase == corev1.PodFailed {
			continue
		}
		for _, status := range pod.Status.ResourceClaimStatuses {
			if status.Name != acceleratorClaim || status.ResourceClaimName == nil {
				continue
			}
			var claim unstructured.Unstructured
			claim.SetGroupVersionKind(draGVK("ResourceClaim"))
			if err := r.Get(ctx, types.NamespacedName{Namespace: job.Namespace, Name: *status.ResourceClaimName}, &claim); err != nil {
				if apierrors.IsNotFound(err) {
					continue
				}
				unavailable(err)
				return
			}
			claims = append(claims, claim)
		}
	}
	inv, err := scheduler.BuildDRAInventory(nil, claims)
	if err != nil {
		unavailable(err)
		return
	}
	count, nodes := observedDRADevices(inv, pods.Items, batch, int64(r.getGPUsPerPod(job)))
	expected := int64(r.getGPUsPerPod(job)) * int64(r.getReplicaCount(job))
	if count > math.MaxInt32 || count > expected {
		unavailable(fmt.Errorf("DRA allocation exceeds declared GPU shape"))
		return
	}
	job.Status.GpusAllocated = int32(count)
	job.Status.NodesAllocated = nodes
	if count == expected && expected > 0 {
		r.updateCondition(job, ConditionDRAAllocated, metav1.ConditionTrue, "Allocated", fmt.Sprintf("%d/%d devices allocated by claims", count, expected))
	} else {
		r.updateCondition(job, ConditionDRAAllocated, metav1.ConditionFalse, "WaitingForClaims", fmt.Sprintf("%d/%d devices allocated by claims", count, expected))
	}
}

func observedDRADevices(inv scheduler.DRAInventory, pods []corev1.Pod, batch *batchv1.Job, perPod int64) (int64, []string) {
	seen := map[scheduler.DRADeviceID]bool{}
	nodes := map[string]bool{}
	for i := range pods {
		pod := &pods[i]
		if pod.UID == "" || !metav1.IsControlledBy(pod, batch) || pod.Status.Phase == corev1.PodSucceeded || pod.Status.Phase == corev1.PodFailed {
			continue
		}
		var count int64
		for _, status := range pod.Status.ResourceClaimStatuses {
			if status.Name != acceleratorClaim || status.ResourceClaimName == nil {
				continue
			}
			claim, ok := inv.Claims[types.NamespacedName{Namespace: pod.Namespace, Name: *status.ResourceClaimName}]
			if !ok || claim.Owner != pod.UID {
				continue
			}
			for _, id := range claim.Devices {
				if count < perPod && !seen[id] {
					seen[id] = true
					count++
				}
			}
		}
		if count > 0 && pod.Spec.NodeName != "" {
			nodes[pod.Spec.NodeName] = true
		}
	}
	out := make([]string, 0, len(nodes))
	for node := range nodes {
		out = append(out, node)
	}
	sort.Strings(out)
	return int64(len(seen)), out
}
