// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package placementsim

import (
	"math"
	"testing"

	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

func TestCompareFragmentationAndForecast(t *testing.T) {
	jobs := []Job{
		{ID: "s1", Runtime: 100, GPUCount: 1},
		{ID: "s2", Runtime: 100, GPUCount: 1},
		{ID: "wide", Arrival: 1, Runtime: 10, GPUCount: 4},
	}
	res, err := Compare(nodes(2, 4), jobs, Options{Backfill: true, Trace: true}, []string{"spread", scheduler.StrategyFragmentation})
	if err != nil {
		t.Fatal(err)
	}
	spread, packed := res[0].Result, res[1].Result
	if spread.Makespan != 110 || packed.Makespan != 100 || packed.MeanWait != 0 {
		t.Fatalf("unexpected strategy results: %+v %+v", spread, packed)
	}
	if spread.ForecastSamples != 1 || spread.ForecastMAE != 0 || spread.P95Wait != 99 {
		t.Fatalf("incorrect forecast or wait percentile: %+v", spread)
	}
	trace := spread.Trace[2]
	if trace.PredictedStart == nil || *trace.PredictedStart != 100 || trace.Start == nil || *trace.Start != 100 {
		t.Fatalf("incorrect trace: %+v", trace)
	}
	var blocked float64
	for _, m := range spread.Fragmentation {
		if m.Width == 4 {
			blocked = m.NoFitSeconds
		}
	}
	if blocked != 100 {
		t.Fatalf("fragmented 4-GPU windows should last 100s: %v", blocked)
	}
}

func TestSimulatorReservesFullRoundedWorkerShape(t *testing.T) {
	jobs := []Job{
		{ID: "five", Runtime: 10, GPUCount: 5},
		{ID: "small", Arrival: 1, Runtime: 1, GPUCount: 1},
	}
	res, err := Run(nodes(2, 4), jobs, Options{Backfill: true, Trace: true})
	if err != nil {
		t.Fatal(err)
	}
	if res.ReservedGPUSeconds != 81 || res.OverreservedGPUSeconds != 30 || res.Trace[0].ReservedGPUs != 8 ||
		res.Trace[1].Start == nil || *res.Trace[1].Start != 10 {
		t.Fatalf("rounded worker shape undercounted: %+v", res)
	}
}

func TestSimulatorSeparatesDevicePoolsAndTopology(t *testing.T) {
	cluster := []Node{
		{ID: "amd-a", Resource: string(scheduler.AMDDevice), GPUs: 2, Rack: "a"},
		{ID: "amd-b", Resource: string(scheduler.AMDDevice), GPUs: 2, Rack: "b"},
		{ID: "nvidia", GPUs: 8, Rack: "a"},
	}
	jobs := []Job{
		{ID: "impossible", Runtime: 1, GPUCount: 4, Resource: string(scheduler.AMDDevice), Nodes: 2, GPUsPerNode: 2, RequiredTopology: "rack"},
		{ID: "amd", Runtime: 1, GPUCount: 2, Resource: string(scheduler.AMDDevice)},
		{ID: "nv", Runtime: 1, GPUCount: 8},
	}
	res, err := Run(cluster, jobs, Options{Trace: true})
	if err != nil {
		t.Fatal(err)
	}
	if res.JobsCompleted != 2 || res.Unschedulable != 1 || res.Makespan != 1 ||
		!res.Trace[0].Unschedulable || res.Trace[2].Nodes[0] != "nvidia" {
		t.Fatalf("impossible topology or mixed-resource placement incorrectly admitted: %+v", res)
	}
}

func TestSimulatorRejectsInvalidInput(t *testing.T) {
	for _, j := range []Job{
		{ID: "bad", Runtime: -1, GPUCount: 1},
		{ID: "bad", Arrival: math.NaN(), Runtime: 1, GPUCount: 1},
		{ID: "bad", Runtime: 1, GPUCount: 3, Nodes: 2, GPUsPerNode: 2},
		{ID: "bad", Runtime: 1, GPUCount: 1, Resource: "example.com/other"},
	} {
		if _, err := Run(nodes(1, 4), []Job{j}, Options{}); err == nil {
			t.Fatalf("bad input accepted: %+v", j)
		}
	}
	if _, err := Run(nodes(1, 4), []Job{{ID: "x", Runtime: 1, GPUCount: 1}}, Options{Strategy: "typo"}); err == nil {
		t.Fatal("unrecognized strategy silently ignored")
	}
}

func TestForecastUsesSimultaneousReleases(t *testing.T) {
	cluster := nodes(1, 4)
	j := Job{ID: "wide", Runtime: 1, GPUCount: 4}
	runs := []*running{
		{end: 10, nodes: map[string]int{"a": 2}},
		{end: 10, nodes: map[string]int{"a": 2}},
	}
	if at, ok := forecastStart(j, shapeFor(j, cluster), cluster, runs, 0); !ok || at != 10 {
		t.Fatalf("simultaneous releases not combined: %v %v", at, ok)
	}
}
