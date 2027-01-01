// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const acceleratorClaim = "gryvia-gpu"

func (r *GryviaAIJobReconciler) validateAcceleratorBackend(job *gryviav1.GryviaAIJob) error {
	if scheduler.UsesDRA(job) {
		if r.NativeQueueScheduler && (job.Spec.Suspend || job.Annotations["gryvia.io/reservation"] != "" || job.Labels["gryvia.io/reservation"] != "" ||
			(job.Spec.Affinity != nil && job.Spec.Affinity.NodeAffinity != nil && job.Spec.Affinity.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution != nil)) {
			return fmt.Errorf("native DRA does not support suspend, named reservations or required node affinity")
		}
		_, _, elastic := job.Spec.Distributed.ElasticBounds()
		if r.KueueIntegration || r.KueueStrictAdmission || r.KAIScheduler || r.VolcanoScheduler ||
			r.PreflightEnforce || elastic || job.Labels[LabelKueueQueue] != "" ||
			job.Annotations[scheduler.AnnotationPinPlacement] == "true" || job.Annotations[scheduler.AnnotationRequiredTopology] != "" {
			return fmt.Errorf("DRA requires built-in Kubernetes placement without external queue, enforced preflight, elastic or pinned/required-topology placement")
		}
	}
	if job.Annotations[scheduler.AnnotationAcceleratorResource] != "" && (r.KAIScheduler || r.VolcanoScheduler) {
		return fmt.Errorf("explicit accelerator resources currently support built-in, native or Kueue placement only")
	}
	return nil
}

// An administrator provisions the namespaced template and DeviceClass. Verify
// its declared shape before creating a workload; the kube-scheduler and driver
// own ResourceClaims, allocation and cleanup. No controller-side creation or
// guessed ResourceSlice capacity is involved.
func (r *GryviaAIJobReconciler) checkAcceleratorClaimTemplate(ctx context.Context, job *gryviav1.GryviaAIJob) error {
	if !scheduler.UsesDRA(job) {
		return nil
	}
	var template unstructured.Unstructured
	template.SetGroupVersionKind(schema.GroupVersionKind{Group: "resource.k8s.io", Version: "v1", Kind: "ResourceClaimTemplate"})
	if err := r.Get(ctx, types.NamespacedName{Namespace: job.Namespace, Name: job.Annotations[scheduler.AnnotationDRAClaimTemplate]}, &template); err != nil {
		return fmt.Errorf("read DRA claim template: %w", err)
	}
	if err := validateAcceleratorClaimTemplate(&template, int64(r.getGPUsPerPod(job))); err != nil {
		return err
	}
	if r.NativeQueueScheduler {
		e, _, err := r.nativeEngine(ctx)
		if err != nil {
			return err
		}
		pool, err := r.nativeDRAPool(ctx, job, e)
		if err != nil {
			return err
		}
		condition := meta.FindStatusCondition(job.Status.Conditions, ConditionNativeDRAPool)
		if !meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeAdmitted) || condition == nil || condition.Status != metav1.ConditionTrue || condition.Message != pool {
			return fmt.Errorf("DRA workload has no matching native queue reservation")
		}
	}
	return nil
}

func validateAcceleratorClaimTemplate(template *unstructured.Unstructured, count int64) error {
	requests, found, err := unstructured.NestedSlice(template.Object, "spec", "spec", "devices", "requests")
	if err != nil || !found || len(requests) != 1 {
		return fmt.Errorf("DRA template must declare exactly one device request")
	}
	request, ok := requests[0].(map[string]interface{})
	if !ok {
		return fmt.Errorf("invalid DRA device request")
	}
	exactly, found, err := unstructured.NestedMap(request, "exactly")
	if err != nil || !found || len(exactly) == 0 || request["firstAvailable"] != nil {
		return fmt.Errorf("DRA requires an exact device request, not alternatives")
	}
	class, ok := exactly["deviceClassName"].(string)
	if !ok || class == "" {
		return fmt.Errorf("DRA requires a device class")
	}
	if mode, present := exactly["allocationMode"]; present && mode != "ExactCount" && mode != "" {
		return fmt.Errorf("DRA requires ExactCount allocation")
	}
	n, found, err := unstructured.NestedInt64(exactly, "count")
	if !found {
		n = 1 // Kubernetes default for ExactCount
	}
	if err != nil || count <= 0 || n != count {
		return fmt.Errorf("DRA template count must match the %d declared GPUs per pod", count)
	}
	return nil
}

func attachAcceleratorClaim(job *gryviav1.GryviaAIJob, spec *corev1.PodSpec) {
	template := job.Annotations[scheduler.AnnotationDRAClaimTemplate]
	spec.ResourceClaims = append(spec.ResourceClaims, corev1.PodResourceClaim{
		Name: acceleratorClaim, ResourceClaimTemplateName: &template,
	})
	spec.Containers[0].Resources.Claims = append(spec.Containers[0].Resources.Claims, corev1.ResourceClaim{Name: acceleratorClaim})
}
