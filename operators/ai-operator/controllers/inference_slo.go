// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"math"
	"strconv"
	"strings"
	"time"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	appsv1 "k8s.io/api/apps/v1"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

const (
	ConditionSLO = "SLOControl"
	labelJob     = "gryvia.io/job"

	sloStateHealthy      = "Healthy"
	sloStateBreached     = "Breached"
	sloStateScaledUp     = "ScaledUp"
	sloStateScaledDown   = "ScaledDown"
	sloStateLowTraffic   = "InsufficientTraffic"
	sloStateUnknown      = "Unknown"
	sloStatePressure     = "Pressure"
	sloStateProactive    = "ProactiveScaledUp"
	sloStateAwaiting     = "AwaitingCapacity"
	sloKVCacheOverloaded = 0.9
	// Engine gauges come from the collector (15 s scrape) through Prometheus; older samples are treated as missing.
	sloMaxSampleAge = 90.0
)

type sloConfig struct {
	ttft, itl                   float64 // seconds; 0 = no objective
	maxErr                      *float64
	minRequests                 float64
	window                      time.Duration
	step                        int32
	downAfter                   int32
	job                         string
	proactive                   bool
	pressureWindows             int32
	waitingPressure, kvPressure float64
}

type sloMeasurement struct {
	requests, errorRate, ttft, itl float64
	waiting, kvCache               float64
	hasWaiting, hasKVCache         bool
}

func (m sloMeasurement) overload() (overloaded, known bool) {
	if m.hasWaiting && m.waiting > 0 {
		return true, true
	}
	if m.hasKVCache && m.kvCache >= sloKVCacheOverloaded {
		return true, true
	}
	return false, m.hasWaiting || m.hasKVCache
}

type sloDecision struct {
	floor, healthy, pressure int32
	state, msg               string
	breached                 bool
}

func sloActive(svc *gryviav1.GryviaInferenceService) bool {
	return svc.Spec.SLO != nil && svc.Spec.SLO.Enabled
}

func sloMetricsJob(svc *gryviav1.GryviaInferenceService) string {
	if svc.Spec.SLO != nil && svc.Spec.SLO.MetricsJob != "" {
		return svc.Spec.SLO.MetricsJob
	}
	return svc.Name
}

func sloSettings(svc *gryviav1.GryviaInferenceService) (*sloConfig, error) {
	s := svc.Spec.SLO
	cfg := &sloConfig{
		ttft: float64(s.MaxTTFTMilliseconds) / 1000, itl: float64(s.MaxInterTokenMilliseconds) / 1000, maxErr: s.MaxErrorRate,
		minRequests: 100, window: 60 * time.Second, step: 1, downAfter: 10, job: sloMetricsJob(svc),
	}
	cfg.proactive = s.ProactiveScaleUp
	cfg.pressureWindows, cfg.waitingPressure, cfg.kvPressure = 2, 1, 0.9
	if s.PressureWindows != 0 {
		if s.PressureWindows < 2 || s.PressureWindows > 10 {
			return nil, fmt.Errorf("spec.slo.pressureWindows must be 2-10")
		}
		cfg.pressureWindows = s.PressureWindows
	}
	if s.QueuePressureThreshold != 0 {
		if s.QueuePressureThreshold < 1 {
			return nil, fmt.Errorf("spec.slo.queuePressureThreshold must be positive")
		}
		cfg.waitingPressure = float64(s.QueuePressureThreshold)
	}
	if s.KVCachePressurePercent != 0 {
		if s.KVCachePressurePercent < 20 || s.KVCachePressurePercent > 100 {
			return nil, fmt.Errorf("spec.slo.kvCachePressurePercent must be 20-100")
		}
		cfg.kvPressure = float64(s.KVCachePressurePercent) / 100
	}
	if s.MaxTTFTMilliseconds < 0 || s.MaxInterTokenMilliseconds < 0 {
		return nil, fmt.Errorf("latency objectives must be non-negative")
	}
	if cfg.ttft <= 0 && cfg.itl <= 0 && cfg.maxErr == nil {
		return nil, fmt.Errorf("spec.slo needs at least one of maxTTFTMilliseconds, maxInterTokenMilliseconds or maxErrorRate")
	}
	if cfg.maxErr != nil && (math.IsNaN(*cfg.maxErr) || math.IsInf(*cfg.maxErr, 0) || *cfg.maxErr < 0 || *cfg.maxErr > 1) {
		return nil, fmt.Errorf("spec.slo.maxErrorRate must be between 0 and 1")
	}
	if s.MinRequests > 0 {
		cfg.minRequests = float64(s.MinRequests)
	}
	if s.WindowSeconds > 0 {
		cfg.window = time.Duration(min(max(s.WindowSeconds, 30), 600)) * time.Second
	}
	if s.ScaleUpStep > 0 {
		cfg.step = min(s.ScaleUpStep, 10)
	}
	if s.ScaleDownAfterWindows > 0 {
		cfg.downAfter = min(max(s.ScaleDownAfterWindows, 3), 1000)
	}
	return cfg, nil
}

