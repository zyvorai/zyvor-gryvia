// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"fmt"
	"math"
	"reflect"
	"sort"
	"strings"
	"time"

	"k8s.io/apimachinery/pkg/util/validation"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

const (
	AnnotationWorkloadFamily        = "gryvia.io/workload-family"
	AnnotationAdaptiveFragmentation = "gryvia.io/adaptive-fragmentation"
	HistoryWindow                   = 30 * 24 * time.Hour
	HistoryMaxSamples               = 128
	HistoryMinSamples               = 3
	RightsizingMinSamples           = 5
)

// WorkloadHistory is an advisory, successful-run-only estimate. It must never
// provide an admission reservation or a guaranteed upper bound on runtime.
type WorkloadHistory struct {
	Samples            int
	P50, P90           time.Duration
	UtilizationSamples int
	MaxUtilization     float64
	ReviewRightsizing  bool
}

func ValidWorkloadFamily(job *gryviav1.GryviaAIJob) bool {
	return len(validation.IsDNS1123Label(job.Annotations[AnnotationWorkloadFamily])) == 0
}

// FixedHistoryShape rules out workloads whose observed GPU width may differ
// from the declared width and workloads for which completion is not expected.
func FixedHistoryShape(job *gryviav1.GryviaAIJob) bool {
	_, _, elastic := job.Spec.Distributed.ElasticBounds()
	if elastic || UsesDRA(job) || job.Annotations[AnnotationGPUShare] != "" ||
		job.Annotations[AnnotationMIGProfile] != "" || job.Spec.Suspend ||
		job.Spec.WorkloadKind == gryviav1.WorkloadKindStatefulSet ||
		(job.Spec.WorkloadKind == "" && job.Spec.Type == "inference") {
		return false
	}
	if job.Spec.Distributed != nil && job.Spec.Distributed.Enabled &&
		(job.Spec.Distributed.GpusPerNode <= 0 || job.Spec.Distributed.Nodes <= 0) {
		return false
	}
	return GPUsPerPlacedNode(job) > 0 && ValidateAccelerator(job) == nil
}

func historyDuration(j *gryviav1.GryviaAIJob, now time.Time) (time.Duration, bool) {
	start, end := j.Status.StartTime, j.Status.CompletionTime
	if j.Status.Phase != "Succeeded" || j.Status.Retries != 0 || j.DeletionTimestamp != nil ||
		start == nil || end == nil || start.IsZero() || end.IsZero() ||
		end.Time.After(now) || end.Time.Before(now.Add(-HistoryWindow)) ||
		!end.Time.After(start.Time) {
		return 0, false
	}
	d := end.Time.Sub(start.Time)
	return d, d <= HistoryWindow
}

// historyCandidates isolates observations by namespace and exact accelerator
// class/model. Family is opt-in for samples as well as the requesting job.
func historyCandidates(job *gryviav1.GryviaAIJob, jobs []gryviav1.GryviaAIJob, now time.Time, match func(*gryviav1.GryviaAIJob) bool) []*gryviav1.GryviaAIJob {
	if job.Namespace == "" || !FixedHistoryShape(job) {
		return nil
	}
	var out []*gryviav1.GryviaAIJob
	for i := range jobs {
		j := &jobs[i]
		if j.Namespace != job.Namespace || j.Name == job.Name ||
			!ValidWorkloadFamily(j) || !FixedHistoryShape(j) ||
			AcceleratorResource(j) != AcceleratorResource(job) ||
			j.Spec.GpuType != job.Spec.GpuType ||
			j.Annotations[AnnotationGPUIsolation] != job.Annotations[AnnotationGPUIsolation] {
			continue
		}
		if _, ok := historyDuration(j, now); !ok || !match(j) {
			continue
		}
		out = append(out, j)
	}
	sort.Slice(out, func(i, j int) bool {
		a, b := out[i].Status.CompletionTime.Time, out[j].Status.CompletionTime.Time
		if a.Equal(b) {
			return out[i].Name < out[j].Name
		}
		return a.After(b)
	})
	if len(out) > HistoryMaxSamples {
		out = out[:HistoryMaxSamples]
	}
	return out
}

