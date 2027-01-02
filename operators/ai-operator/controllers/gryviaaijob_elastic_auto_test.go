// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestAutoElasticInitialPlacementAndManualOverride(t *testing.T) {
	j := elasticJob(2, 4)
	j.Annotations = map[string]string{AnnotationElasticAutoscale: "true"}
	j.Status.NodesAllocated = []string{"a", "b"}
	if n := initialJobSize(j, 4); n != 2 {
		t.Fatalf("initial automatic size %d", n)
	}
	j.Spec.Distributed.Elastic.DesiredNodes = 3
	if elasticAutoscale(j) || initialJobSize(j, 4) != 3 {
		t.Fatal("explicit desiredNodes did not override automatic selection")
	}
}

func TestResizeCheckpointWaitsForFreshStep(t *testing.T) {
	ctx := context.Background()
	r, j, bj := resizeFixture(t, 2)
	r.CheckpointGuard = true
	j.UID = "owner"
	bj.UID = "batch"
	j.Status.Elastic = &gryviav1.ElasticStatus{CurrentNodes: 2}
	j.Status.Checkpoint = &gryviav1.AIJobCheckpoint{StatusConfigMap: checkpointStatusName(j)}
	now := time.Date(2026, 12, 31, 10, 0, 0, 0, time.UTC)
	owner := true
	cm := &corev1.ConfigMap{ObjectMeta: metav1.ObjectMeta{
		Name: checkpointStatusName(j), Namespace: j.Namespace,
		OwnerReferences: []metav1.OwnerReference{{UID: j.UID, Controller: &owner}},
	}, Data: map[string]string{cmCommittedStep: "10", cmCommittedAt: now.Add(-time.Minute).Format(time.RFC3339)}}
	if err := r.Create(ctx, cm); err != nil {
		t.Fatal(err)
	}
	ready, err := r.awaitResizeCheckpoint(ctx, j, bj, 2, 3, now)
	if err != nil || ready {
		t.Fatalf("old checkpoint accepted: %v %v", ready, err)
	}
	key := types.NamespacedName{Name: cm.Name, Namespace: cm.Namespace}
	if err := r.Get(ctx, key, cm); err != nil {
		t.Fatal(err)
	}
	if cm.Data[cmResizeBaseline] != "10" || cm.Data[cmRequestedAt] != now.Format(time.RFC3339) {
		t.Fatalf("checkpoint request not persisted: %+v", cm.Data)
	}
	cm.Data[cmCommittedAt] = now.Add(time.Second).Format(time.RFC3339)
	if err := r.Update(ctx, cm); err != nil {
		t.Fatal(err)
	}
	if ready, err = r.awaitResizeCheckpoint(ctx, j, bj, 2, 3, now.Add(2*time.Second)); err != nil || ready {
		t.Fatalf("same-step report accepted: %v %v", ready, err)
	}
	if err := r.Get(ctx, key, cm); err != nil {
		t.Fatal(err)
	}
	cm.Data[cmCommittedStep] = "11"
	if err := r.Update(ctx, cm); err != nil {
		t.Fatal(err)
	}
	if ready, err = r.awaitResizeCheckpoint(ctx, j, bj, 2, 3, now.Add(2*time.Second)); err != nil || !ready {
		t.Fatalf("fresh committed step rejected: %v %v", ready, err)
	}
	if ready, err = r.awaitResizeCheckpoint(ctx, j, bj, 2, 4, now.Add(3*time.Second)); err != nil || ready {
		t.Fatalf("changed target reused old checkpoint: %v %v", ready, err)
	}
}

func TestAutomaticResizeRequiresGuard(t *testing.T) {
	r, j, bj := resizeFixture(t, 2)
	j.Annotations = map[string]string{AnnotationElasticAutoscale: "true"}
	j.Spec.Distributed.Elastic.DesiredNodes = 0
	if err := r.reconcileElasticResize(context.Background(), j, bj); err != nil {
		t.Fatal(err)
	}
	if *resizedJob(t, r, j).Spec.Parallelism != 2 {
		t.Fatal("unguarded autoscale changed worker count")
	}
	if _, reason, _ := condition(j, ConditionElasticAutoscale); reason != "CheckpointGuardRequired" {
		t.Fatalf("reason=%s", reason)
	}
}

func TestAutomaticResizeCooldown(t *testing.T) {
	r, j, bj := resizeFixture(t, 2)
	r.CheckpointGuard = true
	j.Status.Checkpoint = &gryviav1.AIJobCheckpoint{}
	now := metav1.Now()
	j.Status.Elastic = &gryviav1.ElasticStatus{LastResizeTime: &now}
	j.Annotations = map[string]string{AnnotationElasticAutoscale: "true"}
	j.Spec.Distributed.Elastic.DesiredNodes = 0
	bj.Status.Ready = new(int32)
	*bj.Status.Ready = 2
	if target, viable := r.resizeTarget(context.Background(), j, bj, 2); viable || target != 2 {
		t.Fatalf("cooldown bypassed: %d %v", target, viable)
	}
	if _, reason, _ := condition(j, ConditionElasticAutoscale); reason != "Cooldown" {
		t.Fatalf("reason=%s", reason)
	}
}