// sloFloor is the HPA minimum: the spec minimum, raised to the SLO floor while SLO control holds one.
func sloFloor(svc *gryviav1.GryviaInferenceService, lo, hi int32) int32 {
	if !sloActive(svc) || svc.Status.SLO == nil || svc.Status.SLO.FloorReplicas <= lo {
		return lo
	}
	return min(svc.Status.SLO.FloorReplicas, hi)
}

// decideSLO evaluates one window. Legacy mode raises the floor only on breach plus overload.
// Proactive mode can also raise it after sustained pressure and requires measured headroom
// for a decrease. Low traffic never changes the floor.
func decideSLO(cfg *sloConfig, m sloMeasurement, prev gryviav1.InferenceSLOStatus, observed, lo, hi int32) sloDecision {
	cur := min(max(prev.FloorReplicas, lo), hi)
	d := sloDecision{floor: cur, healthy: prev.HealthyWindows}
	if m.requests < cfg.minRequests {
		if cfg.proactive {
			d.healthy = 0
		}
		d.state = sloStateLowTraffic
		d.msg = fmt.Sprintf("%.0f requests in the window, %.0f needed; floor held at %d", m.requests, cfg.minRequests, cur)
		return d
	}
	var breaches, measured []string
	if cfg.maxErr != nil {
		measured = append(measured, fmt.Sprintf("error rate %.4f (max %.4f)", m.errorRate, *cfg.maxErr))
		if m.errorRate > *cfg.maxErr {
			breaches = append(breaches, "error rate")
		}
	}
	if cfg.ttft > 0 {
		measured = append(measured, fmt.Sprintf("TTFT p99 %.0fms (max %.0fms)", m.ttft*1000, cfg.ttft*1000))
		if m.ttft > cfg.ttft {
			breaches = append(breaches, "TTFT")
		}
	}
	if cfg.itl > 0 {
		measured = append(measured, fmt.Sprintf("ITL p99 %.0fms (max %.0fms)", m.itl*1000, cfg.itl*1000))
		if m.itl > cfg.itl {
			breaches = append(breaches, "ITL")
		}
	}
	summary := strings.Join(measured, ", ")
	if len(breaches) == 0 {
		if cfg.proactive {
			saturated := (m.hasWaiting && m.waiting >= cfg.waitingPressure) ||
				(m.hasKVCache && m.kvCache >= cfg.kvPressure)
			if saturated {
				d.healthy = 0
				d.pressure = min(max(prev.PressureWindows, 0), cfg.pressureWindows-1) + 1
				d.state = sloStatePressure
				d.msg = fmt.Sprintf("%s; saturation %d/%d windows, floor held at %d", summary, d.pressure, cfg.pressureWindows, cur)
				if d.pressure >= cfg.pressureWindows {
					target := nextSLOFloor(cur, observed, cfg.step, hi)
					if target > cur {
						d.floor, d.pressure, d.state = target, 0, sloStateProactive
						d.msg = fmt.Sprintf("%s; sustained saturation before SLO breach, floor raised to %d", summary, target)
					} else {
						d.msg = fmt.Sprintf("%s; saturation at maxReplicas %d", summary, hi)
					}
				}
				return d
			}
			// Downscale needs complete evidence of headroom, with hysteresis
			// on cache occupancy. Missing telemetry cannot establish headroom.
			if !m.hasWaiting || !m.hasKVCache || m.waiting > 0 || m.kvCache >= cfg.kvPressure-0.10 {
				d.healthy = 0
				d.state = sloStatePressure
				d.msg = fmt.Sprintf("%s; headroom not confirmed, floor held at %d", summary, cur)
				return d
			}
		}
		d.state, d.healthy = sloStateHealthy, min(max(prev.HealthyWindows, 0), math.MaxInt32-1)+1
		d.msg = summary
		if d.healthy >= cfg.downAfter && cur > lo {
			d.floor, d.healthy, d.state = cur-1, 0, sloStateScaledDown
			d.msg = fmt.Sprintf("%s; %d healthy windows, floor lowered to %d", summary, cfg.downAfter, d.floor)
		}
		return d
	}
	d.breached, d.healthy, d.state = true, 0, sloStateBreached
	overloaded, known := m.overload()
	switch {
	case !known:
		d.msg = fmt.Sprintf("%s breached (%s); no queue or KV cache metrics to confirm overload, floor held at %d", strings.Join(breaches, ", "), summary, cur)
	case !overloaded:
		d.msg = fmt.Sprintf("%s breached (%s) but the engine is not overloaded; more replicas would not help, floor held at %d", strings.Join(breaches, ", "), summary, cur)
	default:
		target := nextSLOFloor(cur, observed, cfg.step, hi)
		if target <= cur {
			d.msg = fmt.Sprintf("%s breached (%s) and overloaded, already at maxReplicas %d", strings.Join(breaches, ", "), summary, hi)
			return d
		}
		d.floor, d.state = target, sloStateScaledUp
		d.msg = fmt.Sprintf("%s breached (%s) and overloaded; floor raised to %d", strings.Join(breaches, ", "), summary, target)
	}
	return d
}

