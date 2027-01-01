// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"context"
	"fmt"
	"sort"
	"strconv"
	"time"

	corev1 "k8s.io/api/core/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// NodeScore represents a node with its scheduling score
type NodeScore struct {
	NodeName string
	Score    int
}

// FindOptimalNodes finds the best nodes for running an AI job
func FindOptimalNodes(ctx context.Context, k8sClient client.Client, job *gryviav1.GryviaAIJob) ([]string, error) {
	p, err := findOptimalNodes(ctx, k8sClient, job, nil, nil)
	return p.Nodes, err
}

// FindOptimalNodesHeld is FindOptimalNodes that also counts held GPUs per node (see Reservations) as used.
func FindOptimalNodesHeld(ctx context.Context, k8sClient client.Client, job *gryviav1.GryviaAIJob, held map[string]int64) ([]string, error) {
	p, err := findOptimalNodes(ctx, k8sClient, job, nil, held)
	return p.Nodes, err
}

// GPUsPerPlacedNode is how many GPUs the placement looks for on each node it picks: GpusPerNode for a
// distributed job that sets it, otherwise spec.gpus.
func GPUsPerPlacedNode(job *gryviav1.GryviaAIJob) int32 {
	if job.Spec.Distributed != nil && job.Spec.Distributed.Enabled && job.Spec.Distributed.GpusPerNode > 0 {
		return job.Spec.Distributed.GpusPerNode
	}
	return job.Spec.GPUs
}

// FindOptimalNodesFabric is FindOptimalNodes with fabric-aware ranking: fresh
// per-node fabric penalties (capped, see FabricOptions) are subtracted from the
// scores before the node choice, and the changes are returned as an explanation.
// The caller decides the opt-in (see FabricEnabled).
func FindOptimalNodesFabric(ctx context.Context, k8sClient client.Client, job *gryviav1.GryviaAIJob, opt FabricOptions) (Placement, error) {
	return findOptimalNodes(ctx, k8sClient, job, &opt, nil)
}

// FindOptimalNodesFabricHeld is FindOptimalNodesFabric that also counts held GPUs per node as used.
func FindOptimalNodesFabricHeld(ctx context.Context, k8sClient client.Client, job *gryviav1.GryviaAIJob, opt FabricOptions, held map[string]int64) (Placement, error) {
	return findOptimalNodes(ctx, k8sClient, job, &opt, held)
}

