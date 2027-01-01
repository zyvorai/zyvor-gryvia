// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"context"
	"testing"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestRequiredTopologyDoesNotFallBack(t *testing.T) {
	c := topoClient(topoNode("a", "b1", "r1"), topoNode("b", "b2", "r1"))
	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Annotations: map[string]string{AnnotationRequiredTopology: "ib-block"}},
		Spec:       gryviav1.GryviaAIJobSpec{GPUs: 8, Distributed: &gryviav1.DistributedConfig{Enabled: true, Nodes: 2, GpusPerNode: 8}},
	}
	if _, err := FindOptimalNodes(context.Background(), c, job); err == nil {
		t.Fatal("strict IB block silently fell back to rack")
	}
	job.Annotations[AnnotationRequiredTopology] = "rack"
	nodes, err := FindOptimalNodes(context.Background(), c, job)
	if err != nil || len(nodes) != 2 {
		t.Fatalf("strict rack: %v %v", nodes, err)
	}
	if got, err := SharedTopologyAt(context.Background(), c, nodes, LabelRack); err != nil || got != LabelRack+"=r1" {
		t.Fatalf("exact rack selection: %q %v", got, err)
	}
}

func TestRequiredTopologyRejectsElasticAndConflictingPolicy(t *testing.T) {
	job := scoreJob(8, "", "")
	job.Annotations = map[string]string{AnnotationRequiredTopology: "rack"}
	if _, err := RequiredTopologyKey(job); err == nil {
		t.Fatal("single-node job accepted")
	}
	job.Spec.Distributed = &gryviav1.DistributedConfig{Enabled: true, Nodes: 2, Elastic: &gryviav1.ElasticConfig{MinNodes: 1}}
	if _, err := RequiredTopologyKey(job); err == nil {
		t.Fatal("elastic job accepted")
	}
	job.Spec.Distributed.Elastic = nil
	job.Annotations[AnnotationTopologyPlacement] = "false"
	if _, err := RequiredTopologyKey(job); err == nil {
		t.Fatal("conflicting topology options accepted")
	}
}

func TestRequireTopologyIntersectsExistingORSelector(t *testing.T) {
	aff := &corev1.Affinity{NodeAffinity: &corev1.NodeAffinity{
		RequiredDuringSchedulingIgnoredDuringExecution: &corev1.NodeSelector{NodeSelectorTerms: []corev1.NodeSelectorTerm{
			{MatchExpressions: []corev1.NodeSelectorRequirement{{Key: "zone", Operator: corev1.NodeSelectorOpIn, Values: []string{"a"}}}},
			{MatchFields: []corev1.NodeSelectorRequirement{{Key: "metadata.name", Operator: corev1.NodeSelectorOpIn, Values: []string{"b"}}}},
			{},
		}},
	}}
	out := RequireTopology(aff, LabelRack, "r1")
	terms := out.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution.NodeSelectorTerms
	if len(terms[0].MatchExpressions) != 2 || len(terms[1].MatchExpressions) != 1 || len(terms[2].MatchExpressions) != 0 {
		t.Fatalf("strict constraint widened original terms: %+v", terms)
	}
	if len(aff.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution.NodeSelectorTerms[0].MatchExpressions) != 1 {
		t.Fatal("mutated caller affinity")
	}
	if len(RequireTopology(aff, "", "").NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution.NodeSelectorTerms) != 0 {
		t.Fatal("missing placement must fail closed")
	}
}

func TestCompactRankingUsesRemainingDeviceCount(t *testing.T) {
	big := scoreNode("big", map[string]string{"gryvia.io/gpu-count": "16"})
	small := scoreNode("small", map[string]string{"gryvia.io/gpu-count": "4"})
	job := scoreJob(2, "", "")
	ranked := compactRank([]NodeScore{{"big", 100}, {"small", 10}}, []corev1.Node{big, small}, job, map[string]int64{"big": 8})
	if ranked[0].NodeName != "small" {
		t.Fatalf("best fit should choose 4 free instead of 8 free: %+v", ranked)
	}
}

func TestBoundPendingMIGReservationsAndCordon(t *testing.T) {
	name := MigResourceName("1g.10gb")
	pod := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: "pending", Namespace: "default"},
		Spec: corev1.PodSpec{NodeName: "busy", Containers: []corev1.Container{{Name: "trainer",
			Resources: corev1.ResourceRequirements{Limits: corev1.ResourceList{name: resource.MustParse("4")}}}}},
		Status: corev1.PodStatus{Phase: corev1.PodPending}}
	busy, idle, cordoned := topoNode("busy", "", ""), topoNode("idle", "", ""), topoNode("cordoned", "", "")
	for _, n := range []*corev1.Node{busy, idle, cordoned} {
		n.Status.Allocatable = corev1.ResourceList{name: resource.MustParse("4")}
	}
	cordoned.Spec.Unschedulable = true
	job := scoreJob(4, "", "")
	job.Spec.MigProfile = "1g.10gb"
	nodes, err := FindOptimalNodes(context.Background(), topoClient(busy, idle, cordoned, pod), job)
	if err != nil || len(nodes) != 1 || nodes[0] != "idle" {
		t.Fatalf("selected busy or cordoned MIG node: %v %v", nodes, err)
	}
}

func TestGPUUsageIncludesRestartableInitAndPeak(t *testing.T) {
	always := corev1.ContainerRestartPolicyAlways
	gpu := corev1.ResourceName("nvidia.com/gpu")
	container := func(n string) corev1.Container {
		return corev1.Container{Resources: corev1.ResourceRequirements{Requests: corev1.ResourceList{gpu: resource.MustParse(n)}}}
	}
	sidecar := container("1")
	sidecar.RestartPolicy = &always
	pod := corev1.Pod{Spec: corev1.PodSpec{NodeName: "node", Containers: []corev1.Container{container("2")},
		InitContainers: []corev1.Container{sidecar, container("4")}}}
	if used := calculateGPUUsagePerNode([]corev1.Pod{pod})["node"]; used != 5 {
		t.Fatalf("effective device reservation=%d want 5", used)
	}
	pod.Status.Phase = corev1.PodSucceeded
	if used := calculateGPUUsagePerNode([]corev1.Pod{pod})["node"]; used != 0 {
		t.Fatalf("terminal pod reserves %d devices", used)
	}
}
