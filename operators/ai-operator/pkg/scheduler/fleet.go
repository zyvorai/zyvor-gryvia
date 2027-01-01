// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
	"time"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	corev1 "k8s.io/api/core/v1"
)

const (
	AnnotationFleetPlacement   = "gryvia.io/fleet-placement"
	AnnotationFleetObservation = "gryvia.io/gpu-fleet-observation"
	AnnotationFleetMemory      = "gryvia.io/fleet-min-free-memory-mib"
	AnnotationFleetTemperature = "gryvia.io/fleet-max-temperature-c"
	AnnotationFleetPower       = "gryvia.io/fleet-max-power-w"
)

// FleetObservation mirrors the versionless, atomic GPU operator annotation.
// It deliberately describes physical whole NVIDIA devices only.
type FleetObservation struct {
	Resource        string    `json:"resource"`
	ObservedAt      time.Time `json:"observedAt"`
	Devices         int       `json:"devices"`
	MinFreeMiB      int       `json:"minFreeMiB"`
	MaxTemperatureC int       `json:"maxTemperatureC"`
	MaxPowerW       int       `json:"maxPowerW"`
	TotalPowerW     int       `json:"totalPowerW"`
	DegradedDevices int       `json:"degradedDevices"`
	FailedDevices   int       `json:"failedDevices"`
}

type FleetPolicy struct {
	Enabled                                bool
	MinFreeMiB, MaxTemperatureC, MaxPowerW int
}

func ParseFleetPolicy(job *gryviav1.GryviaAIJob) (FleetPolicy, error) {
	a := job.Annotations
	p := FleetPolicy{Enabled: a[AnnotationFleetPlacement] == "true", MaxTemperatureC: 80}
	if value := a[AnnotationFleetPlacement]; value != "" && value != "true" && value != "false" {
		return p, fmt.Errorf("%s must be true or false", AnnotationFleetPlacement)
	}
	for _, f := range []struct {
		key    string
		max    int
		target *int
	}{
		{AnnotationFleetMemory, 1 << 22, &p.MinFreeMiB},
		{AnnotationFleetTemperature, 150, &p.MaxTemperatureC},
		{AnnotationFleetPower, 3000, &p.MaxPowerW},
	} {
		if raw := a[f.key]; raw != "" {
			n, err := strconv.Atoi(raw)
			if !p.Enabled || err != nil || n < 1 || n > f.max {
				return p, fmt.Errorf("%s requires fleet-placement=true and an integer in 1..%d", f.key, f.max)
			}
			*f.target = n
		}
	}
	if p.Enabled && (UsesDRA(job) || AcceleratorResource(job) != NVIDIADevice ||
		GPUsPerPlacedNode(job) <= 0 || a[AnnotationGPUShare] != "" ||
		a[AnnotationPlacementStrategy] == StrategyCompact || a[AnnotationPlacementStrategy] == StrategyFragmentation) {
		return p, fmt.Errorf("fleet placement requires built-in whole NVIDIA GPU placement without sharing, DRA, compact or fragmentation ranking")
	}
	return p, nil
}

func ValidateFleet(job *gryviav1.GryviaAIJob) error {
	_, err := ParseFleetPolicy(job)
	return err
}

// ReadFleetObservation rejects missing fields (even those whose valid value is
// zero), stale or impossible observations, and a changed device configuration.
func ReadFleetObservation(node corev1.Node, now time.Time) (FleetObservation, bool) {
	var o FleetObservation
	raw := node.Annotations[AnnotationFleetObservation]
	if len(raw) == 0 || len(raw) > 4096 {
		return o, false
	}
	var fields map[string]json.RawMessage
	if json.Unmarshal([]byte(raw), &fields) != nil {
		return o, false
	}
	for _, k := range []string{"resource", "observedAt", "devices", "minFreeMiB", "maxTemperatureC", "maxPowerW", "totalPowerW", "degradedDevices", "failedDevices"} {
		if v, ok := fields[k]; !ok || string(v) == "null" {
			return o, false
		}
	}
	if json.Unmarshal([]byte(raw), &o) != nil {
		return o, false
	}
	q, ok := node.Status.Allocatable[NVIDIADevice]
	if !ok || o.Resource != string(NVIDIADevice) || o.Devices < 1 || o.Devices > 1024 || q.Value() != int64(o.Devices) ||
		o.ObservedAt.IsZero() || o.ObservedAt.After(now) || now.Sub(o.ObservedAt) > 2*time.Minute ||
		o.MinFreeMiB < 0 || o.MinFreeMiB > 1<<22 || o.MaxTemperatureC < 1 || o.MaxTemperatureC > 150 ||
		o.MaxPowerW < 0 || o.MaxPowerW > 3000 || o.TotalPowerW < o.MaxPowerW || o.TotalPowerW > o.MaxPowerW*o.Devices ||
		o.DegradedDevices < 0 || o.FailedDevices < 0 || o.DegradedDevices > o.Devices || o.FailedDevices > o.Devices-o.DegradedDevices {
		return o, false
	}
	if sharing := node.Labels["gryvia.io/gpu-sharing"]; sharing != "" && sharing != "none" {
		return o, false
	}
	if replicas := node.Labels["nvidia.com/gpu.replicas"]; replicas != "" && replicas != "1" {
		return o, false
	}
	if strategy := node.Labels["nvidia.com/mig.strategy"]; strategy != "" && strategy != "none" {
		return o, false
	}
	for resource := range node.Status.Allocatable {
		if strings.HasPrefix(string(resource), "nvidia.com/mig-") {
			return o, false
		}
	}
	return o, true
}

// FleetScore is a bounded advisory adjustment. Unknown data is neutral, known
// threshold violations are penalized, and healthy cool headroom is preferred.
// Power is instantaneous draw, not a prediction of job energy consumption.
func FleetScore(node corev1.Node, p FleetPolicy, now time.Time) int {
	if !p.Enabled {
		return 0
	}
	o, ok := ReadFleetObservation(node, now)
	if !ok {
		return 0
	}
	score := 20
	if o.FailedDevices > 0 {
		score -= 100
	} else if o.DegradedDevices > 0 {
		score -= 45
	}
	if o.MinFreeMiB < p.MinFreeMiB {
		score -= 40
	}
	if o.MaxTemperatureC > p.MaxTemperatureC {
		score -= 30
	}
	if p.MaxPowerW > 0 && o.MaxPowerW > p.MaxPowerW {
		score -= 25
	}
	// Modest smooth bonuses within the bounds.
	score += (150 - o.MaxTemperatureC) / 15
	score += (3000 - o.TotalPowerW/o.Devices) / 300
	return score
}
