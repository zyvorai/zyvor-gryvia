// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const preemptionPolicy = "queues:\n- name: low\n  maxGPU: 8000\n  borrow: true\n- name: high\n  maxGPU: 8000\n  borrow: true\n"

func guardedVictim(name string, gpus int32) (*gryviav1.GryviaAIJob, *corev1.ConfigMap) {
	j := gateJob(name, 1)
	j.UID = types.UID(name + "-uid")
	j.Spec.GPUs = gpus
	j.Status.Phase = PhaseRunning
	j.Annotations = map[string]string{AnnotationNativeQueue: "low", AnnotationNativePreemptible: "true"}
	j.Status.Checkpoint = &gryviav1.AIJobCheckpoint{Guard: "guard", StatusConfigMap: checkpointStatusName(j)}
	yes := true
	cm := &corev1.ConfigMap{ObjectMeta: metav1.ObjectMeta{Name: checkpointStatusName(j), Namespace: j.Namespace,
		OwnerReferences: []metav1.OwnerReference{{UID: j.UID, Controller: &yes}}},
		Data: map[string]string{cmCommittedStep: "10", cmCommittedAt: time.Now().Add(-time.Minute).UTC().Format(time.RFC3339)}}
	return j, cm
}

func requestingJob(gpus int32) *gryviav1.GryviaAIJob {
	j := gateJob("high", 100)
	j.UID = "high-uid"
	j.Spec.GPUs = gpus
	j.Annotations = map[string]string{AnnotationNativeQueue: "high"}
	return j
}

func readPreemptionJob(t *testing.T, c client.Client, name string) *gryviav1.GryviaAIJob {
	t.Helper()
	var j gryviav1.GryviaAIJob
	if err := c.Get(context.Background(), types.NamespacedName{Namespace: "default", Name: name}, &j); err != nil {
		t.Fatal(err)
	}
	return &j
}

func acknowledgePreemption(t *testing.T, c client.Client, victim *gryviav1.GryviaAIJob) {
	t.Helper()
	var cm corev1.ConfigMap
	if err := c.Get(context.Background(), types.NamespacedName{Namespace: victim.Namespace, Name: checkpointStatusName(victim)}, &cm); err != nil {
		t.Fatal(err)
	}
	if cm.Data[cmRequestReason] == "" || cm.Data[cmPreemptionBaseline] != "10" {
		t.Fatalf("expected checkpoint request, got %+v", cm.Data)
	}
	cm.Data[cmRequestedAt] = time.Now().Add(-10 * time.Second).UTC().Format(time.RFC3339)
	cm.Data[cmCommittedAt] = time.Now().Add(-5 * time.Second).UTC().Format(time.RFC3339)
	cm.Data[cmCommittedStep] = "11"
	if err := c.Update(context.Background(), &cm); err != nil {
		t.Fatal(err)
	}
}

func TestNativeCheckpointPreemptionAllVictimsAndDrain(t *testing.T) {
	ctx := context.Background()
	a, acm := guardedVictim("a", 4)
	b, bcm := guardedVictim("b", 4)
	hi := requestingJob(8)
	pod := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: "a-pod", Namespace: "default", Labels: map[string]string{"gryvia.io/job": "a"}},
		Status: corev1.PodStatus{Phase: corev1.PodRunning}}
	r, c := newAIJobReconciler(a, acm, b, bcm, hi, gateNode(), pod, gatePolicy(preemptionPolicy+"checkpointPreemption: true\n"))
	r.NativeQueueScheduler, r.CheckpointGuard = true, true
	done, incoming := callGate(t, r, c, hi.Name)
	if !done || incoming.Status.Phase != PhaseQueued || readPreemptionJob(t, c, "a").Status.Phase != PhaseRunning {
		t.Fatal("evicted before checkpoints")
	}
	acknowledgePreemption(t, c, a)
	callGate(t, r, c, hi.Name)
	if readPreemptionJob(t, c, "a").Status.Phase != PhaseRunning || readPreemptionJob(t, c, "b").Status.Phase != PhaseRunning {
		t.Fatal("partially checkpointed victim set was evicted")
	}
	acknowledgePreemption(t, c, b)
	done, incoming = callGate(t, r, c, hi.Name)
	if !done || meta.IsStatusConditionTrue(incoming.Status.Conditions, ConditionNativeAdmitted) {
		t.Fatal("requester admitted before drain")
	}
	for _, name := range []string{"a", "b"} {
		v := readPreemptionJob(t, c, name)
		if v.Status.Phase != PhasePreempted || !conditionTrue(v, ConditionNativePreemptionDraining) {
			t.Fatalf("victim %s not draining: %+v", name, v.Status)
		}
		if _, err := r.reconcileAIJob(ctx, v); err != nil {
			t.Fatal(err)
		}
	}
	// b has no remaining pods; a must still reserve its original GPU shape.
	v := readPreemptionJob(t, c, "a")
	if allocation, active, err := NativeAllocationFromAIJob(v); err != nil || !active || allocation.Preemptible || allocation.GPU != 4000 {
		t.Fatalf("draining reservation=%+v active=%v err=%v", allocation, active, err)
	}
	callGate(t, r, c, hi.Name)
	if meta.IsStatusConditionTrue(readPreemptionJob(t, c, hi.Name).Status.Conditions, ConditionNativeAdmitted) {
		t.Fatal("admitted while victim pod still running")
	}
	if err := c.Delete(ctx, pod); err != nil {
		t.Fatal(err)
	}
	if _, err := r.reconcileAIJob(ctx, readPreemptionJob(t, c, "a")); err != nil {
		t.Fatal(err)
	}
	_, incoming = callGate(t, r, c, hi.Name)
	if !meta.IsStatusConditionTrue(incoming.Status.Conditions, ConditionNativeAdmitted) {
		t.Fatalf("requester not admitted after drain: %+v", incoming.Status)
	}
}

