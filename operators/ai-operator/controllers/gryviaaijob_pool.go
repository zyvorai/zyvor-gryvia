// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"sigs.k8s.io/controller-runtime/pkg/client"
)

const gpuPoolAnnotation = "gryvia.io/gpu-pool"

// applyGpuPoolSelector adds a node affinity (or nodeSelector label) so the job lands only on nodes that belong to the named GryviaGpuPool.
// The pool reconciler labels matched nodes with gryvia.io/pool=<pool-name>.
// This is a soft integration: if the annotation is absent, placement is unchanged.
func applyGpuPoolSelector(pod *corev1.Pod, poolName string) {
	if poolName == "" || pod == nil {
		return
	}
	if pod.Spec.NodeSelector == nil {
		pod.Spec.NodeSelector = map[string]string{}
	}
	pod.Spec.NodeSelector["gryvia.io/pool"] = poolName
}

// poolAllowed returns true when the tenant is allowed by the pool (or the pool does not restrict tenants).
func (r *GryviaAIJobReconciler) poolAllowed(ctx context.Context, poolName, tenant string) (bool, error) {
	if poolName == "" {
		return true, nil
	}
	u := &unstructured.Unstructured{}
	u.SetGroupVersionKind(schema.GroupVersionKind{Group: "gryvia.io", Version: "v1alpha1", Kind: "GryviaGpuPool"})
	if err := r.Get(ctx, client.ObjectKey{Name: poolName}, u); err != nil {
		return false, err
	}
	allowed, found, err := unstructured.NestedStringSlice(u.Object, "spec", "allowedTenants")
	if err != nil || !found || len(allowed) == 0 {
		return true, nil
	}
	for _, a := range allowed {
		if a == "*" || a == tenant {
			return true, nil
		}
	}
	return false, nil
}