func findOptimalNodes(ctx context.Context, k8sClient client.Client, job *gryviav1.GryviaAIJob, fab *FabricOptions, held map[string]int64) (Placement, error) {
	if err := ValidateFragmentation(job); err != nil {
		return Placement{}, err
	}
	if err := ValidateFleet(job); err != nil {
		return Placement{}, err
	}
	requiredTopology, err := RequiredTopologyKey(job)
	if err != nil {
		return Placement{}, err
	}
	// Get all nodes
	nodes := &corev1.NodeList{}
	if err := k8sClient.List(ctx, nodes); err != nil {
		return Placement{}, fmt.Errorf("failed to list nodes: %w", err)
	}

	// Bound Pending and Unknown pods reserve devices too. Listing only Running
	// pods would miss them on a server/cache that supports that field selector.
	pods := &corev1.PodList{}
	if err := k8sClient.List(ctx, pods); err != nil {
		return Placement{}, fmt.Errorf("failed to list pods: %w", err)
	}
	device := jobGPUResource(job)
	gpuUsagePerNode := calculateResourceUsagePerNode(pods.Items, device)
	// Holds supplied by the controller are scoped to the requested device.
	for node, h := range held {
		gpuUsagePerNode[node] += h
	}

	// Determine GPUs needed per node
	gpusNeeded := GPUsPerPlacedNode(job)

	// Filter nodes based on job requirements
	eligibleNodes := filterNodes(nodes.Items, job, gpuUsagePerNode, gpusNeeded)
	if len(eligibleNodes) == 0 {
		return Placement{}, fmt.Errorf("no nodes meet the job requirements (gpuType=%q, gpus=%d, network=%q, %d nodes evaluated)",
			job.Spec.GpuType, gpusNeeded, job.Spec.Network, len(nodes.Items))
	}

	// Score nodes
	scoredNodes := scoreNodes(eligibleNodes, job, gpuUsagePerNode)

	var explanation []gryviav1.PlacementExplanation
	if fab == nil {
		// Sort by score (highest first)
		sort.Slice(scoredNodes, func(i, j int) bool {
			if scoredNodes[i].Score == scoredNodes[j].Score {
				return scoredNodes[i].NodeName < scoredNodes[j].NodeName
			}
			return scoredNodes[i].Score > scoredNodes[j].Score
		})
	} else {
		scoredNodes, explanation = rankFabric(ctx, k8sClient, scoredNodes, *fab)
	}
	switch job.Annotations[AnnotationPlacementStrategy] {
	case StrategyCompact:
		scoredNodes = compactRank(scoredNodes, eligibleNodes, job, gpuUsagePerNode)
	case StrategyFragmentation:
		profile, err := ParseFragmentationProfile(job.Annotations[AnnotationFragmentationProfile])
		if err != nil {
			return Placement{}, err
		}
		scoredNodes = fragmentationRank(scoredNodes, eligibleNodes, job, gpuUsagePerNode, profile, time.Now())
	}
	scoredNodes = preferLocal(scoredNodes, eligibleNodes, preferredPools(ctx))

	// Determine how many nodes we need
	requiredNodes := 1
	if job.Spec.Distributed != nil && job.Spec.Distributed.Enabled {
		requiredNodes = int(job.Spec.Distributed.Nodes)
	}
	if min, max, ok := job.Spec.Distributed.ElasticBounds(); ok {
		// Elastic: start as soon as minNodes qualify, and take as many as are available up to maxNodes.
		requiredNodes = int(min)
		if want := int(max); len(scoredNodes) > requiredNodes {
			requiredNodes = len(scoredNodes)
			if requiredNodes > want {
				requiredNodes = want
			}
		}
	}

	if len(scoredNodes) < requiredNodes {
		return Placement{}, fmt.Errorf("not enough nodes: need %d, found %d", requiredNodes, len(scoredNodes))
	}

	fragmentation := job.Annotations[AnnotationPlacementStrategy] == StrategyFragmentation
	if requiredTopology != "" {
		picked, _, _, ok := groupPlacementAtLevelsRanked(scoredNodes, eligibleNodes, requiredNodes, []string{requiredTopology}, fragmentation)
		if !ok {
			return Placement{}, fmt.Errorf("required topology %s has no domain with %d eligible nodes", requiredTopology, requiredNodes)
		}
		scoredNodes = picked
	} else if _, _, elastic := job.Spec.Distributed.ElasticBounds(); topologyPlacement(ctx) && !elastic && job.Annotations[AnnotationTopologyPlacement] != "false" {
		if picked, _, _, ok := groupPlacementAtLevelsRanked(scoredNodes, eligibleNodes, requiredNodes, TopologyLevels, fragmentation); ok {
			scoredNodes = picked
		}
	}

	// Select top N nodes
	selectedNodes := make([]string, requiredNodes)
	for i := 0; i < requiredNodes; i++ {
		selectedNodes[i] = scoredNodes[i].NodeName
	}

	return Placement{Nodes: selectedNodes, Explanation: explanation}, nil
}