func TestAutoResizeGrowsOnlyAfterCheckpoint(t *testing.T) {
	ctx := context.Background()
	j := elasticJob(1, 3)
	j.Namespace, j.UID = "default", "gryvia-owner"
	j.Spec.Distributed.GpusPerNode = 8
	j.Annotations = map[string]string{AnnotationElasticAutoscale: "true"}
	j.Status.Phase = PhaseRunning
	j.Status.NodesAllocated = []string{"a", "b"}
	j.Status.Checkpoint = &gryviav1.AIJobCheckpoint{StatusConfigMap: checkpointStatusName(j)}
	r, c := newAIJobReconciler(j, gpuNode("a"), gpuNode("b"), gpuNode("c"))
	r.CheckpointGuard = true
	bj, err := r.buildJob(j)
	if err != nil {
		t.Fatal(err)
	}
	bj.UID = "batch-owner"
	owner := true
	bj.OwnerReferences = []metav1.OwnerReference{{UID: j.UID, Controller: &owner}}
	bj.Status.Ready = new(int32)
	*bj.Status.Ready = 2
	if err := c.Create(ctx, bj); err != nil {
		t.Fatal(err)
	}
	cm := &corev1.ConfigMap{ObjectMeta: metav1.ObjectMeta{Name: checkpointStatusName(j), Namespace: j.Namespace,
		OwnerReferences: []metav1.OwnerReference{{UID: j.UID, Controller: &owner}}},
		Data: map[string]string{cmCommittedStep: "2", cmCommittedAt: time.Now().Add(-time.Minute).UTC().Format(time.RFC3339)}}
	if err := c.Create(ctx, cm); err != nil {
		t.Fatal(err)
	}
	if err := r.reconcileElasticResize(ctx, j, bj); err != nil {
		t.Fatal(err)
	}
	if *resizedJob(t, r, j).Spec.Parallelism != 2 {
		t.Fatal("autoscale grew before checkpoint")
	}
	if err := c.Get(ctx, types.NamespacedName{Name: cm.Name, Namespace: cm.Namespace}, cm); err != nil {
		t.Fatal(err)
	}
	if cm.Data[cmRequestReason] == "" {
		t.Fatalf("expected resize checkpoint request, conditions=%+v", j.Status.Conditions)
	}
	cm.Data[cmRequestedAt] = time.Now().Add(-10 * time.Second).UTC().Format(time.RFC3339)
	cm.Data[cmCommittedAt] = time.Now().Add(-5 * time.Second).UTC().Format(time.RFC3339)
	cm.Data[cmCommittedStep] = "3"
	if err := c.Update(ctx, cm); err != nil {
		t.Fatal(err)
	}
	if err := r.reconcileElasticResize(ctx, j, bj); err != nil {
		t.Fatal(err)
	}
	if got := resizedJob(t, r, j); *got.Spec.Parallelism != 3 || *got.Spec.Completions != 3 {
		t.Fatalf("auto grow did not apply: %+v", got.Spec)
	}
}

// A distributed job with spec.gpus but no gpusPerNode gets one GPU per pod, and the
// capacity estimate must count that pod shape, not spec.gpus (it was CapacityUnknown).
func TestAutoResizeEstimateWithoutGpusPerNode(t *testing.T) {
	ctx := context.Background()
	j := elasticJob(1, 3)
	j.Namespace, j.UID = "default", "gryvia-owner"
	j.Spec.GPUs = 8
	j.Annotations = map[string]string{AnnotationElasticAutoscale: "true"}
	j.Status.Checkpoint = &gryviav1.AIJobCheckpoint{StatusConfigMap: checkpointStatusName(j)}
	r, _ := newAIJobReconciler(j, gpuNode("a"), gpuNode("b"), gpuNode("c"))
	r.CheckpointGuard = true
	bj, err := r.buildJob(j)
	if err != nil {
		t.Fatal(err)
	}
	bj.UID = "batch-owner"
	owner := true
	bj.OwnerReferences = []metav1.OwnerReference{{UID: j.UID, Controller: &owner}}
	bj.Status.Ready = new(int32)
	*bj.Status.Ready = 2

	n, ok := r.resizeTarget(ctx, j, bj, 2)
	_, reason, message := condition(j, ConditionElasticAutoscale)
	if !ok || n != 3 || reason != "CapacityEstimated" {
		t.Fatalf("target=%d ok=%v reason=%s message=%q, want 3 CapacityEstimated", n, ok, reason, message)
	}
}
