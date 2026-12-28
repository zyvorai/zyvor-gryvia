// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	appsv1 "k8s.io/api/apps/v1"
	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func idleTimeoutJob(util *float64, at time.Time) *gryviav1.GryviaAIJob {
	start := metav1.NewTime(time.Now().Add(-2 * time.Hour))
	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "train", Namespace: "ns"},
		Spec:       gryviav1.GryviaAIJobSpec{GPUs: 4, IdleTimeout: "30m"},
		Status:     gryviav1.GryviaAIJobStatus{Phase: PhaseRunning, StartTime: &start},
	}
	if util != nil {
		stamp := metav1.NewTime(at)
		job.Status.Metrics = &gryviav1.JobMetrics{GpuUtilization: util, GpuUtilizationTime: &stamp}
	}
	return job
}

func idleTimeoutReconciler(job *gryviav1.GryviaAIJob) *GryviaAIJobReconciler {
	s := newProfilerTestScheme()
	_ = batchv1.AddToScheme(s)
	_ = appsv1.AddToScheme(s)
	c := fake.NewClientBuilder().WithScheme(s).WithObjects(job).WithStatusSubresource(&gryviav1.GryviaAIJob{}).Build()
	return &GryviaAIJobReconciler{Client: c, Scheme: s}
}

// checkTimeout runs one idle-timeout check on the stored job and returns the job afterwards.
func checkTimeout(t *testing.T, r *GryviaAIJobReconciler) *gryviav1.GryviaAIJob {
	t.Helper()
	key := client.ObjectKey{Namespace: "ns", Name: "train"}
	job := &gryviav1.GryviaAIJob{}
	if err := r.Get(context.Background(), key, job); err != nil {
		t.Fatal(err)
	}
	if _, _, err := r.checkIdleTimeout(context.Background(), job); err != nil {
		t.Fatal(err)
	}
	out := &gryviav1.GryviaAIJob{}
	if err := r.Get(context.Background(), key, out); err != nil {
		t.Fatal(err)
	}
	return out
}

func TestIdleTimeoutKeepsBusyJob(t *testing.T) {
	busy := 95.0
	j := checkTimeout(t, idleTimeoutReconciler(idleTimeoutJob(&busy, time.Now())))
	if j.Status.Phase != PhaseRunning {
		t.Fatalf("a job using its GPUs was %s", j.Status.Phase)
	}
}

func TestIdleTimeoutNeverCancelsWithoutTelemetry(t *testing.T) {
	j := checkTimeout(t, idleTimeoutReconciler(idleTimeoutJob(nil, time.Time{})))
	if j.Status.Phase != PhaseRunning {
		t.Fatalf("a job without telemetry was %s", j.Status.Phase)
	}
}

func gpuTimeoutStep(t *testing.T, r *GryviaAIJobReconciler, now time.Time, util float64) *gryviav1.GryviaAIJob {
	t.Helper()
	job := &gryviav1.GryviaAIJob{}
	if err := r.Get(context.Background(), client.ObjectKey{Namespace: "ns", Name: "train"}, job); err != nil {
		t.Fatal(err)
	}
	stamp := metav1.NewTime(now)
	job.Status.Metrics = &gryviav1.JobMetrics{GpuUtilization: &util, GpuUtilizationTime: &stamp}
	if err := r.Status().Update(context.Background(), job); err != nil {
		t.Fatal(err)
	}
	r.Now = func() time.Time { return now }
	return checkTimeout(t, r)
}

func TestIdleTimeoutCancelsOnlyAfterContinuousIdleness(t *testing.T) {
	r := idleTimeoutReconciler(idleTimeoutJob(nil, time.Time{}))
	now := time.Now()
	for i := 0; i < 5; i++ { // 20 minutes idle
		if j := gpuTimeoutStep(t, r, now.Add(time.Duration(i)*5*time.Minute), 2); j.Status.Phase != PhaseRunning {
			t.Fatalf("cancelled after %d minutes of a 30m limit", i*5)
		}
	}
	gpuTimeoutStep(t, r, now.Add(25*time.Minute), 80) // busy: the clock restarts
	for i := 6; i < 12; i++ {
		if j := gpuTimeoutStep(t, r, now.Add(time.Duration(i)*5*time.Minute), 2); j.Status.Phase != PhaseRunning {
			t.Fatalf("cancelled at minute %d although it was busy at minute 25", i*5)
		}
	}
	j := gpuTimeoutStep(t, r, now.Add(60*time.Minute), 2)
	if j.Status.Phase != PhaseCancelled {
		t.Fatalf("phase %s after 30 idle minutes", j.Status.Phase)
	}
}

func TestIdleTimeoutRestartsAfterObservationGap(t *testing.T) {
	r := idleTimeoutReconciler(idleTimeoutJob(nil, time.Time{}))
	now := time.Now()
	gpuTimeoutStep(t, r, now, 0)
	if j := gpuTimeoutStep(t, r, now.Add(2*time.Hour), 0); j.Status.Phase != PhaseRunning {
		t.Fatal("two observations two hours apart are not two idle hours")
	}
}

func TestIdleTimeoutSaysWhyItCannotAct(t *testing.T) {
	j := checkTimeout(t, idleTimeoutReconciler(idleTimeoutJob(nil, time.Time{})))
	c := apimeta.FindStatusCondition(j.Status.Conditions, ConditionIdleTimeoutActive)
	if c == nil || c.Status != metav1.ConditionFalse || c.Reason != "NoGPUTelemetry" || c.Message == "" {
		t.Fatalf("condition = %+v", c)
	}
}

func TestPrometheusActivity(t *testing.T) {
	series := ""
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query().Get("query")
		if !strings.Contains(q, `namespace="ns"`) || !strings.Contains(q, "exported_pod") {
			t.Errorf("query %q", q)
		}
		_, _ = w.Write([]byte(`{"status":"success","data":{"resultType":"vector","result":[` + series + `]}}`))
	}))
	defer srv.Close()
	pod := func(n string) *corev1.Pod {
		return &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: n, Namespace: "ns", Labels: map[string]string{"gryvia.io/job": "train"}},
			Status: corev1.PodStatus{Phase: corev1.PodRunning}}
	}
	c := fake.NewClientBuilder().WithScheme(newProfilerTestScheme()).WithObjects(pod("train-0"), pod("train-1")).Build()
	source := PrometheusActivity{Client: c, URL: srv.URL}
	job := idleTimeoutJob(nil, time.Time{})

	series = `{"metric":{"pod":"train-0"},"value":[1,"0"]},{"metric":{"exported_pod":"train-1","pod":"dcgm-x"},"value":[1,"71"]}`
	if v, ok, why := source.JobActivity(context.Background(), job, time.Now()); !ok || v != 71 {
		t.Fatalf("got %v %v %q, want the busiest GPU", v, ok, why)
	}
	series = `{"metric":{"pod":"train-0"},"value":[1,"0"]}`
	if _, ok, _ := source.JobActivity(context.Background(), job, time.Now()); ok {
		t.Fatal("a pod without samples could be the busy one: activity is unknown")
	}
	series = ""
	if _, ok, _ := source.JobActivity(context.Background(), job, time.Now()); ok {
		t.Fatal("an empty answer is not idleness")
	}
	source.URL = "http://127.0.0.1:1"
	if _, ok, why := source.JobActivity(context.Background(), job, time.Now()); ok || strings.Contains(why, "127.0.0.1") {
		t.Fatalf("ok=%v why=%q", ok, why)
	}
}
