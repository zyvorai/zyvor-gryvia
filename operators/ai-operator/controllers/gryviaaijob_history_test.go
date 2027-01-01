// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"strings"
	"testing"
	"time"

	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

func TestRefreshWorkloadHistoryAndPlacementCopy(t *testing.T) {
	ctx := context.Background()
	now := time.Unix(2_000_000_000, 0)
	target := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "next", Namespace: "tenant-a", Annotations: map[string]string{
			scheduler.AnnotationWorkloadFamily: "family", scheduler.AnnotationAdaptiveFragmentation: "true",
			scheduler.AnnotationPlacementStrategy: scheduler.StrategyFragmentation,
		}},
		Spec: gryviav1.GryviaAIJobSpec{Type: "training", GPUs: 4, Image: "test:v1"},
		Status: gryviav1.GryviaAIJobStatus{Phase: PhaseQueued, Conditions: []metav1.Condition{{
			Type: ConditionNativeQueued, Status: metav1.ConditionTrue, Reason: "Waiting", Message: "queue", LastTransitionTime: metav1.NewTime(now),
		}}},
	}
	objs := []client.Object{target}
	for i := 0; i < 6; i++ {
		j := target.DeepCopy()
		j.Name = fmt.Sprintf("old-%d", i)
		start, finish := metav1.NewTime(now.Add(-2*time.Hour)), metav1.NewTime(now.Add(-time.Hour))
		u := float64(10)
		j.Status = gryviav1.GryviaAIJobStatus{Phase: PhaseSucceeded, StartTime: &start, CompletionTime: &finish,
			Metrics: &gryviav1.JobMetrics{GpuUtilization: &u, GpuUtilizationTime: &finish}}
		if i == 5 {
			j.Namespace = "tenant-b"
			u = 100
		}
		objs = append(objs, j)
	}
	s := newProfilerTestScheme()
	c := fake.NewClientBuilder().WithScheme(s).WithObjects(objs...).WithStatusSubresource(&gryviav1.GryviaAIJob{}).Build()
	r := &GryviaAIJobReconciler{Client: c, Scheme: s}
	job := &gryviav1.GryviaAIJob{}
	key := client.ObjectKeyFromObject(target)
	if err := c.Get(ctx, key, job); err != nil {
		t.Fatal(err)
	}
	historical, err := r.refreshWorkloadHistory(ctx, job, now)
	if err != nil {
		t.Fatal(err)
	}
	if historical.profile != "4:20" || historical.samples != 5 {
		t.Fatalf("unexpected learned profile %+v", historical)
	}
	if err := c.Get(ctx, key, job); err != nil {
		t.Fatal(err)
	}
	h := meta.FindStatusCondition(job.Status.Conditions, ConditionRuntimeEstimate)
	if h == nil || h.Status != metav1.ConditionTrue || !strings.Contains(h.Message, "5 successful") ||
		!meta.IsStatusConditionTrue(job.Status.Conditions, ConditionRightsizing) ||
		!meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeQueued) || job.Status.Phase != PhaseQueued {
		t.Fatalf("history changed queue state or lost estimates: %+v", job.Status)
	}
	version := job.ResourceVersion
	if _, err := r.refreshWorkloadHistory(ctx, job, now); err != nil || job.ResourceVersion != version {
		t.Fatalf("unchanged observations must not write status: version=%s err=%v", job.ResourceVersion, err)
	}
	placement := historical.placementJob(job)
	if placement == job || placement.Annotations[scheduler.AnnotationFragmentationProfile] != "4:20" ||
		job.Annotations[scheduler.AnnotationFragmentationProfile] != "" || placement.Spec.GPUs != job.Spec.GPUs ||
		!meta.IsStatusConditionTrue(job.Status.Conditions, ConditionAdaptiveFragmentation) {
		t.Fatal("learned weights did not remain placement-local")
	}
	job.Annotations[scheduler.AnnotationFragmentationProfile] = "8:10"
	if historical.placementJob(job) != job || job.Annotations[scheduler.AnnotationFragmentationProfile] != "8:10" {
		t.Fatal("manual weights overridden")
	}
}

type historyFailClient struct{ client.Client }

func (c historyFailClient) List(context.Context, client.ObjectList, ...client.ListOption) error {
	return fmt.Errorf("history list unavailable")
}

func TestHistoryUnavailableDoesNotPreventPlacement(t *testing.T) {
	ctx := context.Background()
	target := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "next", Namespace: "tenant-a", Annotations: map[string]string{
			scheduler.AnnotationWorkloadFamily: "family", scheduler.AnnotationAdaptiveFragmentation: "true",
			scheduler.AnnotationPlacementStrategy: scheduler.StrategyFragmentation,
		}},
		Spec:   gryviav1.GryviaAIJobSpec{Type: "training", GPUs: 4, Image: "test:v1"},
		Status: gryviav1.GryviaAIJobStatus{Phase: PhasePending},
	}
	s := newProfilerTestScheme()
	c := fake.NewClientBuilder().WithScheme(s).WithObjects(target).WithStatusSubresource(&gryviav1.GryviaAIJob{}).Build()
	r := &GryviaAIJobReconciler{Client: historyFailClient{c}, Scheme: s}
	job := &gryviav1.GryviaAIJob{}
	if err := c.Get(ctx, client.ObjectKeyFromObject(target), job); err != nil {
		t.Fatal(err)
	}
	result, err := r.refreshWorkloadHistory(ctx, job, time.Now())
	if err != nil || !result.unavailable || result.placementJob(job) != job {
		t.Fatalf("history failure should fall back: %+v %v", result, err)
	}
	cond := meta.FindStatusCondition(job.Status.Conditions, ConditionRuntimeEstimate)
	if cond == nil || cond.Status != metav1.ConditionUnknown {
		t.Fatal("history failure must be visible")
	}
}