// Use widened arithmetic so extremely large configured replica bounds cannot wrap.
func nextSLOFloor(cur, observed, step, hi int32) int32 {
	return int32(min(int64(max(cur, observed))+int64(step), int64(hi)))
}

// A second floor increase must wait until the previous capacity and rollout
// are actually available. HPA remains the sole Deployment replica writer.
func sloCapacityReady(primary *appsv1.Deployment, floor int32) bool {
	if primary == nil || primary.Spec.Replicas == nil || primary.Status.ObservedGeneration < primary.Generation {
		return false
	}
	desired := max(*primary.Spec.Replicas, floor)
	return primary.Status.ReadyReplicas >= desired && primary.Status.UpdatedReplicas >= desired &&
		primary.Status.AvailableReplicas >= desired
}

func sloQueries(svc *gryviav1.GryviaInferenceService, cfg *sloConfig) map[string]string {
	w := strconv.Itoa(int(cfg.window.Seconds())) + "s"
	proxy := fmt.Sprintf("namespace=%s,inference=%s,track=%q", strconv.Quote(svc.Namespace), strconv.Quote(svc.Name), trackStable)
	engine := fmt.Sprintf("namespace=%s,job=%s", strconv.Quote(svc.Namespace), strconv.Quote(cfg.job))
	requests := "gryvia_inference_requests_total{" + proxy + "}"
	count := "sum(increase(" + requests + "[" + w + "]))"
	return map[string]string{
		"requests":       count,
		"requestsFresh":  "min(timestamp(" + requests + "))",
		"errorRate":      "sum(increase(gryvia_inference_errors_total{" + proxy + "}[" + w + "])) / (" + count + ")",
		"ttft":           "max(gryvia_inference_latency_seconds{" + engine + `,metric="ttft_p99"})`,
		"ttftFresh":      "min(timestamp(gryvia_inference_latency_seconds{" + engine + `,metric="ttft_p99"}))`,
		"itl":            "max(gryvia_inference_latency_seconds{" + engine + `,metric="itl_p99"})`,
		"itlFresh":       "min(timestamp(gryvia_inference_latency_seconds{" + engine + `,metric="itl_p99"}))`,
		"waiting":        "sum(gryvia_inference_requests{" + engine + `,state="waiting"})`,
		"waitingFresh":   "min(timestamp(gryvia_inference_requests{" + engine + `,state="waiting"}))`,
		"kvCache":        "max(gryvia_inference_kv_cache_usage_ratio{" + engine + "})",
		"kvCacheFresh":   "min(timestamp(gryvia_inference_kv_cache_usage_ratio{" + engine + "}))",
		"errorRateFresh": "min(timestamp(gryvia_inference_errors_total{" + proxy + "}))",
	}
}

