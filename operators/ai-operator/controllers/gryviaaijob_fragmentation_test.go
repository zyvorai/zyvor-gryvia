// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"testing"

	corev1 "k8s.io/api/core/v1"

	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

func TestFragmentationPlacementAddsSoftAffinityWithoutMutatingUser(t *testing.T) {
	job := newTestAIJob("frag", "default")
	job.Annotations = map[string]string{scheduler.AnnotationPlacementStrategy: scheduler.StrategyFragmentation, scheduler.AnnotationFabricAware: "false"}
	job.Status.NodesAllocated = []string{"node-a", "node-b"}
	job.Spec.Affinity = &corev1.Affinity{NodeAffinity: &corev1.NodeAffinity{
		RequiredDuringSchedulingIgnoredDuringExecution: &corev1.NodeSelector{NodeSelectorTerms: []corev1.NodeSelectorTerm{{MatchExpressions: []corev1.NodeSelectorRequirement{
			{Key: "pool", Operator: corev1.NodeSelectorOpIn, Values: []string{"gpu"}},
		}}}},
	}}
	r := &GryviaAIJobReconciler{}
	aff := r.buildPlacementAffinity(job)
	terms := aff.NodeAffinity.PreferredDuringSchedulingIgnoredDuringExecution
	if len(terms) != 2 || len(terms[0].Preference.MatchFields[0].Values) != 1 ||
		aff.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution == nil {
		t.Fatalf("fragmentation affinity not applied: %+v", aff)
	}
	if len(job.Spec.Affinity.NodeAffinity.PreferredDuringSchedulingIgnoredDuringExecution) != 0 {
		t.Fatal("original user affinity mutated")
	}
}
