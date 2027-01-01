// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package discovery

import (
	"math"
	"strconv"
	"strings"
	"time"
)

// FleetAnnotation is a single atomic measurement, independent from legacy
// status and utilization labels. Values are conservative across physical GPUs.
const FleetAnnotation = "gryvia.io/gpu-fleet-observation"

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

// FleetSnapshot accepts only complete, uniquely identified physical-device
// readings. A partial scrape, MIG sample, duplicate or out-of-range DCGM
// sentinel cannot masquerade as a healthy zero-valued observation.
func FleetSnapshot(raw string, observed time.Time) *FleetObservation {
	type device struct {
		index  string
		values map[string]float64
	}
	devices := map[string]*device{}
	indices := map[string]string{}
	for _, line := range strings.Split(raw, "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		name, labels, value, ok := parseSample(line)
		if !ok {
			for _, metric := range []string{"DCGM_FI_DEV_GPU_TEMP", "DCGM_FI_DEV_FB_FREE", "DCGM_FI_DEV_POWER_USAGE"} {
				if strings.HasPrefix(line, metric+"{") || strings.HasPrefix(line, metric+" ") {
					return nil
				}
			}
			continue
		}
		switch name {
		case "DCGM_FI_DEV_GPU_TEMP", "DCGM_FI_DEV_FB_FREE", "DCGM_FI_DEV_POWER_USAGE":
		default:
			continue
		}
		if labels["GPU_I_ID"] != "" || labels["GPU_I_PROFILE"] != "" || strings.HasPrefix(labels["UUID"], "MIG-") {
			return nil
		}
		uuid, index := labels["UUID"], labels["gpu"]
		idx, err := strconv.Atoi(index)
		if !strings.HasPrefix(uuid, "GPU-") || err != nil || idx < 0 || idx > 1023 || len(uuid) > 128 {
			return nil
		}
		index = strconv.Itoa(idx)
		if prior, exists := indices[index]; exists && prior != uuid {
			return nil
		}
		indices[index] = uuid
		d := devices[uuid]
		if d == nil {
			d = &device{index: index, values: map[string]float64{}}
			devices[uuid] = d
		}
		if d.index != index {
			return nil
		}
		if _, exists := d.values[name]; exists {
			return nil
		}
		d.values[name] = value
	}
	if len(devices) == 0 || len(devices) > 1024 {
		return nil
	}
	o := &FleetObservation{Resource: ResourceGPU, ObservedAt: observed.UTC(), Devices: len(devices), MinFreeMiB: 1 << 22}
	for _, d := range devices {
		t, tok := d.values["DCGM_FI_DEV_GPU_TEMP"]
		m, mok := d.values["DCGM_FI_DEV_FB_FREE"]
		p, pok := d.values["DCGM_FI_DEV_POWER_USAGE"]
		if !tok || !mok || !pok || t <= 0 || t > 150 || m < 0 || m > 1<<22 || p < 0 || p > 3000 {
			return nil
		}
		temp, memory, power := int(math.Ceil(t)), int(math.Floor(m)), int(math.Ceil(p))
		if memory < o.MinFreeMiB {
			o.MinFreeMiB = memory
		}
		if temp > o.MaxTemperatureC {
			o.MaxTemperatureC = temp
		}
		if power > o.MaxPowerW {
			o.MaxPowerW = power
		}
		o.TotalPowerW += power
		switch Health(temp) {
		case HealthFailed:
			o.FailedDevices++
		case HealthDegraded:
			o.DegradedDevices++
		}
	}
	return o
}