// measureSLO reads one window. Every configured objective needs a fresh sample; overload signals are optional.
func measureSLO(ctx context.Context, endpoint string, svc *gryviav1.GryviaInferenceService, cfg *sloConfig, now time.Time) (sloMeasurement, error) {
	q := sloQueries(svc, cfg)
	nowUnix := float64(now.UnixNano()) / 1e9
	fresh := func(name string) (float64, error) {
		v, err := prometheusSample(ctx, endpoint, q[name], now)
		if err != nil {
			return 0, fmt.Errorf("%s: %v", name, err)
		}
		stamp, err := prometheusSample(ctx, endpoint, q[name+"Fresh"], now)
		if err != nil {
			return 0, fmt.Errorf("%s: %v", name, err)
		}
		age := nowUnix - stamp
		if age < -1 || age > sloMaxSampleAge {
			return 0, fmt.Errorf("%s: newest sample is %.0fs old", name, age)
		}
		// A pressure streak must not reuse the same old engine gauge in
		// adjacent short evaluation windows.
		if cfg.proactive && (name == "waiting" || name == "kvCache") && (age >= cfg.window.Seconds() || age < 0) {
			return 0, fmt.Errorf("%s: no current-window pressure sample", name)
		}
		return v, nil
	}
	var m sloMeasurement
	var err error
	if m.requests, err = fresh("requests"); err != nil {
		return m, err
	}
	if m.requests < 0 {
		return m, fmt.Errorf("requests: negative counter increase")
	}
	if m.requests < cfg.minRequests {
		return m, nil
	}
	if cfg.maxErr != nil {
		if m.errorRate, err = fresh("errorRate"); err != nil {
			return m, err
		}
	}
	if cfg.ttft > 0 {
		if m.ttft, err = fresh("ttft"); err != nil {
			return m, err
		}
	}
	if cfg.itl > 0 {
		if m.itl, err = fresh("itl"); err != nil {
			return m, err
		}
	}
	if m.errorRate < 0 || m.errorRate > 1 || m.ttft < 0 || m.itl < 0 {
		return m, fmt.Errorf("objective sample outside physical range")
	}
	if v, e := fresh("waiting"); e == nil && v >= 0 {
		m.waiting, m.hasWaiting = v, true
	}
	if v, e := fresh("kvCache"); e == nil && v >= 0 && v <= 1 {
		m.kvCache, m.hasKVCache = v, true
	}
	return m, nil
}

