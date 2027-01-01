// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"fmt"
	"math"
	"testing"
	"time"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func historyJob(name string, width int32) gryviav1.GryviaAIJob {
	return gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: name, Namespace: "tenant-a", Annotations: map[string]string{AnnotationWorkloadFamily: "train-v1"}},
		Spec:       gryviav1.GryviaAIJobSpec{Type: "training", GPUs: width, GpuType: "H100", Image: "train:v1", Args: []string{"--epochs=5"}},
	}
}

func completedHistory(job gryviav1.GryviaAIJob, end time.Time, duration time.Duration, utilization float64) gryviav1.GryviaAIJob {
	start, finish, measured := metav1.NewTime(end.Add(-duration)), metav1.NewTime(end), metav1.NewTime(end.Add(-time.Second))
	job.Status = gryviav1.GryviaAIJobStatus{
		Phase: "Succeeded", StartTime: &start, CompletionTime: &finish,
		Metrics: &gryviav1.JobMetrics{GpuUtilization: &utilization, GpuUtilizationTime: &measured},
	}
	return job
}

func TestWorkloadHistoryQuantilesAndIsolation(t *testing.T) {
	now := time.Unix(2_000_000_000, 0)
	target := historyJob("target", 4)
	var jobs []gryviav1.GryviaAIJob
	for i, minutes := range []int{10, 20, 30, 40, 100} {
		jobs = append(jobs, completedHistory(historyJob(fmt.Sprint(i), 4), now.Add(-time.Hour), time.Duration(minutes)*time.Minute, 20))
	}
	makeExcluded := func(name string, change func(*gryviav1.GryviaAIJob)) {
		j := completedHistory(historyJob(name, 4), now.Add(-time.Hour), time.Hour, 100)
		change(&j)
		jobs = append(jobs, j)
	}
	makeExcluded("foreign", func(j *gryviav1.GryviaAIJob) { j.Namespace = "tenant-b" })
	makeExcluded("family", func(j *gryviav1.GryviaAIJob) { j.Annotations[AnnotationWorkloadFamily] = "other" })
	makeExcluded("untagged", func(j *gryviav1.GryviaAIJob) { delete(j.Annotations, AnnotationWorkloadFamily) })
	makeExcluded("vendor", func(j *gryviav1.GryviaAIJob) { j.Annotations[AnnotationAcceleratorResource] = string(AMDDevice) })
	makeExcluded("different-args", func(j *gryviav1.GryviaAIJob) { j.Spec.Args = []string{"--epochs=50"} })
	makeExcluded("gpu-type", func(j *gryviav1.GryviaAIJob) { j.Spec.GpuType = "A100" })
	makeExcluded("width", func(j *gryviav1.GryviaAIJob) { j.Spec.GPUs = 8 })
	makeExcluded("failed", func(j *gryviav1.GryviaAIJob) { j.Status.Phase = "Failed" })
	makeExcluded("retried", func(j *gryviav1.GryviaAIJob) { j.Status.Retries = 1 })
	makeExcluded("future", func(j *gryviav1.GryviaAIJob) { j.Status.CompletionTime = ptrTime(now.Add(time.Hour)) })
	makeExcluded("expired", func(j *gryviav1.GryviaAIJob) { j.Status.CompletionTime = ptrTime(now.Add(-HistoryWindow - time.Hour)) })
	makeExcluded("negative", func(j *gryviav1.GryviaAIJob) { j.Status.StartTime = ptrTime(now) })
	makeExcluded("missing-start", func(j *gryviav1.GryviaAIJob) { j.Status.StartTime = nil })
	makeExcluded("target", func(j *gryviav1.GryviaAIJob) {})
	h := EstimateWorkloadHistory(&target, jobs, now)
	if h.Samples != 5 || h.P50 != 30*time.Minute || h.P90 != 100*time.Minute || h.UtilizationSamples != 5 || !h.ReviewRightsizing {
		t.Fatalf("unexpected history: %+v", h)
	}
}

func ptrTime(t time.Time) *metav1.Time {
	stamp := metav1.NewTime(t)
	return &stamp
}