// FabricPreference ranks the nodes that could ever run the job by score and fabric health,
// IGNORING how many GPUs are free right now, and returns the best ones. It is for jobs whose
// admission Kueue decides: the free-capacity check of FindOptimalNodes must not run for them, or a
// job that does not fit today would never produce a Workload and preemption would never see its
// demand. The result is only ever used as soft node affinity.
func FabricPreference(ctx context.Context, k8sClient client.Client, job *gryviav1.GryviaAIJob, opt FabricOptions) (Placement, error) {
	nodes := &corev1.NodeList{}
	if err := k8sClient.List(ctx, nodes); err != nil {
		return Placement{}, fmt.Errorf("failed to list nodes: %w", err)
	}
	eligible := filterNodes(nodes.Items, job, nil, GPUsPerPlacedNode(job))
	if len(eligible) == 0 {
		return Placement{}, fmt.Errorf("no nodes meet the job requirements (gpuType=%q, network=%q)", job.Spec.GpuType, job.Spec.Network)
	}
	scored, explanation := rankFabric(ctx, k8sClient, scoreNodes(eligible, job, nil), opt)

	want := 1
	if job.Spec.Distributed != nil && job.Spec.Distributed.Enabled && job.Spec.Distributed.Nodes > 0 {
		want = int(job.Spec.Distributed.Nodes)
	}
	if want > len(scored) {
		want = len(scored)
	}
	picked := make([]string, want)
	for i := 0; i < want; i++ {
		picked[i] = scored[i].NodeName
	}
	return Placement{Nodes: picked, Explanation: explanation}, nil
}

// rankFabric loads the node signals (fail open) and ranks with them.
func rankFabric(ctx context.Context, k8sClient client.Client, scored []NodeScore, opt FabricOptions) ([]NodeScore, []gryviav1.PlacementExplanation) {
	now := time.Now
	if opt.Now != nil {
		now = opt.Now
	}
	load := opt.Signals
	if load == nil {
		load = func(ctx context.Context) ([]NodeSignal, error) { return LoadNodeSignals(ctx, k8sClient) }
	}
	sigs, err := load(ctx)
	if err != nil {
		if opt.OnError != nil {
			opt.OnError(err)
		}
		sigs = nil // never penalise on missing data
	}
	t := now()
	return rankWithFabric(scored, FreshSignals(sigs, t), opt, t)
}

// calculateGPUUsagePerNode sums the nvidia.com/gpu requests across all
// non-terminal pods scheduled on each node.
func calculateGPUUsagePerNode(pods []corev1.Pod) map[string]int64 {
	return calculateResourceUsagePerNode(pods, corev1.ResourceName("nvidia.com/gpu"))
}

func jobGPUResource(job *gryviav1.GryviaAIJob) corev1.ResourceName {
	return AcceleratorResource(job)
}

// calculateResourceUsagePerNode counts bound non-terminal pods for one resource.
// Restartable init containers continue running; ordinary init containers
// contribute their maximum concurrent demand instead of being summed.
func calculateResourceUsagePerNode(pods []corev1.Pod, name corev1.ResourceName) map[string]int64 {
	usage := make(map[string]int64)
	request := func(c corev1.Container) int64 {
		q, ok := c.Resources.Requests[name]
		if !ok {
			q = c.Resources.Limits[name]
		}
		return q.Value()
	}
	for _, pod := range pods {
		if pod.Spec.NodeName == "" || pod.Status.Phase == corev1.PodSucceeded || pod.Status.Phase == corev1.PodFailed {
			continue
		}
		var app, sidecars, initPeak int64
		for _, c := range pod.Spec.Containers {
			app += request(c)
		}
		for _, c := range pod.Spec.InitContainers {
			need := request(c)
			if c.RestartPolicy != nil && *c.RestartPolicy == corev1.ContainerRestartPolicyAlways {
				sidecars += need
				need = 0
			}
			if concurrent := sidecars + need; concurrent > initPeak {
				initPeak = concurrent
			}
		}
		total := app + sidecars
		if initPeak > total {
			total = initPeak
		}
		usage[pod.Spec.NodeName] += total
	}
	return usage
}