// reconcileSLO evaluates spec.slo once per window and records the floor that reconcileHPA applies. It returns how
// long until the next window is due (0 when SLO control is off).
func (r *GryviaInferenceServiceReconciler) reconcileSLO(ctx context.Context, svc *gryviav1.GryviaInferenceService, primary *appsv1.Deployment, now time.Time) time.Duration {
	if !sloActive(svc) {
		svc.Status.SLO = nil
		removeCondition(&svc.Status.Conditions, ConditionSLO)
		return 0
	}
	off := func(reason, msg string) time.Duration {
		svc.Status.SLO = &gryviav1.InferenceSLOStatus{State: sloStateUnknown, Message: msg}
		setCondition(&svc.Status.Conditions, svc.Generation, ConditionSLO, metav1.ConditionFalse, reason, msg)
		return 0
	}
	cfg, err := sloSettings(svc)
	if err != nil {
		return off("InvalidConfig", err.Error())
	}
	if scaleToZeroEnabled(svc) {
		return off("ScaleToZero", "SLO control is not applied together with scaleToZero")
	}
	if !autoscalingEnabled(svc) {
		return off("RequiresAutoscaling", "SLO control raises the HPA minimum; enable spec.autoscaling")
	}
	lo, hi, ok := autoscalingRange(svc)
	if !ok {
		return off("RequiresAutoscaling", "SLO control needs a valid autoscaling range")
	}
	if svc.Status.SLO == nil {
		svc.Status.SLO = &gryviav1.InferenceSLOStatus{}
	}
	st := svc.Status.SLO
	if !cfg.proactive {
		st.PressureWindows = 0
	} else if cond := meta.FindStatusCondition(svc.Status.Conditions, ConditionSLO); cond != nil && cond.ObservedGeneration != svc.Generation {
		// Pressure/healthy streaks cannot carry across policy or model changes.
		st.PressureWindows, st.HealthyWindows, st.LastEvaluated = 0, 0, nil
	}
	if r.PrometheusURL == "" {
		st.PressureWindows, st.HealthyWindows = 0, 0
		st.State, st.Message = sloStateUnknown, "Set the operator inference-prometheus-url to enable SLO control"
		setCondition(&svc.Status.Conditions, svc.Generation, ConditionSLO, metav1.ConditionUnknown, "NotConfigured", st.Message)
		return 0
	}
	if cfg.proactive && st.LastEvaluated != nil &&
		(now.Before(st.LastEvaluated.Time) || now.Sub(st.LastEvaluated.Time) >= 2*cfg.window) {
		// A missed window or backwards clock breaks a consecutive streak.
		st.PressureWindows, st.HealthyWindows, st.LastEvaluated = 0, 0, nil
	}
	if st.LastEvaluated != nil {
		if wait := st.LastEvaluated.Add(cfg.window).Sub(now); wait > 0 {
			return wait
		}
	}
	st.LastEvaluated = &metav1.Time{Time: now}
	m, err := measureSLO(ctx, r.PrometheusURL, svc, cfg, now)
	if err != nil {
		st.State, st.HealthyWindows, st.PressureWindows = sloStateUnknown, 0, 0
		st.Message = fmt.Sprintf("metrics unavailable, floor held: %v", err)
		setCondition(&svc.Status.Conditions, svc.Generation, ConditionSLO, metav1.ConditionUnknown, "MetricsUnavailable", st.Message)
		return cfg.window
	}
	observed := int32(0)
	if primary != nil {
		observed = primary.Status.ReadyReplicas
	}
	d := decideSLO(cfg, m, *st, observed, lo, hi)
	if cfg.proactive {
		current := min(max(st.FloorReplicas, lo), hi)
		if d.floor != current && !sloCapacityReady(primary, current) {
			d.floor, d.pressure, d.healthy, d.state = current, 0, 0, sloStateAwaiting
			d.msg = fmt.Sprintf("waiting for current replica capacity or rollout; floor held at %d", current)
		}
	}
	st.State, st.HealthyWindows, st.PressureWindows, st.Message = d.state, d.healthy, d.pressure, d.msg
	st.FloorReplicas = d.floor
	if d.floor <= lo {
		st.FloorReplicas = 0
	}
	if d.breached {
		st.Breaches++
	}
	status := metav1.ConditionTrue
	if d.breached {
		status = metav1.ConditionFalse
	} else if cfg.proactive && (d.state == sloStatePressure || d.state == sloStateAwaiting || d.state == sloStateLowTraffic) {
		status = metav1.ConditionUnknown
	}
	setCondition(&svc.Status.Conditions, svc.Generation, ConditionSLO, status, d.state, d.msg)
	return cfg.window
}
