// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"testing"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	ctrl "sigs.k8s.io/controller-runtime"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// status.gpusAllocated is the job's total, not the GPUs of one pod.
func TestGpusAllocatedIsTheJobTotal(t *testing.T) {
	job := newTestAIJob("dist", "default")
	job.Spec.GPUs = 4
	job.Spec.Distributed = &gryviav1.DistributedConfig{Enabled: true, Framework: "pytorch", Nodes: 2, GpusPerNode: 4}
	job.Status.Phase = PhasePending
	var nodes []*corev1.Node
	for _, name := range []string{"n1", "n2"} {
		nodes = append(nodes, &corev1.Node{ObjectMeta: metav1.ObjectMeta{Name: name, Labels: map[string]string{"gryvia.io/gpu": "H100"}}, Status: corev1.NodeStatus{
			Conditions:  []corev1.NodeCondition{{Type: corev1.NodeReady, Status: corev1.ConditionTrue}},
			Allocatable: corev1.ResourceList{gpuResource: resource.MustParse("4")}}})
	}
	r, c := newAIJobReconciler(job, nodes[0], nodes[1])
	req := ctrl.Request{NamespacedName: types.NamespacedName{Name: "dist", Namespace: "default"}}
	current := &gryviav1.GryviaAIJob{}
	for i := 0; i < 4 && len(current.Status.NodesAllocated) == 0; i++ {
		if _, err := r.Reconcile(context.Background(), req); err != nil {
			t.Fatal(err)
		}
		if err := c.Get(context.Background(), req.NamespacedName, current); err != nil {
			t.Fatal(err)
		}
	}
	if len(current.Status.NodesAllocated) != 2 || current.Status.GpusAllocated != 8 {
		t.Fatalf("nodes=%v gpusAllocated=%d, want 2 nodes and 8 GPUs", current.Status.NodesAllocated, current.Status.GpusAllocated)
	}
}
