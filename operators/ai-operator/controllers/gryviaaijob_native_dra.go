// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"strings"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const (
	ConditionNativeDRAPool = "NativeDRAPool"
	draPoolPrefix          = "dra:"
)

func draGVK(kind string) schema.GroupVersionKind {
	return schema.GroupVersionKind{Group: "resource.k8s.io", Version: "v1", Kind: kind}
}

func (r *GryviaAIJobReconciler) nativeDRAPool(ctx context.Context, job *gryviav1.GryviaAIJob, e *scheduler.NativeQueueEngine) (string, error) {
	if len(e.DRADrivers) == 0 {
		return "", fmt.Errorf("native DRA requires a configured draDrivers allowlist")
	}
	var template unstructured.Unstructured
	template.SetGroupVersionKind(draGVK("ResourceClaimTemplate"))
	if err := r.Get(ctx, types.NamespacedName{Namespace: job.Namespace, Name: job.Annotations[scheduler.AnnotationDRAClaimTemplate]}, &template); err != nil {
		return "", fmt.Errorf("read native DRA template: %w", err)
	}
	className, err := nativeDRAClassName(&template, int64(r.getGPUsPerPod(job)))
	if err != nil {
		return "", err
	}
	var class unstructured.Unstructured
	class.SetGroupVersionKind(draGVK("DeviceClass"))
	if err := r.Get(ctx, types.NamespacedName{Name: className}, &class); err != nil {
		return "", fmt.Errorf("read DeviceClass: %w", err)
	}
	driver, err := scheduler.DRAClassDriver(&class)
	if err != nil {
		return "", err
	}
	if !e.DRADrivers[driver] {
		return "", fmt.Errorf("DRA driver %s is not enabled for native queues", driver)
	}
	return draPoolPrefix + driver, nil
}

// More restrictive than the delegated DRA backend: no selectors, constraints,
// sharing or admin access that the native count-only planner cannot evaluate.
func nativeDRAClassName(template *unstructured.Unstructured, count int64) (string, error) {
	if err := validateAcceleratorClaimTemplate(template, count); err != nil {
		return "", err
	}
	requests, _, _ := unstructured.NestedSlice(template.Object, "spec", "spec", "devices", "requests")
	request := requests[0].(map[string]interface{})
	exact, _, _ := unstructured.NestedMap(request, "exactly")
	for field, value := range exact {
		switch field {
		case "deviceClassName", "allocationMode", "count":
		case "adminAccess":
			if value != false {
				return "", fmt.Errorf("native DRA does not support admin access")
			}
		case "selectors", "tolerations":
			if values, ok := value.([]interface{}); !ok || len(values) != 0 {
				return "", fmt.Errorf("native DRA does not support %s", field)
			}
		default:
			return "", fmt.Errorf("native DRA cannot estimate request field %s", field)
		}
	}
	if constraints, _, err := unstructured.NestedSlice(template.Object, "spec", "spec", "devices", "constraints"); err != nil || len(constraints) != 0 {
		return "", fmt.Errorf("native DRA does not support claim constraints")
	}
	return exact["deviceClassName"].(string), nil
}

func (r *GryviaAIJobReconciler) loadDRAInventory(ctx context.Context) (scheduler.DRAInventory, error) {
	var slices, claims unstructured.UnstructuredList
	slices.SetGroupVersionKind(draGVK("ResourceSliceList"))
	claims.SetGroupVersionKind(draGVK("ResourceClaimList"))
	if err := r.List(ctx, &slices); err != nil {
		return scheduler.DRAInventory{}, fmt.Errorf("list ResourceSlices: %w", err)
	}
	if err := r.List(ctx, &claims); err != nil {
		return scheduler.DRAInventory{}, fmt.Errorf("list ResourceClaims: %w", err)
	}
	return scheduler.BuildDRAInventory(slices.Items, claims.Items)
}