// EstimateWorkloadHistory uses nearest-rank empirical quantiles. A family is
// not enough for matching: require an identical declared spec as well. Neither
// environment values nor command arguments are emitted in the result.
func EstimateWorkloadHistory(job *gryviav1.GryviaAIJob, jobs []gryviav1.GryviaAIJob, now time.Time) WorkloadHistory {
	var result WorkloadHistory
	if !ValidWorkloadFamily(job) {
		return result
	}
	candidates := historyCandidates(job, jobs, now, func(j *gryviav1.GryviaAIJob) bool {
		return j.Annotations[AnnotationWorkloadFamily] == job.Annotations[AnnotationWorkloadFamily] &&
			reflect.DeepEqual(j.Spec, job.Spec)
	})
	var runtimes []time.Duration
	for _, j := range candidates {
		d, _ := historyDuration(j, now)
		runtimes = append(runtimes, d)
		m := j.Status.Metrics
		if m == nil || m.GpuUtilization == nil || m.GpuUtilizationTime == nil {
			continue
		}
		u, t := *m.GpuUtilization, m.GpuUtilizationTime.Time
		// This is a final snapshot, not a time average. Reject stale/invalid
		// observations; never interpret missing metrics as zero utilization.
		if math.IsNaN(u) || math.IsInf(u, 0) || u < 0 || u > 100 ||
			t.Before(j.Status.StartTime.Time) || t.After(j.Status.CompletionTime.Time) ||
			j.Status.CompletionTime.Time.Sub(t) > 5*time.Minute {
			continue
		}
		result.UtilizationSamples++
		if u > result.MaxUtilization {
			result.MaxUtilization = u
		}
	}
	result.Samples = len(runtimes)
	if result.Samples >= HistoryMinSamples {
		sort.Slice(runtimes, func(i, j int) bool { return runtimes[i] < runtimes[j] })
		result.P50 = runtimes[(len(runtimes)*50+99)/100-1]
		result.P90 = runtimes[(len(runtimes)*90+99)/100-1]
	}
	// Only flag a benchmark opportunity, not a target GPU count. GPU memory,
	// throughput, collectives and sustained utilization are not established.
	result.ReviewRightsizing = GPUsPerPlacedNode(job) > 1 &&
		result.UtilizationSamples >= RightsizingMinSamples &&
		result.UtilizationSamples == result.Samples && result.MaxUtilization <= 30
	return result
}

// AdaptiveFragmentationProfile learns widths from recent, explicitly opted-in
// completed jobs. Retain the most frequently observed widths (up to 16).
// Weight by frequency and a bounded width factor to preserve large shapes.
func AdaptiveFragmentationProfile(job *gryviav1.GryviaAIJob, jobs []gryviav1.GryviaAIJob, now time.Time) (string, int) {
	candidates := historyCandidates(job, jobs, now, func(j *gryviav1.GryviaAIJob) bool {
		w := GPUsPerPlacedNode(j)
		return w >= 2 && w <= 1024
	})
	if len(candidates) < HistoryMinSamples {
		return "", len(candidates)
	}
	counts := map[int32]int{}
	for _, j := range candidates {
		counts[GPUsPerPlacedNode(j)]++
	}
	widths := make([]int32, 0, len(counts))
	for w := range counts {
		widths = append(widths, w)
	}
	sort.Slice(widths, func(i, j int) bool {
		if counts[widths[i]] == counts[widths[j]] {
			return widths[i] > widths[j]
		}
		return counts[widths[i]] > counts[widths[j]]
	})
	if len(widths) > 16 {
		widths = widths[:16]
	}
	sort.Slice(widths, func(i, j int) bool { return widths[i] < widths[j] })
	parts := make([]string, 0, len(widths))
	for _, w := range widths {
		factor := int(w)
		if factor > 8 {
			factor = 8
		}
		weight := counts[w] * factor
		if weight > 1000 {
			weight = 1000
		}
		parts = append(parts, fmt.Sprintf("%d:%d", w, weight))
	}
	return strings.Join(parts, ","), len(candidates)
}
