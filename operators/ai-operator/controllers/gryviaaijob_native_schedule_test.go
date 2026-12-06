// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"testing"

	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestNativeAllocationCountsAdmittedPending(t *testing.T) {
	job := &gryviav1.GryviaAIJob{}
	job.Name, job.Namespace = "j", "ns"
	job.Spec.GPUs = 2
	job.Status.Phase = PhasePending
	if _, ok, _ := NativeAllocationFromAIJob(job); ok {
		t.Fatal("pending job without NativeAdmitted must not count")
	}
	meta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{Type: ConditionNativeAdmitted, Status: metav1.ConditionTrue, Reason: "Admitted"})
	a, ok, err := NativeAllocationFromAIJob(job)
	if err != nil || !ok || a.GPU != 2000 {
		t.Fatalf("admitted pending job must count 2000 milli-GPU, got %+v ok=%v err=%v", a, ok, err)
	}
}

// A placed job counts what its pods hold, not status.gpusAllocated (whole GPUs, and per pod on older objects).
func TestNativeAllocationCountsWorkloadShape(t *testing.T) {
	dist := &gryviav1.GryviaAIJob{}
	dist.Name, dist.Namespace = "dist", "ns"
	dist.Spec.GPUs = 8
	dist.Spec.Distributed = &gryviav1.DistributedConfig{Enabled: true, Nodes: 4, GpusPerNode: 8}
	dist.Status.Phase, dist.Status.GpusAllocated = PhaseRunning, 8
	if a, ok, err := NativeAllocationFromAIJob(dist); err != nil || !ok || a.GPU != 32000 {
		t.Fatalf("4 nodes x 8 GPUs must count 32000 milli-GPU, got %+v ok=%v err=%v", a, ok, err)
	}
	half := &gryviav1.GryviaAIJob{}
	half.Name, half.Namespace = "half", "ns"
	half.Annotations = map[string]string{AnnotationGPUShare: "0.5"}
	half.Spec.GPUs = 1
	half.Status.Phase, half.Status.GpusAllocated = PhaseRunning, 1
	if a, ok, err := NativeAllocationFromAIJob(half); err != nil || !ok || a.GPU != 500 {
		t.Fatalf("a half-GPU job must count 500 milli-GPU, got %+v ok=%v err=%v", a, ok, err)
	}
}