func TestWorkloadHistoryTelemetryFailsClosed(t *testing.T) {
	now := time.Unix(2_000_000_000, 0)
	target := historyJob("target", 4)
	for _, tc := range []struct {
		name   string
		change func(*gryviav1.GryviaAIJob)
	}{
		{"missing", func(j *gryviav1.GryviaAIJob) { j.Status.Metrics = nil }},
		{"missing-time", func(j *gryviav1.GryviaAIJob) { j.Status.Metrics.GpuUtilizationTime = nil }},
		{"stale", func(j *gryviav1.GryviaAIJob) {
			j.Status.Metrics.GpuUtilizationTime = ptrTime(now.Add(-time.Hour - time.Minute*6))
		}},
		{"future", func(j *gryviav1.GryviaAIJob) { j.Status.Metrics.GpuUtilizationTime = ptrTime(now) }},
		{"high", func(j *gryviav1.GryviaAIJob) { *j.Status.Metrics.GpuUtilization = 31 }},
		{"nan", func(j *gryviav1.GryviaAIJob) { *j.Status.Metrics.GpuUtilization = math.NaN() }},
		{"negative", func(j *gryviav1.GryviaAIJob) { *j.Status.Metrics.GpuUtilization = -1 }},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var jobs []gryviav1.GryviaAIJob
			for i := 0; i < 5; i++ {
				jobs = append(jobs, completedHistory(historyJob(fmt.Sprint(i), 4), now.Add(-time.Hour), time.Hour, 0))
			}
			tc.change(&jobs[0])
			h := EstimateWorkloadHistory(&target, jobs, now)
			if h.ReviewRightsizing || h.Samples != 5 || h.P50 != time.Hour {
				t.Fatalf("invalid right-sizing evidence or lost runtime observations: %+v", h)
			}
		})
	}
	if h := EstimateWorkloadHistory(&target, nil, now); h.Samples != 0 || h.P90 != 0 || h.ReviewRightsizing {
		t.Fatalf("empty history: %+v", h)
	}
}

func TestHistoryBoundAndDeterministicRecency(t *testing.T) {
	now := time.Unix(2_000_000_000, 0)
	target := historyJob("target", 4)
	var jobs []gryviav1.GryviaAIJob
	for i := 0; i < HistoryMaxSamples+10; i++ {
		duration := time.Minute
		if i >= HistoryMaxSamples {
			duration = 12 * time.Hour
		}
		jobs = append(jobs, completedHistory(historyJob(fmt.Sprintf("job-%03d", i), 4), now.Add(-time.Duration(i+1)*time.Minute), duration, 20))
	}
	h := EstimateWorkloadHistory(&target, jobs, now)
	if h.Samples != HistoryMaxSamples || h.P90 != time.Minute {
		t.Fatalf("newest samples not retained: %+v", h)
	}
}

func TestAdaptiveWidthsAndManualProfileValidation(t *testing.T) {
	now := time.Unix(2_000_000_000, 0)
	target := historyJob("target", 1)
	var jobs []gryviav1.GryviaAIJob
	for i, width := range []int32{2, 2, 4, 8, 8, 1} {
		j := historyJob(fmt.Sprint(i), width)
		j.Annotations[AnnotationWorkloadFamily] = "other"
		jobs = append(jobs, completedHistory(j, now.Add(-time.Hour), time.Hour, 20))
	}
	foreign := jobs[0].DeepCopy()
	foreign.Namespace = "tenant-b"
	jobs = append(jobs, *foreign)
	if profile, n := AdaptiveFragmentationProfile(&target, jobs, now); n != 5 || profile != "2:4,4:4,8:16" {
		t.Fatalf("unexpected profile %q from %d samples", profile, n)
	}
	if profile, n := AdaptiveFragmentationProfile(&target, jobs[:2], now); profile != "" || n != 2 {
		t.Fatalf("cold start must use defaults: %q, %d", profile, n)
	}
	target.Annotations[AnnotationAdaptiveFragmentation] = "true"
	if ValidateFragmentation(&target) == nil {
		t.Fatal("adaptation without fragmentation was accepted")
	}
	target.Annotations[AnnotationPlacementStrategy] = StrategyFragmentation
	target.Annotations[AnnotationFragmentationProfile] = "4:4"
	if err := ValidateFragmentation(&target); err != nil {
		t.Fatal(err)
	}
	target.Annotations[AnnotationAdaptiveFragmentation] = "maybe"
	if ValidateFragmentation(&target) == nil {
		t.Fatal("malformed opt-in accepted")
	}
}

func TestHistoryRejectsVariableShapes(t *testing.T) {
	target := historyJob("target", 4)
	target.Spec.Distributed = &gryviav1.DistributedConfig{Enabled: true, Nodes: 4, GpusPerNode: 4, Elastic: &gryviav1.ElasticConfig{MinNodes: 1}}
	if FixedHistoryShape(&target) {
		t.Fatal("elastic job eligible")
	}
	target.Spec.Distributed = nil
	target.Annotations[AnnotationGPUShare] = "0.5"
	if FixedHistoryShape(&target) {
		t.Fatal("fractional job eligible")
	}
	delete(target.Annotations, AnnotationGPUShare)
	target.Annotations[AnnotationDRAClaimTemplate] = "claim"
	if FixedHistoryShape(&target) {
		t.Fatal("DRA job eligible")
	}
	delete(target.Annotations, AnnotationDRAClaimTemplate)
	target.Spec.Type = "inference"
	if FixedHistoryShape(&target) {
		t.Fatal("default perpetual inference eligible")
	}
}
