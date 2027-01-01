// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"

	corev1 "k8s.io/api/core/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

const (
	// gpuActivityWindow is how far back a measurement still describes what the job is doing now.
	gpuActivityWindow = 5 * time.Minute
	// maxIdleGap is the longest pause between two idle observations that still counts as one idle
	// stretch. After a longer one (operator down, say) the idle clock restarts.
	maxIdleGap = 10 * time.Minute
	// defaultIdleThreshold is the utilization percentage below which GPUs count as idle.
	defaultIdleThreshold = 10.0
)

// GPUActivitySource says how busy a job's GPUs have recently been.
type GPUActivitySource interface {
	// JobActivity returns the highest utilization percentage the job's GPUs showed in the last few
	// minutes. ok is false when that is unknown, and why then says what is missing. Unknown is
	// never idle: callers must not act on it.
	JobActivity(ctx context.Context, job *gryviav1.GryviaAIJob, now time.Time) (percent float64, ok bool, why string)
}

// StatusActivity reads the measurement in status.metrics. It is the source when no Prometheus is
// configured, so something (a GryviaTrainingProfiler) has to keep that measurement fresh.
type StatusActivity struct{}

// JobActivity implements GPUActivitySource.
func (StatusActivity) JobActivity(_ context.Context, job *gryviav1.GryviaAIJob, now time.Time) (float64, bool, string) {
	m := job.Status.Metrics
	if m == nil || m.GpuUtilization == nil || m.GpuUtilizationTime == nil {
		return 0, false, "no GPU utilization has been measured for this job; set the operator --gpu-telemetry-prometheus-url to read DCGM metrics"
	}
	if now.Sub(m.GpuUtilizationTime.Time) > gpuActivityWindow {
		return 0, false, "the last GPU utilization measurement is out of date"
	}
	return *m.GpuUtilization, true, ""
}

// PrometheusActivity reads dcgm-exporter's DCGM_FI_DEV_GPU_UTIL for the job's running pods.
type PrometheusActivity struct {
	Client client.Reader
	// URL is the Prometheus base URL. Administrator configured.
	URL string
}

// JobActivity implements GPUActivitySource. Every running pod of the job must have samples: a pod
// without them could be the busy one.
func (p PrometheusActivity) JobActivity(ctx context.Context, job *gryviav1.GryviaAIJob, now time.Time) (float64, bool, string) {
	list := &corev1.PodList{}
	if err := p.Client.List(ctx, list, client.InNamespace(job.Namespace), client.MatchingLabels{"gryvia.io/job": job.Name}); err != nil {
		return 0, false, "cannot list the job's pods"
	}
	var pods, patterns []string
	for i := range list.Items {
		if list.Items[i].Status.Phase == corev1.PodRunning {
			pods = append(pods, list.Items[i].Name)
			patterns = append(patterns, regexp.QuoteMeta(list.Items[i].Name))
		}
	}
	if len(pods) == 0 {
		return 0, false, "the job has no running pods"
	}
	samples, err := p.query(ctx, gpuActivityQuery(job.Namespace, strings.Join(patterns, "|")), now)
	if err != nil {
		return 0, false, err.Error()
	}
	highest := 0.0
	for _, pod := range pods {
		v, ok := samples[pod]
		if !ok {
			return 0, false, "Prometheus has no DCGM_FI_DEV_GPU_UTIL samples for every running pod of the job"
		}
		highest = math.Max(highest, v)
	}
	return highest, true, ""
}

// gpuActivityQuery covers both label sets: the exporter's own namespace/pod, and the exported_*
// names Prometheus gives them when the scrape does not set honorLabels.
func gpuActivityQuery(namespace, podPattern string) string {
	one := func(ns, pod string) string {
		return fmt.Sprintf("max by (%s) (max_over_time(DCGM_FI_DEV_GPU_UTIL{%s=%s,%s=~%s}[%dm]))",
			pod, ns, strconv.Quote(namespace), pod, strconv.Quote(podPattern), int(gpuActivityWindow.Minutes()))
	}
	return one("namespace", "pod") + " or " + one("exported_namespace", "exported_pod")
}

// query returns the value per pod of an instant query. Errors carry no URL: they end up in job conditions.
func (p PrometheusActivity) query(ctx context.Context, q string, now time.Time) (map[string]float64, error) {
	u, err := url.Parse(p.URL)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" || u.User != nil {
		return nil, fmt.Errorf("the GPU telemetry Prometheus URL must be an http(s) URL without credentials")
	}
	u.Path = strings.TrimRight(u.Path, "/") + "/api/v1/query"
	u.RawQuery = url.Values{"query": {q}, "time": {strconv.FormatInt(now.Unix(), 10)}}.Encode()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, fmt.Errorf("cannot build the Prometheus request")
	}
	hc := &http.Client{Timeout: 5 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := hc.Do(req)
	if err != nil {
		return nil, fmt.Errorf("Prometheus is unreachable")
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("Prometheus returned HTTP %d", resp.StatusCode)
	}
	var body struct {
		Status   string   `json:"status"`
		Warnings []string `json:"warnings"`
		Data     struct {
			Result []struct {
				Metric map[string]string `json:"metric"`
				Value  [2]any            `json:"value"`
			} `json:"result"`
		} `json:"data"`
	}
	// A partial answer (warnings) could hide the busy GPU.
	if json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&body) != nil || body.Status != "success" || len(body.Warnings) > 0 {
		return nil, fmt.Errorf("Prometheus returned an incomplete or unreadable answer")
	}
	out := map[string]float64{}
	for _, r := range body.Data.Result {
		pod := r.Metric["exported_pod"]
		if pod == "" {
			pod = r.Metric["pod"]
		}
		raw, _ := r.Value[1].(string)
		v, err := strconv.ParseFloat(raw, 64)
		if pod == "" || err != nil || math.IsNaN(v) || v < 0 || v > 100 {
			continue
		}
		out[pod] = math.Max(out[pod], v)
	}
	return out, nil
}

// idleClock reports since when a job has been seen idle without a break, and the annotations that
// record it (to be passed to patchAnnotations). The clock restarts after a gap over maxIdleGap.
func idleClock(ann map[string]string, sinceKey, seenKey string, now time.Time) (time.Time, map[string]string) {
	since, errSince := time.Parse(time.RFC3339, ann[sinceKey])
	seen, errSeen := time.Parse(time.RFC3339, ann[seenKey])
	stamp := now.UTC().Format(time.RFC3339)
	if errSince != nil || errSeen != nil || now.Sub(seen) > maxIdleGap {
		return now, map[string]string{sinceKey: stamp, seenKey: stamp}
	}
	if now.Sub(seen) < time.Minute {
		return since, nil
	}
	return since, map[string]string{seenKey: stamp}
}

// patchAnnotations sets the annotations in set, removing those whose value is empty. It writes
// nothing when the object already matches. Patching refreshes job from the server, so call it
// before or after changing job.Status, not in between.
func patchAnnotations(ctx context.Context, c client.Client, job *gryviav1.GryviaAIJob, set map[string]string) error {
	patch := client.MergeFrom(job.DeepCopy())
	changed := false
	for k, v := range set {
		old, has := job.Annotations[k]
		switch {
		case v == "" && has:
			delete(job.Annotations, k)
			changed = true
		case v != "" && v != old:
			if job.Annotations == nil {
				job.Annotations = map[string]string{}
			}
			job.Annotations[k] = v
			changed = true
		}
	}
	if !changed {
		return nil
	}
	return c.Patch(ctx, job, patch)
}
