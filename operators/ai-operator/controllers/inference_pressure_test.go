// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"math"
	"testing"
	"time"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	appsv1 "k8s.io/api/apps/v1"
	autoscalingv2 "k8s.io/api/autoscaling/v2"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

func proactiveCfg() *sloConfig {
	c := sloCfg()
	c.proactive = true
	c.pressureWindows = 2
	c.waitingPressure, c.kvPressure = 3, 0.85
	return c
}

func TestProactivePressureAndHysteresis(t *testing.T) {
	cfg := proactiveCfg()
	saturated := sloMeasurement{requests: 500, ttft: 0.2, itl: 0.01, errorRate: 0.001,
		waiting: 3, hasWaiting: true, hasKVCache: true, kvCache: 0.84}
	prev := gryviav1.InferenceSLOStatus{FloorReplicas: 3, HealthyWindows: 2}
	first := decideSLO(cfg, saturated, prev, 3, 2, 8)
	if first.floor != 3 || first.pressure != 1 || first.healthy != 0 || first.state != sloStatePressure || first.breached {
		t.Fatalf("first pressure window: %+v", first)
	}
	prev.PressureWindows, prev.HealthyWindows = first.pressure, first.healthy
	second := decideSLO(cfg, saturated, prev, 3, 2, 8)
	if second.floor != 4 || second.pressure != 0 || second.state != sloStateProactive || second.breached {
		t.Fatalf("sustained saturation: %+v", second)
	}
	prev.FloorReplicas = 8
	maxed := decideSLO(cfg, saturated, prev, 8, 2, 8)
	if maxed.floor != 8 || maxed.state != sloStatePressure {
		t.Fatalf("max bound: %+v", maxed)
	}
	// Healthy objectives, but queue pressure below the scale-up threshold
	// still cannot justify scale-down.
	prev = gryviav1.InferenceSLOStatus{FloorReplicas: 4, HealthyWindows: 2, PressureWindows: 1}
	near := saturated
	near.waiting = 1
	near.kvCache = 0.70
	if d := decideSLO(cfg, near, prev, 4, 2, 8); d.floor != 4 || d.healthy != 0 || d.pressure != 0 {
		t.Fatalf("sub-threshold waiting must hold floor: %+v", d)
	}
	near.waiting = 0
	near.kvCache = 0.80
	if d := decideSLO(cfg, near, prev, 4, 2, 8); d.floor != 4 || d.healthy != 0 {
		t.Fatalf("cache deadband must hold floor: %+v", d)
	}
	near.kvCache = 0.50
	near.hasKVCache = false
	if d := decideSLO(cfg, near, prev, 4, 2, 8); d.floor != 4 || d.healthy != 0 {
		t.Fatalf("missing cache must hold floor: %+v", d)
	}
	near.hasKVCache = true
	if d := decideSLO(cfg, near, prev, 4, 2, 8); d.floor != 3 || d.state != sloStateScaledDown {
		t.Fatalf("complete headroom allows scale down: %+v", d)
	}
	quiet := saturated
	quiet.requests = 1
	if d := decideSLO(cfg, quiet, prev, 4, 2, 8); d.floor != 4 || d.healthy != 0 || d.pressure != 0 {
		t.Fatalf("insufficient traffic breaks streaks: %+v", d)
	}
}

func TestProactiveKVOnlyAndExistingBreach(t *testing.T) {
	cfg := proactiveCfg()
	m := sloMeasurement{requests: 500, ttft: 0.2, itl: 0.01, errorRate: 0.001, hasKVCache: true, kvCache: 0.91}
	prev := gryviav1.InferenceSLOStatus{FloorReplicas: 3, PressureWindows: 1}
	if d := decideSLO(cfg, m, prev, 3, 2, 8); d.state != sloStateProactive || d.floor != 4 {
		t.Fatalf("KV-only overload should raise floor: %+v", d)
	}
	m.ttft = 0.8
	prev.PressureWindows = 0
	if d := decideSLO(cfg, m, prev, 3, 2, 8); d.state != sloStateScaledUp || d.floor != 4 || !d.breached {
		t.Fatalf("established breach behavior changed: %+v", d)
	}
	if nextSLOFloor(math.MaxInt32-1, math.MaxInt32-1, 10, math.MaxInt32) != math.MaxInt32 {
		t.Fatal("replica arithmetic overflowed")
	}
}

