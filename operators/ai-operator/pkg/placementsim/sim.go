// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

// Package placementsim replays a Janus-style cluster and workload through the
// operator's real placement code (scheduler.FindOptimalNodesHeld) with a fake
// Kubernetes client, and reports makespan, wait and GPU utilisation. It needs no
// GPUs; it checks placement quality, not NCCL, RDMA or training performance.
//
// Modelled: exclusive device pools, fixed-shape jobs, FIFO/backfill, node-local
// capacity and required rack/block grouping. Not modelled: runtime topology
// penalties, DRA claims, preemption, or GPU memory as a hard constraint.
package placementsim

import (
	"context"
	"fmt"
	"math"
	"sort"
	"strings"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/yaml"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

// Node is one simulated node.
type Node struct {
	ID       string
	GPUs     int
	Profile  string
	MemoryGB int
	Resource string
	Rack     string
	IBBlock  string
}

// Job is one simulated job.
type Job struct {
	ID               string  `json:"id"`
	Name             string  `json:"name"`
	Arrival          float64 `json:"arrival_time"`
	Runtime          float64 `json:"runtime"`
	GPUCount         int     `json:"gpu_count"`
	GPUMemoryGB      int     `json:"gpu_memory_gb"`
	Resource         string  `json:"accelerator_resource,omitempty"`
	Profile          string  `json:"gpu_profile,omitempty"`
	Nodes            int     `json:"nodes,omitempty"`
	GPUsPerNode      int     `json:"gpus_per_node,omitempty"`
	RequiredTopology string  `json:"required_topology,omitempty"`
}

// Result are the headline numbers; the names follow Janus' metrics.json.
type Result struct {
	Makespan               float64               `json:"makespan"`
	MeanWait               float64               `json:"mean_wait_time"`
	GPUUtilization         float64               `json:"gpu_utilization"`
	JobsCompleted          int                   `json:"jobs_completed"`
	JobsTotal              int                   `json:"jobs_total"`
	Unschedulable          int                   `json:"jobs_unschedulable"`
	MemoryViolation        int                   `json:"memory_violations"`
	P50Wait                float64               `json:"p50_wait_time"`
	P95Wait                float64               `json:"p95_wait_time"`
	MaxWait                float64               `json:"max_wait_time"`
	PeakQueued             int                   `json:"peak_queued"`
	ReservedGPUSeconds     float64               `json:"reserved_gpu_seconds"`
	OverreservedGPUSeconds float64               `json:"overreserved_gpu_seconds"`
	ForecastSamples        int                   `json:"forecast_samples"`
	ForecastMAE            float64               `json:"forecast_mean_absolute_error"`
	Fragmentation          []FragmentationMetric `json:"fragmentation"`
	ResourceUtilization    []ResourceUtilization `json:"resource_utilization"`
	Trace                  []JobTrace            `json:"trace,omitempty"`
}

type clusterFile struct {
	Cluster struct {
		Nodes []struct {
			ID       string `json:"id"`
			Resource string `json:"accelerator_resource"`
			Rack     string `json:"rack"`
			IBBlock  string `json:"ib_block"`
			GPUs     []struct {
				Profile string `json:"profile"`
			} `json:"gpus"`
		} `json:"nodes"`
	} `json:"cluster"`
	Workload struct {
		Path string `json:"path"`
	} `json:"workload"`
}

type workloadFile struct {
	Jobs []Job `json:"jobs"`
}

// ParseCluster reads a Janus cluster YAML. memoryGB maps profile name to GPU memory.
func ParseCluster(b []byte, memoryGB map[string]int) ([]Node, string, error) {
	var f clusterFile
	if err := yaml.Unmarshal(b, &f); err != nil {
		return nil, "", err
	}
	var nodes []Node
	for _, n := range f.Cluster.Nodes {
		if len(n.GPUs) == 0 {
			continue
		}
		p := n.GPUs[0].Profile
		for _, gpu := range n.GPUs {
			if gpu.Profile != p {
				return nil, "", fmt.Errorf("node %s mixes hardware profiles; simulator requires a uniform device pool", n.ID)
			}
		}
		nodes = append(nodes, Node{ID: n.ID, GPUs: len(n.GPUs), Profile: p, MemoryGB: memoryGB[p], Resource: n.Resource, Rack: n.Rack, IBBlock: n.IBBlock})
	}
	if len(nodes) == 0 {
		return nil, "", fmt.Errorf("cluster has no GPU nodes")
	}
	return nodes, f.Workload.Path, nil
}

// ParseWorkload reads a Janus workload YAML.
func ParseWorkload(b []byte) ([]Job, error) {
	var f workloadFile
	if err := yaml.Unmarshal(b, &f); err != nil {
		return nil, err
	}
	return f.Jobs, nil
}

type running struct {
	job   Job
	end   float64
	nodes map[string]int // node -> GPUs held
}

// Options tune the queue discipline.
type Options struct {
	// Backfill lets a later job start when an earlier one does not fit (Janus' fifo does).
	Backfill bool
	// Strategy is the gryvia.io/placement-strategy annotation put on every job ("" = default spread).
	Strategy             string
	FragmentationProfile string
	Trace                bool
}

// Run simulates the workload on the cluster.
func Run(nodes []Node, jobs []Job, opt Options) (Result, error) {
	if err := validateInput(nodes, jobs, opt); err != nil {
		return Result{}, err
	}
	profile, err := scheduler.ParseFragmentationProfile(opt.FragmentationProfile)
	if err != nil {
		return Result{}, err
	}
	ctx := context.Background()
	scheme := runtime.NewScheme()
	if err := corev1.AddToScheme(scheme); err != nil {
		return Result{}, err
	}
	if err := gryviav1.AddToScheme(scheme); err != nil {
		return Result{}, err
	}
	c := fake.NewClientBuilder().WithScheme(scheme).Build()
	totalGPUs := int64(0)
	resourceCapacity := map[string]int64{}
	resourceSeconds := map[string]float64{}
	byName := map[string]Node{}
	nodeIndex := map[string]int{}
	for index, n := range nodes {
		nodeIndex[n.ID] = index
		totalGPUs += int64(n.GPUs)
		resourceCapacity[canonicalResource(n.Resource)] += int64(n.GPUs)
		byName[n.ID] = n
		node := &corev1.Node{
			ObjectMeta: metav1.ObjectMeta{Name: n.ID, Labels: map[string]string{
				"gryvia.io/gpu": n.Profile, "gryvia.io/gpu-count": fmt.Sprint(n.GPUs),
				"gryvia.io/gpu-memory": fmt.Sprint(n.MemoryGB), scheduler.LabelRack: n.Rack, scheduler.LabelIBBlock: n.IBBlock}},
			Status: corev1.NodeStatus{
				Conditions:  []corev1.NodeCondition{{Type: corev1.NodeReady, Status: corev1.ConditionTrue}},
				Allocatable: corev1.ResourceList{corev1.ResourceName(canonicalResource(n.Resource)): *resource.NewQuantity(int64(n.GPUs), resource.DecimalSI)},
			},
		}
		if err := c.Create(ctx, node); err != nil {
			return Result{}, err
		}
	}

	pending := append([]Job(nil), jobs...)
	sort.SliceStable(pending, func(i, j int) bool { return pending[i].Arrival < pending[j].Arrival })
	res := Result{JobsTotal: len(jobs), Fragmentation: initFragmentation(nodes, profile)}
	traces := map[string]*JobTrace{}
	shapes := map[string]jobShape{}
	jobIndex := map[string]int{}
	for index, j := range pending {
		jobIndex[j.ID] = index
		traces[j.ID] = &JobTrace{ID: j.ID, Arrival: j.Arrival}
		shapes[j.ID] = shapeFor(j, nodes)
	}
	var runs []*running
	var now, waitSum, forecastError float64
	var waits []float64
	var queue []Job

	place := func(j Job) (*running, error) {
		shape := shapes[j.ID]
		spec := gryviav1.GryviaAIJobSpec{GPUs: int32(j.GPUCount), GpuType: j.Profile}
		if shape.replicas > 1 {
			spec.Distributed = &gryviav1.DistributedConfig{Enabled: true, Nodes: int32(shape.replicas), GpusPerNode: int32(shape.per)}
		}
		annotations := map[string]string{}
		if opt.Strategy != "" && opt.Strategy != "spread" {
			annotations[scheduler.AnnotationPlacementStrategy] = opt.Strategy
		}
		if opt.Strategy == scheduler.StrategyFragmentation {
			annotations[scheduler.AnnotationFragmentationProfile] = opt.FragmentationProfile
		}
		if j.RequiredTopology != "" {
			annotations[scheduler.AnnotationRequiredTopology] = j.RequiredTopology
		}
		if strings.HasPrefix(shape.resource, "nvidia.com/mig-") {
			spec.MigProfile = strings.TrimPrefix(shape.resource, "nvidia.com/mig-")
		} else if j.Resource != "" {
			annotations[scheduler.AnnotationAcceleratorResource] = shape.resource
		}
		job := &gryviav1.GryviaAIJob{ObjectMeta: metav1.ObjectMeta{Name: j.ID, Namespace: "sim", Annotations: annotations}, Spec: spec}
		chosen, err := scheduler.FindOptimalNodesHeld(ctx, c, job, nil)
		if err != nil {
			// fitsShape already checked the modeled resource and topology predicates;
			// a discrepancy or fake-client failure should be surfaced, not swallowed.
			return nil, fmt.Errorf("job %s placement: %w", j.ID, err)
		}
		if len(chosen) != shape.replicas {
			return nil, fmt.Errorf("job %s unexpected worker placement shape", j.ID)
		}
		r := &running{job: j, end: now + j.Runtime, nodes: map[string]int{}}
		if !finite(r.end) || r.end <= now {
			return nil, fmt.Errorf("job %s runtime cannot advance simulation clock", j.ID)
		}
		for _, name := range chosen {
			g := shape.per
			r.nodes[name] = g
			if j.GPUMemoryGB > 0 && byName[name].MemoryGB > 0 && byName[name].MemoryGB < j.GPUMemoryGB {
				res.MemoryViolation++
			}
			pod := &corev1.Pod{
				ObjectMeta: metav1.ObjectMeta{Name: fmt.Sprintf("sim-%d-%d", jobIndex[j.ID], nodeIndex[name]), Namespace: "sim"},
				Spec: corev1.PodSpec{NodeName: name, Containers: []corev1.Container{{Name: "t", Resources: corev1.ResourceRequirements{
					Requests: corev1.ResourceList{corev1.ResourceName(shape.resource): *resource.NewQuantity(int64(g), resource.DecimalSI)}}}}},
				Status: corev1.PodStatus{Phase: corev1.PodRunning},
			}
			if err := c.Create(ctx, pod); err != nil {
				return nil, err
			}
		}
		start := now
		trace := traces[j.ID]
		trace.Start = &start
		trace.ReservedGPUs = shape.per * shape.replicas
		trace.Nodes = append([]string(nil), chosen...)
		if trace.PredictedStart != nil {
			res.ForecastSamples++
			forecastError += math.Abs(now - *trace.PredictedStart)
		}
		return r, nil
	}
	finish := func(r *running) error {
		for name := range r.nodes {
			p := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: fmt.Sprintf("sim-%d-%d", jobIndex[r.job.ID], nodeIndex[name]), Namespace: "sim"}}
			if err := c.Delete(ctx, p); client.IgnoreNotFound(err) != nil {
				return err
			}
		}
		trace := traces[r.job.ID]
		end := r.end
		trace.End = &end
		res.ReservedGPUSeconds += float64(trace.ReservedGPUs) * r.job.Runtime
		resourceSeconds[shapes[r.job.ID].resource] += float64(trace.ReservedGPUs) * r.job.Runtime
		res.OverreservedGPUSeconds += float64(trace.ReservedGPUs-r.job.GPUCount) * r.job.Runtime
		res.JobsCompleted++
		return nil
	}

	for len(pending) > 0 || len(queue) > 0 || len(runs) > 0 {
		for len(pending) > 0 && pending[0].Arrival <= now {
			j := pending[0]
			pending = pending[1:]
			// Never let a statically impossible shape block the entire FIFO.
			if !fitsShape(j, shapes[j.ID], nodes, nil) {
				res.Unschedulable++
				traces[j.ID].Unschedulable = true
				continue
			}
			queue = append(queue, j)
		}
		for i := 0; i < len(queue); {
			j := queue[i]
			shape := shapes[j.ID]
			if !fitsShape(j, shape, nodes, usageAt(runs, now)) {
				trace := traces[j.ID]
				if trace.PredictedStart == nil {
					if at, ok := forecastStart(j, shape, nodes, runs, now); ok {
						observed := now
						trace.ForecastAt, trace.PredictedStart = &observed, &at
					}
				}
				if !opt.Backfill {
					break
				}
				i++
				continue
			}
			r, err := place(j)
			if err != nil {
				return res, err
			}
			wait := now - j.Arrival
			waitSum += wait
			waits = append(waits, wait)
			runs = append(runs, r)
			queue = append(queue[:i], queue[i+1:]...)
		}
		if len(queue) > res.PeakQueued {
			res.PeakQueued = len(queue)
		}
		next := math.Inf(1)
		for _, r := range runs {
			next = math.Min(next, r.end)
		}
		if len(pending) > 0 {
			next = math.Min(next, pending[0].Arrival)
		}
		if math.IsInf(next, 1) {
			for _, j := range queue {
				res.Unschedulable++
				traces[j.ID].Unschedulable = true
			}
			break
		}
		sampleFragmentation(res.Fragmentation, nodes, usageAt(runs, now), next-now)
		now = next
		kept := runs[:0]
		for _, r := range runs {
			if r.end <= now {
				if err := finish(r); err != nil {
					return res, err
				}
				continue
			}
			kept = append(kept, r)
		}
		runs = kept
	}
	res.Makespan = now
	if res.JobsCompleted > 0 {
		res.MeanWait = waitSum / float64(res.JobsCompleted)
		sort.Float64s(waits)
		res.P50Wait, res.P95Wait = percentile(waits, .5), percentile(waits, .95)
		res.MaxWait = waits[len(waits)-1]
	}
	if now > 0 && totalGPUs > 0 {
		res.GPUUtilization = res.ReservedGPUSeconds / (now * float64(totalGPUs))
	}
	if res.ForecastSamples > 0 {
		res.ForecastMAE = forecastError / float64(res.ForecastSamples)
	}
	var resources []string
	for device := range resourceCapacity {
		resources = append(resources, device)
	}
	sort.Strings(resources)
	for _, device := range resources {
		metric := ResourceUtilization{Resource: device, Capacity: resourceCapacity[device], ReservedDeviceSeconds: resourceSeconds[device]}
		if now > 0 {
			metric.Utilization = metric.ReservedDeviceSeconds / (now * float64(metric.Capacity))
		}
		res.ResourceUtilization = append(res.ResourceUtilization, metric)
	}
	for i := range res.Fragmentation {
		m := &res.Fragmentation[i]
		if m.FreeDeviceSeconds > 0 {
			m.StrandedFraction = m.StrandedDeviceSeconds / m.FreeDeviceSeconds
		}
	}
	if opt.Trace {
		for _, j := range jobs {
			res.Trace = append(res.Trace, *traces[j.ID])
		}
	}
	return res, nil
}
