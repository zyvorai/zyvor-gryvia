// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"encoding/json"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/tools/record"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// profiledMetrics runs one profiler reconcile over a job with one running pod and returns status.metrics as JSON.
func profiledMetrics(t *testing.T, podAnnotations map[string]string) map[string]any {
	t.Helper()
	fp := newTestProfiler("p", "default")
	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "train", Namespace: "default", Labels: map[string]string{"team": "ml"}},
		Spec:       gryviav1.GryviaAIJobSpec{GPUs: 1, GpuType: "A100"},
		Status:     gryviav1.GryviaAIJobStatus{Phase: PhaseRunning, Metrics: &gryviav1.JobMetrics{Step: 500}},
	}
	pod := &corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{Name: "train-0", Namespace: "default",
			Labels: map[string]string{"gryvia.io/job": "train"}, Annotations: podAnnotations},
		Status: corev1.PodStatus{Phase: corev1.PodRunning},
	}
	r, c := newProfilerReconciler(fp, job, pod)
	if _, err := r.Reconcile(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: "p", Namespace: "default"}}); err != nil {
		t.Fatal(err)
	}
	out := &gryviav1.GryviaAIJob{}
	if err := c.Get(context.Background(), types.NamespacedName{Name: "train", Namespace: "default"}, out); err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(out.Status.Metrics)
	m := map[string]any{}
	if err := json.Unmarshal(raw, &m); err != nil {
		t.Fatal(err)
	}
	return m
}

func TestProfilerReportsMeasuredUtilisationNotScore(t *testing.T) {
	m := profiledMetrics(t, map[string]string{"gryvia.io/gpu-sm-utilization": "83", "gryvia.io/gpu-io-wait-ratio": "0.5"})
	if m["gpuUtilization"] != float64(83) {
		t.Fatalf("gpuUtilization = %v, want the measured 83", m["gpuUtilization"])
	}
	if m["gpuUtilizationTime"] == nil {
		t.Fatal("a measurement needs its time")
	}
	if s, ok := m["efficiencyScore"].(float64); !ok || s == 83 || s <= 0 {
		t.Fatalf("efficiencyScore = %v, want the composite score in its own field", m["efficiencyScore"])
	}
}

func TestProfilerReportsNoUtilisationWithoutMeasurement(t *testing.T) {
	for _, ann := range []map[string]string{{"other": "x"}, {"gryvia.io/gpu-sm-utilization": "NaN"}, {"gryvia.io/gpu-sm-utilization": "busy"}} {
		if v, ok := profiledMetrics(t, ann)["gpuUtilization"]; ok {
			t.Fatalf("%v: gpuUtilization = %v without a measurement", ann, v)
		}
	}
}

// A job whose metrics carry only training progress has no utilisation sample: it is not idle.
func TestIdleReclaimIgnoresJobWithoutUtilisationSample(t *testing.T) {
	now := time.Date(2026, 10, 14, 12, 0, 0, 0, time.UTC)
	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "train", Namespace: "ns",
			Annotations: map[string]string{AnnotationIdleSince: now.Add(-time.Hour).Format(time.RFC3339)}},
		Spec:   gryviav1.GryviaAIJobSpec{GPUs: 8},
		Status: gryviav1.GryviaAIJobStatus{Phase: PhaseRunning, Metrics: &gryviav1.JobMetrics{Step: 5}},
	}
	c := fake.NewClientBuilder().WithScheme(newProfilerTestScheme()).WithObjects(job).
		WithStatusSubresource(&gryviav1.GryviaAIJob{}).Build()
	r := &GryviaIdleReclaimReconciler{Client: c, Recorder: record.NewFakeRecorder(10), Threshold: 10,
		Window: 30 * time.Minute, Suspend: true, Now: func() time.Time { return now }}
	if _, err := r.Reconcile(context.Background(), ctrl.Request{NamespacedName: client.ObjectKeyFromObject(job)}); err != nil {
		t.Fatal(err)
	}
	out := &gryviav1.GryviaAIJob{}
	if err := c.Get(context.Background(), client.ObjectKeyFromObject(job), out); err != nil {
		t.Fatal(err)
	}
	if out.Spec.Suspend {
		t.Fatal("suspended a job with no utilisation data")
	}
}