// filterNodes filters nodes based on job requirements and GPU availability
func filterNodes(nodes []corev1.Node, job *gryviav1.GryviaAIJob, gpuUsage map[string]int64, gpusNeeded int32) []corev1.Node {
	var eligible []corev1.Node

	for _, node := range nodes {
		// Check if node is ready
		if !isNodeReady(node) || node.Spec.Unschedulable {
			continue
		}

		// Check GPU type if specified
		if job.Spec.GpuType != "" && job.Spec.GpuType != "any" {
			if gpuType, exists := node.Labels["gryvia.io/gpu"]; !exists || gpuType != job.Spec.GpuType {
				continue
			}
		}

		// Check RDMA requirement
		if job.Spec.Network == "rdma" {
			if rdma, exists := node.Labels["gryvia.io/rdma"]; !exists || rdma != "true" {
				continue
			}
		}

		// Check SR-IOV requirement
		if job.Spec.Network == "sriov" {
			if sriov, exists := node.Labels["gryvia.io/sriov"]; !exists || sriov != "true" {
				continue
			}
		}

		// Check custom node selector
		if !matchesNodeSelector(node, job.Spec.NodeSelector) {
			continue
		}

		// Check the actual resource (whole GPU or specific MIG profile).
		if job.Spec.MigProfile != "" {
			if _, ok := node.Status.Allocatable[MigResourceName(job.Spec.MigProfile)]; !ok {
				continue
			}
		}
		if availableJobGPUs(node, job, gpuUsage) < int64(gpusNeeded) {
			continue
		}

		eligible = append(eligible, node)
	}

	return eligible
}

// MigResourceName is the extended resource of a MIG profile ("1g.10gb" -> nvidia.com/mig-1g.10gb).
func MigResourceName(profile string) corev1.ResourceName {
	return corev1.ResourceName("nvidia.com/mig-" + profile)
}

// AnnotationPlacementStrategy selects the node-scoring strategy for one job: "pack" (best-fit,
// keeps whole nodes free) or anything else for the default spread.
const (
	AnnotationPlacementStrategy = "gryvia.io/placement-strategy"
	StrategyPack                = "pack"
	StrategyCompact             = "compact"
)

// getAvailableGPUs returns the number of GPUs available on a node.
// Prefer the actual NVIDIA allocatable resource; labels only provide a
// fallback for legacy nodes with no advertised accelerator resources.
func getAvailableGPUs(node corev1.Node, gpuUsage map[string]int64) int64 {
	var totalGPUs int64
	if q, ok := node.Status.Allocatable[NVIDIADevice]; ok {
		totalGPUs = q.Value()
	} else {
		// Preserve label-only legacy discovery, but never borrow a label
		// from a node advertising a different accelerator resource.
		for name := range node.Status.Allocatable {
			if IsAcceleratorResource(name) {
				return 0
			}
		}
		if count, err := strconv.ParseInt(node.Labels["gryvia.io/gpu-count"], 10, 64); err == nil {
			totalGPUs = count
		}
	}

	available := totalGPUs - gpuUsage[node.Name]
	if available < 0 {
		return 0
	}
	return available
}

// scoreNodes assigns a score to each node based on various factors
func scoreNodes(nodes []corev1.Node, job *gryviav1.GryviaAIJob, gpuUsage map[string]int64) []NodeScore {
	nodes = filterByMemoryType(nodes, job)
	nodes = filterConfidential(nodes, job)
	nodes = filterIsolation(nodes, job)
	scored := make([]NodeScore, len(nodes))
	fleet, _ := ParseFleetPolicy(job)
	now := time.Now()

	for i, node := range nodes {
		score := 0

		// Prefer nodes with matching GPU type
		if job.Spec.GpuType != "" {
			if gpuType, exists := node.Labels["gryvia.io/gpu"]; exists && gpuType == job.Spec.GpuType {
				score += 50
			}
		}

		// Prefer nodes with RDMA if requested
		if job.Spec.Network == "rdma" {
			if rdma, exists := node.Labels["gryvia.io/rdma"]; exists && rdma == "true" {
				score += 30
			}
		}

		// Prefer nodes with NVLink/NVSwitch for multi-GPU jobs
		if job.Spec.GPUs > 1 {
			if interconnect, exists := node.Labels["gryvia.io/interconnect"]; exists {
				if interconnect == "NVSwitch" {
					score += 40
				} else if interconnect == "NVLink" {
					score += 30
				}
			}
		}

		// Score based on available GPU count. Default spreads (more free GPUs wins); the
		// "pack" strategy is best-fit (fewer free GPUs that still fit wins), which keeps
		// whole nodes free for large jobs. See AnnotationPlacementStrategy.
		availableGPUs := availableJobGPUs(node, job, gpuUsage)
		if job.Annotations[AnnotationPlacementStrategy] == StrategyPack {
			score += int(availableJobGPUs(node, job, nil)-availableGPUs) * 5
		} else {
			score += int(availableGPUs) * 5
		}

		// Score based on GPU memory (from gryvia label)
		if memStr, exists := node.Labels["gryvia.io/gpu-memory"]; exists {
			if memGB, err := strconv.ParseInt(memStr, 10, 64); err == nil {
				score += int(memGB / 10) // 1 point per 10GB GPU memory
			}
		}

		if job.Annotations[AnnotationLiveTelemetry] == "true" && job.Annotations[AnnotationPlacementStrategy] != StrategyFragmentation {
			score += FreshLiveTelemetryScore(node.Labels, node.Annotations, time.Now(), GPUsPerPlacedNode(job) > 1, job.Spec.Network == "rdma")
		}

		// Score based on general node resources
		score += calculateResourceScoreFor(node, AcceleratorResource(job))

		score += FleetScore(node, fleet, now)
		score = applyCarbonAware(score, node, job)

		scored[i] = NodeScore{
			NodeName: node.Name,
			Score:    score,
		}
	}

	return scored
}

