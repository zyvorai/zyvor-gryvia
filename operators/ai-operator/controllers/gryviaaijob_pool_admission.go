// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"

	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// checkPoolOvercommit returns a rejection message when a job annotated with gryvia.io/gpu-pool
// would exceed a hard overcommit limit. Soft overcommit only produces a warning (handled by caller).
func (r *GryviaAIJobReconciler) checkPoolOvercommit(ctx context.Context, job *gryviav1.GryviaAIJob) (reject bool, warning string, err error) {
	poolName := job.Annotations[gpuPoolAnnotation]
	if poolName == "" {
		return false, "", nil
	}

	u := &unstructured.Unstructured{}
	u.SetGroupVersionKind(schema.GroupVersionKind{Group: "gryvia.io", Version: "v1alpha1", Kind: "GryviaGpuPool"})
	if err := r.Get(ctx, client.ObjectKey{Name: poolName}, u); err != nil {
		return false, "", err
	}

	overcommit, _, _ := unstructured.NestedString(u.Object, "spec", "overcommit")
	if overcommit == "" || overcommit == "none" {
		return false, "", nil
	}

	effective, _, _ := unstructured.NestedInt64(u.Object, "status", "effectiveCapacity")
	allocated, _, _ := unstructured.NestedInt64(u.Object, "status", "allocatedVGpus")
	// Approximate this job's demand as its total GPUs (placeholder until fractional accounting lands).
	demand := int64(job.Spec.TotalGPUs())
	if effective > 0 && allocated+demand > effective {
		msg := fmt.Sprintf("pool %s effective capacity %d, allocated %d, job needs %d", poolName, effective, allocated, demand)
		if overcommit == "hard" {
			return true, msg, nil
		}
		return false, msg, nil // soft → warning
	}
	return false, "", nil
}
