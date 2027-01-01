// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package placementsim

import (
	"fmt"
	"math"
	"sort"
	"strings"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/util/validation"

	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

// JobTrace is an optional per-job audit trail. Forecast is the first estimated
// start based only on jobs running at ForecastAt, not future arrivals.
type JobTrace struct {
	ID             string   `json:"id"`
	Arrival        float64  `json:"arrival"`
	Start          *float64 `json:"start,omitempty"`
	End            *float64 `json:"end,omitempty"`
	ForecastAt     *float64 `json:"forecast_at,omitempty"`
	PredictedStart *float64 `json:"predicted_start,omitempty"`
	ReservedGPUs   int      `json:"reserved_gpus,omitempty"`
	Nodes          []string `json:"nodes,omitempty"`
	Unschedulable  bool     `json:"unschedulable,omitempty"`
}

// FragmentationMetric is time-weighted for one exact device pool and width.
// Widths overlap; metrics are separate scenarios, never additive.
type FragmentationMetric struct {
	Resource              string  `json:"resource"`
	Width                 int64   `json:"width"`
	FreeDeviceSeconds     float64 `json:"free_device_seconds"`
	StrandedDeviceSeconds float64 `json:"stranded_device_seconds"`
	StrandedFraction      float64 `json:"stranded_fraction"`
	NoFitSeconds          float64 `json:"no_fit_seconds"`
}

// ResourceUtilization keeps heterogeneous device units separate.
type ResourceUtilization struct {
	Resource              string  `json:"resource"`
	Capacity              int64   `json:"capacity"`
	ReservedDeviceSeconds float64 `json:"reserved_device_seconds"`
	Utilization           float64 `json:"utilization"`
}

type jobShape struct {
	resource      string
	per, replicas int
}

func canonicalResource(raw string) string {
	if raw == "" {
		return string(scheduler.NVIDIADevice)
	}
	return raw
}

func supportedResource(raw string) bool {
	name := corev1.ResourceName(canonicalResource(raw))
	return scheduler.IsAcceleratorResource(name) && len(validation.IsQualifiedName(string(name))) == 0
}

func finite(v float64) bool { return !math.IsNaN(v) && !math.IsInf(v, 0) }

func validateInput(nodes []Node, jobs []Job, opt Options) error {
	switch opt.Strategy {
	case "", "spread", scheduler.StrategyPack, scheduler.StrategyCompact, scheduler.StrategyFragmentation:
	default:
		return fmt.Errorf("unsupported placement strategy %q", opt.Strategy)
	}
	if len(nodes) == 0 {
		return fmt.Errorf("simulation requires GPU nodes")
	}
	seen := map[string]bool{}
	var totalDevices float64
	for _, n := range nodes {
		if n.ID == "" || seen[n.ID] || n.GPUs <= 0 || n.GPUs > math.MaxInt32 || n.MemoryGB < 0 || !supportedResource(n.Resource) {
			return fmt.Errorf("invalid or duplicate node %q", n.ID)
		}
		seen[n.ID] = true
		totalDevices += float64(n.GPUs)
	}
	seen = map[string]bool{}
	var runtimeBound, lastArrival float64
	for _, j := range jobs {
		if j.ID == "" || seen[j.ID] || !finite(j.Arrival) || j.Arrival < 0 || !finite(j.Runtime) || j.Runtime <= 0 ||
			j.GPUCount <= 0 || j.GPUCount > math.MaxInt32 || j.GPUMemoryGB < 0 || !supportedResource(j.Resource) {
			return fmt.Errorf("invalid or duplicate job %q", j.ID)
		}
		seen[j.ID] = true
		if j.Nodes < 0 || j.GPUsPerNode < 0 || (j.Nodes == 0) != (j.GPUsPerNode == 0) ||
			j.Nodes > math.MaxInt32 || j.GPUsPerNode > math.MaxInt32 ||
			(j.Nodes > 0 && int64(j.Nodes)*int64(j.GPUsPerNode) != int64(j.GPUCount)) {
			return fmt.Errorf("job %s requires nodes and gpus_per_node matching gpu_count", j.ID)
		}
		if j.RequiredTopology != "" && j.RequiredTopology != "rack" && j.RequiredTopology != "ib-block" {
			return fmt.Errorf("job %s has unsupported required_topology", j.ID)
		}
		if j.RequiredTopology != "" && shapeFor(j, nodes).replicas < 2 {
			return fmt.Errorf("job %s requires multiple workers for required_topology", j.ID)
		}
		runtimeBound += j.Runtime
		lastArrival = math.Max(lastArrival, j.Arrival)
	}
	if !finite(runtimeBound+lastArrival) || !finite((runtimeBound+lastArrival)*totalDevices) {
		return fmt.Errorf("simulation time overflows")
	}
	return nil
}

func shapeFor(j Job, nodes []Node) jobShape {
	resource := canonicalResource(j.Resource)
	if j.Nodes > 0 {
		return jobShape{resource, j.GPUsPerNode, j.Nodes}
	}
	maxPer := 0
	for _, n := range nodes {
		if canonicalResource(n.Resource) == resource && (j.Profile == "" || j.Profile == "any" || n.Profile == j.Profile) && n.GPUs > maxPer {
			maxPer = n.GPUs
		}
	}
	if maxPer == 0 || j.GPUCount <= maxPer {
		return jobShape{resource, j.GPUCount, 1}
	}
	// Legacy inferred workers round up to identical per-node requests.
	// The simulation must reserve all declared GPUs on every selected node,
	// not just the smaller requested remainder on the last worker.
	return jobShape{resource, maxPer, 1 + (j.GPUCount-1)/maxPer}
}

func nodeMatches(n Node, j Job, shape jobShape) bool {
	return canonicalResource(n.Resource) == shape.resource && (j.Profile == "" || j.Profile == "any" || n.Profile == j.Profile)
}

func fitsShape(j Job, shape jobShape, nodes []Node, used map[string]int) bool {
	if j.RequiredTopology != "" && shape.replicas < 2 {
		return false
	}
	groups := map[string]int{}
	count := 0
	for _, n := range nodes {
		if !nodeMatches(n, j, shape) || n.GPUs-used[n.ID] < shape.per {
			continue
		}
		if j.RequiredTopology == "" {
			count++
			if count >= shape.replicas {
				return true
			}
			continue
		}
		group := n.Rack
		if j.RequiredTopology == "ib-block" {
			group = n.IBBlock
		}
		if group != "" {
			groups[group]++
			if groups[group] >= shape.replicas {
				return true
			}
		}
	}
	return false
}

func usageAt(runs []*running, when float64) map[string]int {
	used := map[string]int{}
	for _, r := range runs {
		if r.end <= when {
			continue
		}
		for node, count := range r.nodes {
			used[node] += count
		}
	}
	return used
}

// forecastStart considers release events of the currently running jobs only.
// A later backfill or arrival may alter the actual start.
func forecastStart(j Job, shape jobShape, nodes []Node, runs []*running, now float64) (float64, bool) {
	if fitsShape(j, shape, nodes, usageAt(runs, now)) {
		return now, true
	}
	ends := make([]float64, 0, len(runs))
	for _, r := range runs {
		if r.end > now {
			ends = append(ends, r.end)
		}
	}
	sort.Float64s(ends)
	for i, end := range ends {
		if i > 0 && end == ends[i-1] {
			continue
		}
		if fitsShape(j, shape, nodes, usageAt(runs, end)) {
			return end, true
		}
	}
	return 0, false
}

func initFragmentation(nodes []Node, profile []scheduler.DemandWidth) []FragmentationMetric {
	resources := map[string]bool{}
	for _, n := range nodes {
		resources[canonicalResource(n.Resource)] = true
	}
	keys := make([]string, 0, len(resources))
	for resource := range resources {
		keys = append(keys, resource)
	}
	sort.Strings(keys)
	var out []FragmentationMetric
	for _, key := range keys {
		for _, width := range profile {
			out = append(out, FragmentationMetric{Resource: key, Width: width.Width})
		}
	}
	return out
}

func sampleFragmentation(metrics []FragmentationMetric, nodes []Node, used map[string]int, duration float64) {
	for i := range metrics {
		m := &metrics[i]
		var total, stranded, maxFree int64
		for _, n := range nodes {
			if canonicalResource(n.Resource) != m.Resource {
				continue
			}
			free := int64(n.GPUs - used[n.ID])
			if free < 0 {
				free = 0
			}
			total += free
			stranded += free % m.Width
			if free > maxFree {
				maxFree = free
			}
		}
		m.FreeDeviceSeconds += float64(total) * duration
		m.StrandedDeviceSeconds += float64(stranded) * duration
		if total >= m.Width && maxFree < m.Width {
			m.NoFitSeconds += duration
		}
	}
}

func percentile(sorted []float64, p float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	return sorted[int(math.Ceil(p*float64(len(sorted))))-1]
}

// StrategyResult is an independently simulated result, not a ranking based on
// hardware benchmarks.
type StrategyResult struct {
	Strategy string `json:"strategy"`
	Result   Result `json:"result"`
}

// Compare replays the same immutable workload for every strategy in order.
func Compare(nodes []Node, jobs []Job, opt Options, strategies []string) ([]StrategyResult, error) {
	if len(strategies) == 0 {
		strategies = []string{"spread", scheduler.StrategyPack, scheduler.StrategyCompact, scheduler.StrategyFragmentation}
	}
	seen := map[string]bool{}
	out := make([]StrategyResult, 0, len(strategies))
	for _, name := range strategies {
		name = strings.TrimSpace(name)
		if name == "" {
			name = "spread"
		}
		if seen[name] {
			return nil, fmt.Errorf("duplicate strategy %q", name)
		}
		seen[name] = true
		opt.Strategy = name
		res, err := Run(nodes, jobs, opt)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", name, err)
		}
		out = append(out, StrategyResult{name, res})
	}
	return out, nil
}