func TestProactiveCapacityGateAndWindowReset(t *testing.T) {
	clk := newClock()
	prom := newFakeSLOProm(t, clk.Now)
	prom.set(map[string]float64{"requests": 500, "ttft": 0.2, "waiting": 5, "kvCache": 0.96})
	svc := sloSvc()
	svc.Spec.SLO.ProactiveScaleUp = true
	r := &GryviaInferenceServiceReconciler{PrometheusURL: prom.server.URL}
	p := &appsv1.Deployment{
		ObjectMeta: metav1.ObjectMeta{Generation: 2},
		Spec:       appsv1.DeploymentSpec{Replicas: int32Ptr(2)},
		Status:     appsv1.DeploymentStatus{ObservedGeneration: 2, ReadyReplicas: 2, UpdatedReplicas: 2, AvailableReplicas: 2},
	}
	r.reconcileSLO(t.Context(), svc, p, clk.Now())
	if svc.Status.SLO.PressureWindows != 1 || svc.Status.SLO.FloorReplicas != 0 {
		t.Fatalf("first sample %+v", svc.Status.SLO)
	}
	clk.Add(3 * time.Minute) // missed windows invalidate the first streak
	r.reconcileSLO(t.Context(), svc, p, clk.Now())
	if svc.Status.SLO.PressureWindows != 1 || svc.Status.SLO.FloorReplicas != 0 {
		t.Fatalf("missed window did not break streak: %+v", svc.Status.SLO)
	}
	clk.Add(61 * time.Second)
	r.reconcileSLO(t.Context(), svc, p, clk.Now())
	if svc.Status.SLO.State != sloStateProactive || svc.Status.SLO.FloorReplicas != 3 {
		t.Fatalf("proactive floor not raised: %+v", svc.Status.SLO)
	}
	// HPA has not brought the new replica online. Even another two hot
	// windows cannot increase the floor again.
	*p.Spec.Replicas = 3
	for i := 0; i < 2; i++ {
		clk.Add(61 * time.Second)
		r.reconcileSLO(t.Context(), svc, p, clk.Now())
	}
	if svc.Status.SLO.State != sloStateAwaiting || svc.Status.SLO.FloorReplicas != 3 {
		t.Fatalf("floor raced ahead of available capacity: %+v", svc.Status.SLO)
	}
	p.Status.ReadyReplicas, p.Status.UpdatedReplicas, p.Status.AvailableReplicas = 3, 3, 3
	p.Status.ObservedGeneration = 1
	if sloCapacityReady(p, 3) {
		t.Fatal("stale Deployment generation accepted")
	}
	p.Status.ObservedGeneration = 2
	for i := 0; i < 2; i++ {
		clk.Add(61 * time.Second)
		r.reconcileSLO(t.Context(), svc, p, clk.Now())
	}
	if svc.Status.SLO.State != sloStateProactive || svc.Status.SLO.FloorReplicas != 4 {
		t.Fatalf("ready capacity did not resume proactive control: %+v", svc.Status.SLO)
	}
	// A model/policy generation change must not reuse pressure.
	clk.Add(61 * time.Second)
	r.reconcileSLO(t.Context(), svc, p, clk.Now())
	svc.Generation++
	clk.Add(61 * time.Second)
	r.reconcileSLO(t.Context(), svc, p, clk.Now())
	if svc.Status.SLO.PressureWindows != 1 {
		t.Fatalf("generation change reused pressure streak: %+v", svc.Status.SLO)
	}
}

func TestProactiveSettingsValidation(t *testing.T) {
	s := sloSvc()
	s.Spec.SLO.ProactiveScaleUp = true
	cfg, err := sloSettings(s)
	if err != nil || !cfg.proactive || cfg.pressureWindows != 2 || cfg.waitingPressure != 1 || cfg.kvPressure != 0.9 {
		t.Fatalf("defaults: %+v %v", cfg, err)
	}
	for _, mutate := range []func(*gryviav1.InferenceSLO){
		func(s *gryviav1.InferenceSLO) { s.PressureWindows = 1 },
		func(s *gryviav1.InferenceSLO) { s.PressureWindows = 11 },
		func(s *gryviav1.InferenceSLO) { s.QueuePressureThreshold = -1 },
		func(s *gryviav1.InferenceSLO) { s.KVCachePressurePercent = 101 },
	} {
		x := s.DeepCopy()
		mutate(x.Spec.SLO)
		if _, err := sloSettings(x); err == nil {
			t.Fatal("invalid policy accepted")
		}
	}
}

func TestInferenceTokenAndPressureTargets(t *testing.T) {
	config := &gryviav1.AutoscalingConfig{
		TargetGPUUtilization: 70, TargetRequestsPerSecond: 10,
		TargetPromptTokensPerSecond: 400, TargetGenerationTokensPerSecond: 100,
		TargetConcurrentRequests: 12, TargetWaitingRequests: 2, TargetKVCacheUtilization: 75,
	}
	metrics, err := inferenceHPAMetrics(config)
	if err != nil || len(metrics) != 7 {
		t.Fatalf("metrics %+v err %v", metrics, err)
	}
	expected := map[string]int64{InferenceGPUMetric: 70, InferenceRPSMetric: 10,
		InferencePromptRateMetric: 400, InferenceGenerationRateMetric: 100,
		InferenceConcurrentMetric: 12, InferenceWaitingMetric: 2, InferenceKVCacheMetric: 75}
	for _, m := range metrics {
		if m.Type != autoscalingv2.PodsMetricSourceType || m.Pods == nil || m.Pods.Target.AverageValue == nil ||
			m.Pods.Target.AverageValue.Value() != expected[m.Pods.Metric.Name] {
			t.Fatalf("unexpected metric %+v", m)
		}
		delete(expected, m.Pods.Metric.Name)
	}
	if len(expected) != 0 {
		t.Fatalf("missing metrics: %v", expected)
	}
	for _, bad := range []gryviav1.AutoscalingConfig{
		{TargetPromptTokensPerSecond: -1}, {TargetGenerationTokensPerSecond: -1},
		{TargetConcurrentRequests: -1}, {TargetWaitingRequests: -1},
		{TargetKVCacheUtilization: -1}, {TargetKVCacheUtilization: 101},
	} {
		if _, err := inferenceHPAMetrics(&bad); err == nil {
			t.Fatalf("invalid metric accepted: %+v", bad)
		}
	}
}

