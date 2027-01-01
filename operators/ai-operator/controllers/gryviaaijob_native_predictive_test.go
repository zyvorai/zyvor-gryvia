// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"testing"
	"time"

	batchv1 "k8s.io/api/batch/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

func TestNativeExpectedReleaseRequiresOwnedRunningBatch(t *testing.T) {
	now := time.Unix(10000, 0)
	start := metav1.NewTime(now.Add(-time.Minute))
	deadline := int64(120)
	yes := true
	job := &gryviav1.GryviaAIJob{ObjectMeta: metav1.ObjectMeta{UID: "owner"}}
	job.Status.Phase = PhaseRunning
	batch := &batchv1.Job{
		ObjectMeta: metav1.ObjectMeta{OwnerReferences: []metav1.OwnerReference{{UID: "owner", Controller: &yes}}},
		Spec:       batchv1.JobSpec{ActiveDeadlineSeconds: &deadline},
		Status:     batchv1.JobStatus{StartTime: &start},
	}
	if got := nativeExpectedRelease(job, batch, now); !got.Equal(now.Add(time.Minute)) {
		t.Fatalf("expected nominal batch deadline; got %v", got)
	}
	batch.Spec.Suspend = &yes
	if !nativeExpectedRelease(job, batch, now).IsZero() {
		t.Fatal("suspended job has unknown release")
	}
	batch.Spec.Suspend = nil
	batch.OwnerReferences[0].UID = "foreign"
	if !nativeExpectedRelease(job, batch, now).IsZero() {
		t.Fatal("foreign batch must not supply a release")
	}
	batch.OwnerReferences[0].UID = "owner"
	deadline = 30
	if !nativeExpectedRelease(job, batch, now).IsZero() {
		t.Fatal("elapsed deadline must not count as release")
	}
	deadline = 120
	job.Status.Phase = PhasePreempted
	if !nativeExpectedRelease(job, batch, now).IsZero() {
		t.Fatal("draining victim must not supply a release")
	}
}

func TestNativeDeadlineAnnotationOptIn(t *testing.T) {
	r := &GryviaAIJobReconciler{}
	job := &gryviav1.GryviaAIJob{ObjectMeta: metav1.ObjectMeta{Annotations: map[string]string{AnnotationQueueDeadline: "bad"}}}
	var w scheduler.NativeWorkload
	e := &scheduler.NativeQueueEngine{}
	if err := r.enrichNativePending(context.Background(), job, &w, e); err != nil {
		t.Fatal("disabled feature must ignore annotation", err)
	}
	e.DeadlineOrdering = true
	if err := r.enrichNativePending(context.Background(), job, &w, e); err == nil {
		t.Fatal("malformed deadline should reject the individual job")
	}
	job.Annotations[AnnotationQueueDeadline] = "2027-01-01T12:00:00Z"
	if err := r.enrichNativePending(context.Background(), job, &w, e); err != nil || w.Deadline.IsZero() {
		t.Fatal("valid deadline must be parsed", err)
	}
}