func TestNativeCheckpointPreemptionDisabledAndUnguarded(t *testing.T) {
	for _, enabled := range []bool{false, true} {
		v, cm := guardedVictim("low", 8)
		if enabled {
			v.Status.Checkpoint = nil
		}
		hi := requestingJob(4)
		policy := preemptionPolicy
		if enabled {
			policy += "checkpointPreemption: true\n"
		}
		r, c := newAIJobReconciler(v, cm, hi, gateNode(), gatePolicy(policy))
		r.NativeQueueScheduler, r.CheckpointGuard = true, true
		callGate(t, r, c, hi.Name)
		if readPreemptionJob(t, c, v.Name).Status.Phase != PhaseRunning {
			t.Fatalf("unguarded or disabled preemption allowed: enabled=%v", enabled)
		}
	}
}

func TestNativeCheckpointPreemptionDoesNotClobberResize(t *testing.T) {
	v, cm := guardedVictim("low", 8)
	now := time.Now()
	cm.Data[cmRequestedAt] = now.Add(-time.Second).UTC().Format(time.RFC3339)
	cm.Data[cmRequestReason] = "elastic resize existing"
	r, c := newAIJobReconciler(v, cm)
	ok, err := r.preemptionCheckpoint(context.Background(), v, requestingJob(4), now, true)
	if err != nil || ok {
		t.Fatalf("open resize checkpoint bypassed: %v %v", ok, err)
	}
	if err := c.Get(context.Background(), client.ObjectKeyFromObject(cm), cm); err != nil {
		t.Fatal(err)
	}
	if cm.Data[cmRequestReason] != "elastic resize existing" {
		t.Fatal("overwrote resize request")
	}
}

func TestNativePreemptRevalidatesVictim(t *testing.T) {
	v, _ := guardedVictim("low", 8)
	v.Spec.Priority = 100
	hi := requestingJob(4)
	r, c := newAIJobReconciler(v, hi)
	plan := scheduler.PreemptionVictim{WorkloadID: "default/low", Queue: "low", Priority: 1, GPU: 8000}
	if err := r.nativePreempt(context.Background(), plan, hi, false); err == nil {
		t.Fatal("stale victim priority accepted")
	}
	if readPreemptionJob(t, c, "low").Status.Phase != PhaseRunning {
		t.Fatal("changed victim evicted")
	}
}

func TestNativeUnguardedPreemptionStillWaitsForDrain(t *testing.T) {
	v, _ := guardedVictim("low", 8)
	v.Status.Checkpoint = nil
	hi := requestingJob(4)
	r, c := newAIJobReconciler(v, hi, gateNode(), gatePolicy(preemptionPolicy))
	r.NativeQueueScheduler = true
	_, incoming := callGate(t, r, c, hi.Name)
	if meta.IsStatusConditionTrue(incoming.Status.Conditions, ConditionNativeAdmitted) ||
		!conditionTrue(readPreemptionJob(t, c, "low"), ConditionNativePreemptionDraining) {
		t.Fatal("legacy preemption released reservation early")
	}
}

func TestNativeCheckpointPreemptionRefreshesExpiredReport(t *testing.T) {
	ctx := context.Background()
	v, cm := guardedVictim("low", 8)
	hi := requestingJob(4)
	now := time.Now().UTC()
	cm.Data[cmRequestReason] = "native preemption high-uid:0 -> low-uid"
	cm.Data[cmPreemptionBaseline] = "10"
	cm.Data[cmRequestedAt] = now.Add(-10 * time.Minute).Format(time.RFC3339)
	cm.Data[cmCommittedAt] = now.Add(-9 * time.Minute).Format(time.RFC3339)
	cm.Data[cmCommittedStep] = "11"
	r, c := newAIJobReconciler(v, cm)
	if ok, err := r.preemptionCheckpoint(ctx, v, hi, now, true); err != nil || ok {
		t.Fatalf("expired commit used: %v %v", ok, err)
	}
	if err := c.Get(ctx, client.ObjectKeyFromObject(cm), cm); err != nil {
		t.Fatal(err)
	}
	if cm.Data[cmPreemptionBaseline] != "11" || cm.Data[cmRequestedAt] != now.Format(time.RFC3339) {
		t.Fatalf("expired checkpoint request not refreshed: %+v", cm.Data)
	}
}

func TestNativeCheckpointPreemptionRequiresOperatorGuard(t *testing.T) {
	r, c := newAIJobReconciler(requestingJob(1), gateNode(), gatePolicy(preemptionPolicy+"checkpointPreemption: true\n"))
	r.NativeQueueScheduler = true
	_, job := callGate(t, r, c, "high")
	if !conditionTrue(job, ConditionNativeQueued) || meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeAdmitted) {
		t.Fatal("invalid guarded preemption policy did not fail closed")
	}
}
