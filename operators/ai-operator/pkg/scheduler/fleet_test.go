// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
)

func fleetNode(t *testing.T, name string, o FleetObservation) corev1.Node {
	t.Helper()
	n := scoreNode(name, nil)
	n.Status.Allocatable = corev1.ResourceList{NVIDIADevice: resource.MustParse("2")}
	b, err := json.Marshal(o)
	if err != nil {
		t.Fatal(err)
	}
	n.Annotations = map[string]string{AnnotationFleetObservation: string(b)}
	return n
}

func TestFleetScoringAndFreshness(t *testing.T) {
	now := time.Now()
	job := scoreJob(1, "", "")
	job.Annotations = map[string]string{AnnotationFleetPlacement: "true", AnnotationFleetMemory: "32000", AnnotationFleetPower: "200"}
	p, err := ParseFleetPolicy(job)
	if err != nil {
		t.Fatal(err)
	}
	o := FleetObservation{Resource: string(NVIDIADevice), ObservedAt: now, Devices: 2, MinFreeMiB: 48000,
		MaxTemperatureC: 45, MaxPowerW: 150, TotalPowerW: 280}
	good := fleetNode(t, "healthy", o)
	o.MinFreeMiB, o.MaxTemperatureC, o.MaxPowerW, o.TotalPowerW, o.FailedDevices = 10000, 95, 250, 490, 1
	bad := fleetNode(t, "hot", o)
	if a, b := FleetScore(good, p, now), FleetScore(bad, p, now); a <= 0 || b >= 0 {
		t.Fatalf("expected preference and avoidance: %d %d", a, b)
	}
	o.ObservedAt = now.Add(-3 * time.Minute)
	stale := fleetNode(t, "stale", o)
	if got := FleetScore(stale, p, now); got != 0 {
		t.Fatalf("stale adjusted score %d", got)
	}
	good.Labels["nvidia.com/gpu.replicas"] = "2"
	if got := FleetScore(good, p, now); got != 0 {
		t.Fatalf("shared GPU score %d", got)
	}
	delete(good.Labels, "nvidia.com/gpu.replicas")
	good.Annotations[AnnotationFleetObservation] = strings.Replace(good.Annotations[AnnotationFleetObservation], "\"failedDevices\":0", "\"failedDevices\":null", 1)
	if _, valid := ReadFleetObservation(good, now); valid {
		t.Fatal("null field accepted")
	}
	if got := FleetScore(bad, FleetPolicy{}, now); got != 0 {
		t.Fatalf("disabled adjusted score %d", got)
	}
}

func TestFleetPolicyValidation(t *testing.T) {
	job := scoreJob(1, "", "")
	for _, a := range []map[string]string{
		{AnnotationFleetPlacement: "yes"},
		{AnnotationFleetMemory: "1024"},
		{AnnotationFleetPlacement: "true", AnnotationFleetTemperature: "151"},
		{AnnotationFleetPlacement: "true", AnnotationFleetPower: "-1"},
		{AnnotationFleetPlacement: "true", AnnotationPlacementStrategy: StrategyFragmentation},
		{AnnotationFleetPlacement: "true", AnnotationAcceleratorResource: string(AMDDevice)},
	} {
		job.Annotations = a
		if ValidateFleet(job) == nil {
			t.Fatalf("accepted invalid policy %v", a)
		}
	}
}

func TestFleetScoreIntegrated(t *testing.T) {
	job := scoreJob(1, "", "")
	job.Annotations = map[string]string{AnnotationFleetPlacement: "true", AnnotationFleetMemory: "32000"}
	o := FleetObservation{Resource: string(NVIDIADevice), ObservedAt: time.Now(), Devices: 2, MinFreeMiB: 48000,
		MaxTemperatureC: 45, MaxPowerW: 150, TotalPowerW: 280}
	good := fleetNode(t, "good", o)
	o.MinFreeMiB, o.MaxTemperatureC, o.FailedDevices = 10000, 95, 1
	bad := fleetNode(t, "bad", o)
	if got := delta(t, job, bad, good, nil); got <= 0 {
		t.Fatalf("fleet score not integrated: %d", got)
	}
	if availableJobGPUs(good, job, nil) != availableJobGPUs(bad, job, nil) {
		t.Fatal("telemetry must not alter capacity accounting")
	}
}
