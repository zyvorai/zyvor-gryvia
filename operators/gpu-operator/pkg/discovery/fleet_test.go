// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package discovery

import (
	"strings"
	"testing"
	"time"
)

const fleetMetrics = `DCGM_FI_DEV_GPU_TEMP{gpu="0",UUID="GPU-one"} 45
DCGM_FI_DEV_FB_FREE{gpu="0",UUID="GPU-one"} 48000
DCGM_FI_DEV_POWER_USAGE{gpu="0",UUID="GPU-one"} 150.1
DCGM_FI_DEV_GPU_TEMP{gpu="1",UUID="GPU-two"} 95
DCGM_FI_DEV_FB_FREE{gpu="1",UUID="GPU-two"} 12000.9
DCGM_FI_DEV_POWER_USAGE{gpu="1",UUID="GPU-two"} 250
`

func TestFleetSnapshot(t *testing.T) {
	now := time.Unix(1000, 0)
	got := FleetSnapshot(fleetMetrics, now)
	if got == nil || got.Devices != 2 || got.MinFreeMiB != 12000 || got.MaxTemperatureC != 95 ||
		got.MaxPowerW != 250 || got.TotalPowerW != 401 || got.FailedDevices+got.DegradedDevices != 1 ||
		!got.ObservedAt.Equal(now) || got.Resource != ResourceGPU {
		t.Fatalf("unexpected fleet observation: %+v", got)
	}
}

func TestFleetSnapshotRejectsIncompleteAndAmbiguous(t *testing.T) {
	for name, raw := range map[string]string{
		"partial":   strings.Replace(fleetMetrics, "DCGM_FI_DEV_FB_FREE{gpu=\"1\",UUID=\"GPU-two\"} 12000.9", "", 1),
		"duplicate": fleetMetrics + "DCGM_FI_DEV_GPU_TEMP{gpu=\"0\",UUID=\"GPU-one\"} 45\n",
		"sentinel":  strings.Replace(fleetMetrics, "150.1", "9223372036854775794", 1),
		"mig":       strings.ReplaceAll(fleetMetrics, "GPU-one", "MIG-one"),
		"alias":     strings.ReplaceAll(fleetMetrics, "GPU-two", "GPU-one"),
		"missing":   "",
	} {
		t.Run(name, func(t *testing.T) {
			if got := FleetSnapshot(raw, time.Now()); got != nil {
				t.Fatalf("unsafe observation: %+v", got)
			}
		})
	}
}