// isNodeReady checks if a node is ready
func isNodeReady(node corev1.Node) bool {
	for _, condition := range node.Status.Conditions {
		if condition.Type == corev1.NodeReady {
			return condition.Status == corev1.ConditionTrue
		}
	}
	return false
}

// matchesNodeSelector checks if node matches the selector
func matchesNodeSelector(node corev1.Node, selector map[string]string) bool {
	if selector == nil {
		return true
	}

	for key, value := range selector {
		if nodeValue, exists := node.Labels[key]; !exists || nodeValue != value {
			return false
		}
	}
	return true
}

// calculateResourceScore calculates a score based on available resources
func calculateResourceScore(node corev1.Node) int {
	return calculateResourceScoreFor(node, NVIDIADevice)
}

func calculateResourceScoreFor(node corev1.Node, device corev1.ResourceName) int {
	score := 0

	// Prefer nodes with more allocatable memory
	if memory, ok := node.Status.Allocatable[corev1.ResourceMemory]; ok {
		memoryGB := memory.Value() / (1024 * 1024 * 1024)
		score += int(memoryGB / 100) // 1 point per 100GB
	}

	// Prefer nodes with more allocatable CPUs
	if cpu, ok := node.Status.Allocatable[corev1.ResourceCPU]; ok {
		score += int(cpu.Value() / 10) // 1 point per 10 CPUs
	}

	// Prefer nodes with more allocatable GPU capacity
	if gpu, ok := node.Status.Allocatable[device]; ok {
		score += int(gpu.Value()) * 3 // 3 points per GPU capacity
	}

	return score
}

// availableJobGPUs separates distinct MIG device profiles from whole GPUs.
func availableJobGPUs(node corev1.Node, job *gryviav1.GryviaAIJob, usage map[string]int64) int64 {
	device := AcceleratorResource(job)
	if device == NVIDIADevice && job.Annotations[AnnotationAcceleratorResource] == "" {
		return getAvailableGPUs(node, usage)
	}
	q := node.Status.Allocatable[device]
	free := q.Value() - usage[node.Name]
	if free < 0 {
		return 0
	}
	return free
}

// compactRank is exact best-fit by free device count, not used GPU count.
// Existing scoring breaks ties. Dataset locality and topology grouping still
// take precedence; this is an opt-in advisory packing strategy.
func compactRank(scored []NodeScore, nodes []corev1.Node, job *gryviav1.GryviaAIJob, usage map[string]int64) []NodeScore {
	free := make(map[string]int64, len(nodes))
	for _, node := range nodes {
		free[node.Name] = availableJobGPUs(node, job, usage)
	}
	sort.SliceStable(scored, func(i, j int) bool {
		return free[scored[i].NodeName] < free[scored[j].NodeName]
	})
	return scored
}