func TestStableOnlySLOEngineLabels(t *testing.T) {
	svc := sloSvc()
	r := &GryviaInferenceServiceReconciler{}
	// Explicit image bypasses registry lookup. Both tracks keep their routing labels.
	svc.Spec.Image = "test:v1"
	stable, err := r.buildDeployment(svc, nil, "stable", trackStable, "v1", 2)
	if err != nil {
		t.Fatal(err)
	}
	canary, err := r.buildDeployment(svc, nil, "canary", trackCanary, "v2", 1)
	if err != nil {
		t.Fatal(err)
	}
	if stable.Spec.Template.Labels[labelJob] != svc.Name ||
		canary.Spec.Template.Labels[labelJob] != "" ||
		canary.Spec.Template.Labels[labelTrack] != trackCanary {
		t.Fatalf("engine SLO label leaks across tracks: stable=%v canary=%v", stable.Spec.Template.Labels, canary.Spec.Template.Labels)
	}
}

func TestProactivePressureRequiresCurrentWindowTelemetry(t *testing.T) {
	clk := newClock()
	prom := newFakeSLOProm(t, clk.Now)
	prom.set(map[string]float64{"requests": 500, "ttft": 0.2, "itl": 0.01, "errorRate": 0.01, "waiting": 5, "kvCache": 0.95})
	// 45 seconds is within the legacy 90s freshness limit but outside a
	// 30s proactive window. It must not count as an independent observation.
	prom.age["waiting"], prom.age["kvCache"] = 45, 45
	cfg := proactiveCfg()
	cfg.window = 30 * time.Second
	svc := sloSvc()
	m, err := measureSLO(t.Context(), prom.server.URL, svc, cfg, clk.Now())
	if err != nil || m.hasWaiting || m.hasKVCache {
		t.Fatalf("old pressure reused: %+v %v", m, err)
	}
	prom.age["waiting"], prom.age["kvCache"] = 15, 15
	m, err = measureSLO(t.Context(), prom.server.URL, svc, cfg, clk.Now())
	if err != nil || !m.hasWaiting || !m.hasKVCache {
		t.Fatalf("fresh pressure rejected: %+v %v", m, err)
	}
	prom.set(map[string]float64{"kvCache": 1.5, "errorRate": 1.2})
	if _, err := measureSLO(t.Context(), prom.server.URL, svc, cfg, clk.Now()); err == nil {
		t.Fatal("impossible error ratio accepted")
	}
	prom.set(map[string]float64{"errorRate": 0.01})
	m, err = measureSLO(t.Context(), prom.server.URL, svc, cfg, clk.Now())
	if err != nil || m.hasKVCache || !m.hasWaiting {
		t.Fatalf("invalid KV occupancy not isolated: %+v %v", m, err)
	}
}

func TestInferenceExtendedHPAReconcile(t *testing.T) {
	svc := newInfer("chat", func(s *gryviav1.GryviaInferenceService) {
		s.Spec.Autoscaling = &gryviav1.AutoscalingConfig{Enabled: true, MinReplicas: 2, MaxReplicas: 8,
			TargetGenerationTokensPerSecond: 100, TargetKVCacheUtilization: 75}
	})
	c := mlClient(svc)
	r := newInferReconciler(c, newClock())
	reconcileOnce(t, r, "ns", "chat")
	h := &autoscalingv2.HorizontalPodAutoscaler{}
	mustGet(t, c, "ns", inferHPAName(svc), h)
	if len(h.Spec.Metrics) != 2 || h.Spec.Metrics[0].Pods == nil || h.Spec.Metrics[1].Pods == nil ||
		h.Spec.Metrics[0].Pods.Metric.Name != InferenceGenerationRateMetric ||
		h.Spec.Metrics[1].Pods.Metric.Name != InferenceKVCacheMetric ||
		*h.Spec.MinReplicas != 2 || h.Spec.MaxReplicas != 8 ||
		h.Spec.ScaleTargetRef.Name != inferPrimaryName(svc) {
		t.Fatalf("extended targets not applied to stable HPA: %+v", h.Spec)
	}
}
