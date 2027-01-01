// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"fmt"
	"sort"
	"strconv"
	"strings"
	"time"

	corev1 "k8s.io/api/core/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

const (
	StrategyFragmentation          = "fragmentation"
	AnnotationFragmentationProfile = "gryvia.io/fragmentation-profile"
	AnnotationTelemetryResource    = "gryvia.io/telemetry-resource"
)

// DemandWidth describes a weighted future per-node whole-device job shape.
type DemandWidth struct {
	Width  int64
	Weight int64
}

// ParseFragmentationProfile accepts a bounded width:weight list. Defaults
// emphasize preserving common wider shapes instead of scattering small jobs.
func ParseFragmentationProfile(raw string) ([]DemandWidth, error) {
	if strings.TrimSpace(raw) == "" {
		return []DemandWidth{{2, 1}, {4, 2}, {8, 4}, {16, 8}}, nil
	}
	if len(raw) > 256 {
		return nil, fmt.Errorf("fragmentation profile is too long")
	}
	parts := strings.Split(raw, ",")
	if len(parts) > 16 {
		return nil, fmt.Errorf("fragmentation profile supports at most 16 widths")
	}
	seen := map[int64]bool{}
	var out []DemandWidth
	for _, part := range parts {
		width, weight, ok := strings.Cut(strings.TrimSpace(part), ":")
		w, werr := strconv.ParseInt(strings.TrimSpace(width), 10, 64)
		p, perr := strconv.ParseInt(strings.TrimSpace(weight), 10, 64)
		if !ok || werr != nil || perr != nil || w < 2 || w > 1024 || p < 1 || p > 1000 || seen[w] {
			return nil, fmt.Errorf("invalid fragmentation width:weight %q (unique widths 2..1024, weights 1..1000)", part)
		}
		seen[w] = true
		out = append(out, DemandWidth{w, p})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Width < out[j].Width })
	return out, nil
}

func ValidateFragmentation(job *gryviav1.GryviaAIJob) error {
	if raw := job.Annotations[AnnotationAdaptiveFragmentation]; raw != "" {
		if raw != "true" && raw != "false" {
			return fmt.Errorf("%s must be true or false", AnnotationAdaptiveFragmentation)
		}
		if raw == "true" && job.Annotations[AnnotationPlacementStrategy] != StrategyFragmentation {
			return fmt.Errorf("%s requires placement-strategy: fragmentation", AnnotationAdaptiveFragmentation)
		}
	}
	if job.Annotations[AnnotationPlacementStrategy] != StrategyFragmentation {
		if job.Annotations[AnnotationFragmentationProfile] != "" {
			return fmt.Errorf("%s requires placement-strategy: fragmentation", AnnotationFragmentationProfile)
		}
		return nil
	}
	if UsesDRA(job) || job.Annotations[AnnotationGPUShare] != "" || GPUsPerPlacedNode(job) <= 0 {
		return fmt.Errorf("fragmentation placement requires a whole-device GPU or explicit MIG-profile job")
	}
	if job.Spec.Distributed != nil && job.Spec.Distributed.Enabled && job.Spec.Distributed.GpusPerNode <= 0 {
		return fmt.Errorf("distributed fragmentation placement requires explicit distributed.gpusPerNode")
	}
	_, err := ParseFragmentationProfile(job.Annotations[AnnotationFragmentationProfile])
	return err
}

// FragmentationCost measures weighted loss of future whole-width placements
// on a node. Count the marginal loss, not simply how much free capacity
// remains: a nearly full node can be the wrong place for a small job if that
// consumes its last slot of a high-priority width. Profile widths overlap;
// the score is a heuristic, not a claim that all future slots coexist.
func FragmentationCost(free, need int64, profile []DemandWidth) int64 {
	if need <= 0 || free < need {
		return 0
	}
	var loss int64
	for _, p := range profile {
		if p.Width < 2 || p.Width > 1024 || p.Weight < 1 || p.Weight > 1000 {
			continue
		}
		loss += (free/p.Width - (free-need)/p.Width) * p.Weight
	}
	return loss
}

// resourceTelemetry applies only observations for the requested resource.
// A legacy unscoped observation is accepted on a node advertising exactly
// that one accelerator resource. Missing/ambiguous observations are neutral.
func resourceTelemetry(node corev1.Node, device corev1.ResourceName, now time.Time, multiGPU, rdma bool) int {
	scope := node.Annotations[AnnotationTelemetryResource]
	if scope != "" && scope != string(device) {
		return 50
	}
	if scope == "" {
		count := 0
		for name := range node.Status.Allocatable {
			if IsAcceleratorResource(name) {
				count++
			}
		}
		if _, ok := node.Status.Allocatable[device]; !ok || count != 1 {
			return 50
		}
	}
	telemetry, ok := FreshNodeTelemetry(node.Labels, node.Annotations, now)
	if !ok {
		return 50
	}
	return LiveTelemetryScore(telemetry, multiGPU, rdma)
}

// fragmentationRank orders already-eligible nodes. Topology and dataset
// grouping may take precedence after ranking. It never changes feasibility.
func fragmentationRank(scored []NodeScore, nodes []corev1.Node, job *gryviav1.GryviaAIJob, usage map[string]int64, profile []DemandWidth, now time.Time) []NodeScore {
	type rank struct {
		cost, residual int64
		telemetry      int
	}
	ranks := map[string]rank{}
	need := int64(GPUsPerPlacedNode(job))
	for _, node := range nodes {
		free := availableJobGPUs(node, job, usage)
		r := rank{cost: FragmentationCost(free, need, profile), residual: free - need, telemetry: 50}
		if job.Annotations[AnnotationLiveTelemetry] == "true" {
			r.telemetry = resourceTelemetry(node, AcceleratorResource(job), now, need > 1, job.Spec.Network == "rdma")
		}
		ranks[node.Name] = r
	}
	sort.SliceStable(scored, func(i, j int) bool {
		a, b := ranks[scored[i].NodeName], ranks[scored[j].NodeName]
		if a.cost != b.cost {
			return a.cost < b.cost
		}
		if a.telemetry != b.telemetry {
			return a.telemetry > b.telemetry
		}
		if a.residual != b.residual {
			return a.residual < b.residual
		}
		return false // preserve existing fabric/base score and deterministic name tie break
	})
	return scored
}

// FragmentationPreference turns each chosen node into a soft scheduling
// term. A Kubernetes metadata.name field requirement has exactly one value.
// Existing required affinity is not affected.
func FragmentationPreference(nodes []string) []corev1.PreferredSchedulingTerm {
	if len(nodes) == 0 {
		return nil
	}
	terms := make([]corev1.PreferredSchedulingTerm, 0, len(nodes))
	seen := map[string]bool{}
	for _, node := range nodes {
		if node == "" || seen[node] {
			continue
		}
		seen[node] = true
		terms = append(terms, corev1.PreferredSchedulingTerm{Weight: 80, Preference: corev1.NodeSelectorTerm{
			MatchFields: []corev1.NodeSelectorRequirement{{Key: "metadata.name", Operator: corev1.NodeSelectorOpIn, Values: []string{node}}},
		}})
	}
	return terms
}
