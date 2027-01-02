// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"context"
	"testing"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestEstimateElasticWorkersCreditsOnlyOwnJob(t *testing.T) {
	job := scoreJob(8, "", "")
	job.UID = "gryvia-uid"
	job.Spec.Distributed = &gryviav1.DistributedConfig{Enabled: true, Nodes: 4, GpusPerNode: 8, Elastic: &gryviav1.ElasticConfig{MinNodes: 1}}
	yes := true
	gpu := corev1.ResourceName("nvidia.com/gpu")
	trainer := corev1.Container{Name: "trainer", Resources: corev1.ResourceRequirements{Limits: corev1.ResourceList{gpu: resource.MustParse("8")}}}
	bj := &batchv1.Job{ObjectMeta: metav1.ObjectMeta{Name: "train", Namespace: "default", UID: "batch-uid",
		OwnerReferences: []metav1.OwnerReference{{UID: job.UID, Controller: &yes}}},
		Spec: batchv1.JobSpec{Template: corev1.PodTemplateSpec{Spec: corev1.PodSpec{Containers: []corev1.Container{trainer}}}}}
	own := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: "own", Namespace: bj.Namespace,
		OwnerReferences: []metav1.OwnerReference{{UID: bj.UID, Controller: &yes}}},
		Spec: corev1.PodSpec{NodeName: "a", Containers: []corev1.Container{trainer}}}
	foreign := own.DeepCopy()
	foreign.Name, foreign.Spec.NodeName = "foreign", "b"
	foreign.OwnerReferences[0].UID = "different-job"
	tainted := fabNode("c", 8)
	tainted.Spec.Taints = []corev1.Taint{{Key: "dedicated", Value: "other", Effect: corev1.TaintEffectNoSchedule}}
	c := topoClient(fabNode("a", 8), fabNode("b", 8), tainted, fabNode("d", 8), own, foreign)
	got, err := EstimateElasticWorkers(context.Background(), c, job, bj, nil)
	if err != nil || got != 2 {
		t.Fatalf("capacity=%d err=%v, want own+free only", got, err)
	}
	got, err = EstimateElasticWorkers(context.Background(), c, job, bj, map[string]int64{"d": 8})
	if err != nil || got != 1 {
		t.Fatalf("capacity with hold=%d err=%v", got, err)
	}
}

func TestEstimateElasticRejectsUnverifiedJob(t *testing.T) {
	job := scoreJob(8, "", "")
	job.Spec.Distributed = &gryviav1.DistributedConfig{Enabled: true, Nodes: 2, Elastic: &gryviav1.ElasticConfig{MinNodes: 1}}
	if _, err := EstimateElasticWorkers(context.Background(), topoClient(), job, &batchv1.Job{}, nil); err == nil {
		t.Fatal("unowned Job was accepted")
	}
}