// A persisted pool identity prevents a running reservation from being moved by
// a DeviceClass edit. Legacy delegated jobs need a fresh, resolvable class.
func (r *GryviaAIJobReconciler) activeDRAPool(ctx context.Context, job *gryviav1.GryviaAIJob, e *scheduler.NativeQueueEngine) (string, error) {
	if c := meta.FindStatusCondition(job.Status.Conditions, ConditionNativeDRAPool); c != nil && c.Status == metav1.ConditionTrue && strings.HasPrefix(c.Message, draPoolPrefix) {
		return c.Message, nil
	}
	return r.nativeDRAPool(ctx, job, e)
}

// Credits are strictly bounded by allocated, known devices owned by nonterminal
// pods of the job's controlled batch Job. Unknown ownership is not credited.
// Inventory already excludes every allocated claim, so credits avoid counting
// confirmed native reservations twice while unallocated demand remains held.
func (r *GryviaAIJobReconciler) draCredits(ctx context.Context, inv scheduler.DRAInventory, nodes []corev1.Node, jobs []gryviav1.GryviaAIJob, allocs []scheduler.NativeAllocation) map[string]int64 {
	byID := map[string]scheduler.NativeAllocation{}
	for _, a := range allocs {
		if strings.HasPrefix(a.DeviceResource, draPoolPrefix) {
			byID[a.WorkloadID] = a
		}
	}
	if len(byID) == 0 {
		return nil
	}
	batches := map[types.UID]scheduler.NativeAllocation{}
	for i := range jobs {
		j := &jobs[i]
		a, ok := byID[j.Namespace+"/"+j.Name]
		if !ok {
			continue
		}
		var batch batchv1.Job
		if err := r.Get(ctx, types.NamespacedName{Namespace: j.Namespace, Name: j.Name}, &batch); err == nil && batch.UID != "" && j.UID != "" && metav1.IsControlledBy(&batch, j) {
			batches[batch.UID] = a
		}
	}
	var pods corev1.PodList
	if err := r.List(ctx, &pods); err != nil {
		return nil // no credit is conservative
	}
	ready := map[string]bool{}
	for _, node := range nodes {
		// Ignore taints here because the credit replaces an existing allocation,
		// and the aggregate includes every ready, schedulable node.
		if !node.Spec.Unschedulable {
			for _, cond := range node.Status.Conditions {
				if cond.Type == corev1.NodeReady && cond.Status == corev1.ConditionTrue {
					ready[node.Name] = true
				}
			}
		}
	}
	return ownedDRACredits(inv, pods.Items, batches, ready)
}

func ownedDRACredits(inv scheduler.DRAInventory, pods []corev1.Pod, batches map[types.UID]scheduler.NativeAllocation, ready map[string]bool) map[string]int64 {
	out := map[string]int64{}
	credited := map[scheduler.DRADeviceID]bool{}
	used := map[string]int64{}
	for i := range pods {
		pod := &pods[i]
		if pod.UID == "" || pod.Status.Phase == corev1.PodSucceeded || pod.Status.Phase == corev1.PodFailed {
			continue
		}
		owner := metav1.GetControllerOf(pod)
		if owner == nil || owner.Kind != "Job" {
			continue
		}
		a, ok := batches[owner.UID]
		if !ok {
			continue
		}
		for _, status := range pod.Status.ResourceClaimStatuses {
			if status.Name != acceleratorClaim || status.ResourceClaimName == nil {
				continue
			}
			claim, ok := inv.Claims[types.NamespacedName{Namespace: pod.Namespace, Name: *status.ResourceClaimName}]
			if !ok || claim.Owner != pod.UID {
				continue
			}
			for _, id := range claim.Devices {
				if draPoolPrefix+id.Driver != a.DeviceResource || !inv.Allocated[id] || credited[id] ||
					!ready[inv.Devices[id]] || used[a.WorkloadID] >= a.GPU/scheduler.MilliGPU {
					continue
				}
				credited[id] = true
				used[a.WorkloadID]++
				out[a.DeviceResource] += scheduler.MilliGPU
			}
		}
	}
	return out
}
