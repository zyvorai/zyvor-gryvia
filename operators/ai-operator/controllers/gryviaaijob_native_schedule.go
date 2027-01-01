// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"errors"
	"fmt"
	"math"
	"strconv"
	"strings"
	"time"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/equality"
	"k8s.io/apimachinery/pkg/api/meta"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/apimachinery/pkg/util/validation"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/yaml"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

const (
	AnnotationNativeQueue       = "gryvia.io/native-queue"
	AnnotationGPUShare          = scheduler.AnnotationGPUShare
	AnnotationGPUIsolation      = scheduler.AnnotationGPUIsolation
	AnnotationNativePreemptible = "gryvia.io/native-preemptible"
)

// NativeWorkloadFromAIJob converts the existing GryviaAIJob into the native
// fair-share/gang scheduler model without creating another workload CRD.
func NativeWorkloadFromAIJob(job *gryviav1.GryviaAIJob) (scheduler.NativeWorkload, error) {
	if err := scheduler.ValidateFragmentation(job); err != nil {
		return scheduler.NativeWorkload{}, err
	}
	if err := scheduler.ValidateFleet(job); err != nil {
		return scheduler.NativeWorkload{}, err
	}
	if err := scheduler.ValidateAccelerator(job); err != nil {
		return scheduler.NativeWorkload{}, err
	}
	device := string(scheduler.AcceleratorResource(job))
	if scheduler.UsesDRA(job) {
		device = "dra" // unknown extended-resource capacity; never a preemption victim
	}
	queue := job.Annotations[AnnotationNativeQueue]
	if queue == "" {
		queue = job.Spec.QueueName
	}
	if queue == "" {
		queue = job.Namespace
	}
	replicas := 1
	minAvailable := 1
	if job.Spec.Distributed != nil && job.Spec.Distributed.Enabled {
		replicas = int(job.Spec.Distributed.Nodes)
		minAvailable = replicas
		if min, _, ok := job.Spec.Distributed.ElasticBounds(); ok {
			minAvailable = int(min)
		}
	}
	share, err := scheduler.ParseGPUShare(job.Annotations, scheduler.GPUsPerPlacedNode(job))
	if err != nil {
		return scheduler.NativeWorkload{}, err
	}
	if share.MilliGPU == 0 {
		share.MilliGPU = int64(scheduler.GPUsPerPlacedNode(job)) * scheduler.MilliGPU
	}
	resources, err := nativeJobResources(job, share.MemoryMiB)
	if err != nil {
		return scheduler.NativeWorkload{}, err
	}
	if _, err := resources.Scale(int64(replicas)); err != nil {
		return scheduler.NativeWorkload{}, err
	}
	return scheduler.NativeWorkload{
		ID:              job.Namespace + "/" + job.Name,
		DeviceResource:  device,
		Queue:           queue,
		Priority:        job.Spec.Priority,
		CreatedAt:       job.CreationTimestamp.Time,
		Replicas:        replicas,
		MinAvailable:    minAvailable,
		GPUPerPod:       share.MilliGPU,
		ResourcesPerPod: resources,
		Preemptible:     job.Annotations[AnnotationNativePreemptible] == "true",
	}, nil
}

// nativeJobResources accounts declared trainer requests, not live utilization,
// injected sidecars, or inferred GPU memory. A limit acts as the request if
// the request is omitted, as it does when Kubernetes defaults the pod.
func nativeJobResources(job *gryviav1.GryviaAIJob, vram int64) (scheduler.NativeResources, error) {
	spec := job.Spec.Resources
	request := func(name corev1.ResourceName) (int64, error) {
		q, ok := spec.Requests[name]
		if !ok {
			q = spec.Limits[name]
		}
		if q.Sign() < 0 {
			return 0, fmt.Errorf("negative native resource request %s", name)
		}
		if name == corev1.ResourceCPU {
			if q.Cmp(*resource.NewMilliQuantity(math.MaxInt64, resource.DecimalSI)) > 0 {
				return 0, fmt.Errorf("native CPU request overflows")
			}
			return q.MilliValue(), nil
		}
		if q.Cmp(*resource.NewQuantity(math.MaxInt64, resource.BinarySI)) > 0 {
			return 0, fmt.Errorf("native memory request overflows")
		}
		bytes := q.Value()
		mib := bytes / (1 << 20)
		if bytes%(1<<20) != 0 {
			mib++
		}
		return mib, nil
	}
	cpu, err := request(corev1.ResourceCPU)
	if err != nil {
		return scheduler.NativeResources{}, err
	}
	memory, err := request(corev1.ResourceMemory)
	if err != nil {
		return scheduler.NativeResources{}, err
	}
	// Full-GPU requests can declare a VRAM estimate too; ParseGPUShare only
	// reads it for fractional requests.
	if raw := job.Annotations[scheduler.AnnotationGPUMemory]; raw != "" && job.Annotations[AnnotationGPUShare] == "" {
		vram, err = strconv.ParseInt(strings.TrimSpace(raw), 10, 64)
		if err != nil || vram < 0 {
			return scheduler.NativeResources{}, fmt.Errorf("invalid GPU memory MiB %q", raw)
		}
	}
	return scheduler.NativeResources{CPUMilli: cpu, MemoryMiB: memory, VRAMMiB: vram}, nil
}

// NativeAllocationFromAIJob converts active Gryvia jobs into scheduler accounting.
// A job holds the shape it was admitted with. status.gpusAllocated is not used: it counts whole
// GPUs (a half-GPU share would count as one) and objects written earlier hold the per-pod number.
func NativeAllocationFromAIJob(job *gryviav1.GryviaAIJob) (scheduler.NativeAllocation, bool, error) {
	switch job.Status.Phase {
	case "Scheduling", "Running":
	case PhasePreempted:
		if !meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativePreemptionDraining) {
			return scheduler.NativeAllocation{}, false, nil
		}
	case "Pending":
		if !meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeAdmitted) {
			return scheduler.NativeAllocation{}, false, nil
		}
	default:
		return scheduler.NativeAllocation{}, false, nil
	}
	w, err := NativeWorkloadFromAIJob(job)
	if err != nil {
		return scheduler.NativeAllocation{}, false, err
	}
	if w.Replicas <= 0 || w.GPUPerPod < 0 || (w.GPUPerPod > 0 && int64(w.Replicas) > math.MaxInt64/w.GPUPerPod) {
		return scheduler.NativeAllocation{}, false, fmt.Errorf("invalid native allocated GPU shape")
	}
	resources, err := w.ResourcesPerPod.Scale(int64(w.Replicas))
	if err != nil {
		return scheduler.NativeAllocation{}, false, err
	}
	return scheduler.NativeAllocation{
		WorkloadID: w.ID, DeviceResource: w.DeviceResource, Queue: w.Queue, Priority: w.Priority, GPU: int64(w.Replicas) * w.GPUPerPod, Preemptible: w.Preemptible && job.Status.Phase != PhasePreempted && !scheduler.UsesDRA(job),
		Resources: resources,
	}, true, nil
}

const (
	// ConditionNativeQueued marks a job held by the native queue scheduler (phase Queued).
	ConditionNativeQueued = "NativeQueued"
	// ConditionNativeAdmitted marks a job the gate admitted. It counts against queue usage while the job is
	// still Pending (placement not finished), so concurrent admissions cannot over-commit capacity.
	ConditionNativeAdmitted = "NativeAdmitted"
	// NativeConfigMapName / NativeConfigNamespace locate the queue policy (deploy/native-scheduler-config.yaml).
	NativeConfigMapName   = "gryvia-native-scheduler"
	NativeConfigNamespace = "gryvia-system"
	nativeRequeue         = 15 * time.Second
	gpuResource           = corev1.ResourceName("nvidia.com/gpu")
)

type nativePolicyFile struct {
	DRADrivers           []string                  `json:"draDrivers"`
	DeadlineOrdering     bool                      `json:"deadlineOrdering"`
	PredictiveBackfill   bool                      `json:"predictiveBackfill"`
	BackfillSafetyMargin string                    `json:"backfillSafetyMargin"`
	CheckpointPreemption bool                      `json:"checkpointPreemption"`
	DominantCapacity     scheduler.NativeResources `json:"dominantCapacity"`
	BackfillHoldAfter    string                    `json:"backfillHoldAfter"`
	Queues               []struct {
		Name         string  `json:"name"`
		Parent       string  `json:"parent"`
		GuaranteeGPU int64   `json:"guaranteeGPU"`
		MaxGPU       int64   `json:"maxGPU"`
		Weight       float64 `json:"weight"`
		Borrow       bool    `json:"borrow"`
		Preemptible  bool    `json:"preemptible"`
	} `json:"queues"`
}

func isNativeQueued(job *gryviav1.GryviaAIJob) bool {
	return meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeQueued)
}

func (r *GryviaAIJobReconciler) nativeEngine(ctx context.Context) (*scheduler.NativeQueueEngine, bool, error) {
	var cm corev1.ConfigMap
	if err := r.Get(ctx, types.NamespacedName{Namespace: NativeConfigNamespace, Name: NativeConfigMapName}, &cm); err != nil {
		return nil, false, err
	}
	var f nativePolicyFile
	if err := yaml.Unmarshal([]byte(cm.Data["policy.yaml"]), &f); err != nil {
		return nil, false, fmt.Errorf("policy.yaml: %w", err)
	}
	var pols []scheduler.NativeQueuePolicy
	for _, q := range f.Queues {
		pols = append(pols, scheduler.NativeQueuePolicy{Name: q.Name, Parent: q.Parent, GuaranteeGPU: q.GuaranteeGPU,
			MaxGPU: q.MaxGPU, Weight: q.Weight, Borrow: q.Borrow, Preemptible: q.Preemptible})
	}
	engine, err := scheduler.NewNativeQueueEngine(pols)
	if err != nil {
		return nil, false, err
	}
	var hold time.Duration
	if f.BackfillHoldAfter != "" {
		hold, err = time.ParseDuration(f.BackfillHoldAfter)
		if err != nil {
			return nil, false, fmt.Errorf("backfillHoldAfter: %w", err)
		}
	}
	if err := engine.ConfigureFairShare(f.DominantCapacity, hold); err != nil {
		return nil, false, err
	}
	engine.DRADrivers = map[string]bool{}
	for _, driver := range f.DRADrivers {
		if len(validation.IsDNS1123Subdomain(driver)) != 0 || engine.DRADrivers[driver] {
			return nil, false, fmt.Errorf("invalid or duplicate native DRA driver %q", driver)
		}
		engine.DRADrivers[driver] = true
	}
	engine.DeadlineOrdering = f.DeadlineOrdering
	engine.PredictiveBackfill = f.PredictiveBackfill
	engine.BackfillSafetyMargin = 5 * time.Minute
	if f.BackfillSafetyMargin != "" {
		margin, err := time.ParseDuration(f.BackfillSafetyMargin)
		if err != nil || margin < 0 {
			return nil, false, fmt.Errorf("backfillSafetyMargin must be a non-negative duration")
		}
		engine.BackfillSafetyMargin = margin
	}
	if f.CheckpointPreemption && !r.CheckpointGuard {
		return nil, false, fmt.Errorf("checkpointPreemption requires the checkpoint guard")
	}
	return engine, f.CheckpointPreemption, nil
}

// nativeQueueGate runs the native DRF/gang/preemption admission for a Pending (or native-Queued) job.
// It fails closed while policy, workload or capacity cannot be validated.
// done=true means the gate handled the reconcile (job queued, or released back to Pending).
func (r *GryviaAIJobReconciler) nativeQueueGate(ctx context.Context, job *gryviav1.GryviaAIJob) (bool, ctrl.Result, error) {
	if !r.NativeQueueScheduler || (job.Status.Phase != PhasePending && !(job.Status.Phase == PhaseQueued && isNativeQueued(job))) {
		return false, ctrl.Result{}, nil
	}
	// CPU-only work does not consume GPU queue capacity.
	if scheduler.GPUsPerPlacedNode(job) == 0 && job.Annotations[AnnotationGPUShare] == "" {
		return false, ctrl.Result{}, nil
	}
	// What is known about the job's queue, filled in as the gate reads it; used to explain a wait.
	var engine *scheduler.NativeQueueEngine
	var allocs []scheduler.NativeAllocation
	queueName := ""
	queue := func(reason, message string) (bool, ctrl.Result, error) {
		base := job.DeepCopy()
		job.Status.Phase = PhaseQueued
		job.Status.Message = message
		job.Status.QueueExplanation = nativeQueueExplanation(reason, message, queueName, engine, allocs)
		meta.RemoveStatusCondition(&job.Status.Conditions, ConditionNativeAdmitted)
		meta.RemoveStatusCondition(&job.Status.Conditions, ConditionNativeDRAPool)
		meta.RemoveStatusCondition(&job.Status.Conditions, ConditionAdmissionUnchecked)
		meta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{Type: ConditionNativeQueued,
			Status: metav1.ConditionTrue, Reason: reason, Message: message, LastTransitionTime: metav1.Now()})
		if err := r.Status().Patch(ctx, job, client.MergeFrom(base)); err != nil {
			return true, ctrl.Result{}, err
		}
		return true, ctrl.Result{RequeueAfter: nativeRequeue}, nil
	}
	fail := func(reason string, err error) (bool, ctrl.Result, error) {
		return queue(reason, "native queue admission blocked: "+err.Error())
	}
	var err error
	var checkpointPreemption bool
	engine, checkpointPreemption, err = r.nativeEngine(ctx)
	if err != nil {
		return fail("NativePolicyUnavailable", err)
	}
	w, err := NativeWorkloadFromAIJob(job)
	if err != nil {
		return fail("NativeWorkloadInvalid", err)
	}
	queueName = w.Queue
	if scheduler.UsesDRA(job) {
		pool, err := r.nativeDRAPool(ctx, job, engine)
		if err != nil {
			return fail("NativeDRAUnsupported", err)
		}
		w.DeviceResource = pool
		if c := meta.FindStatusCondition(job.Status.Conditions, ConditionNativeDRAPool); c != nil && c.Message != pool {
			return queue("NativeDRAPoolChanged", "DRA class changed; replan reservation")
		}
	}
	if !meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeAdmitted) {
		if err := r.enrichNativePending(ctx, job, &w, engine); err != nil {
			return fail("NativeWorkloadInvalid", err)
		}
	}
	if err := engine.ValidateQueue(w.Queue); err != nil {
		return fail("NativeQueueUnknown", err)
	}
	var jobs gryviav1.GryviaAIJobList
	if err := r.List(ctx, &jobs); err != nil {
		return fail("NativeListFailed", err)
	}
	now := time.Now()
	draining := false
	var draErr error
	for i := range jobs.Items {
		j := &jobs.Items[i]
		if j.Namespace == job.Namespace && j.Name == job.Name {
			continue
		}
		if scheduler.GPUsPerPlacedNode(j) == 0 && j.Annotations[AnnotationGPUShare] == "" {
			continue
		}
		a, active, err := NativeAllocationFromAIJob(j)
		if err != nil {
			return fail("NativeAccountingInvalid", err)
		}
		if active {
			if scheduler.UsesDRA(j) && len(engine.DRADrivers) > 0 {
				pool, err := r.activeDRAPool(ctx, j, engine)
				if err != nil {
					draErr = fmt.Errorf("cannot resolve active DRA workload %s/%s: %w", j.Namespace, j.Name, err)
				} else {
					a.DeviceResource = pool
				}
			}
			if j.Status.Phase == PhasePreempted {
				draining = true
			}
			if checkpointPreemption && !guardedPreemptionEligible(j) {
				a.Preemptible = false
			}
			if engine.PredictiveBackfill && !scheduler.UsesDRA(j) && j.Status.Phase == PhaseRunning {
				var batch batchv1.Job
				if err := r.Get(ctx, types.NamespacedName{Namespace: j.Namespace, Name: j.Name}, &batch); err == nil {
					a.ExpectedRelease = nativeExpectedRelease(j, &batch, now)
				}
			}
			allocs = append(allocs, a)
		}
	}
	var nodes corev1.NodeList
	if err := r.List(ctx, &nodes); err != nil {
		return fail("NativeListFailed", err)
	}
	totals := map[string]int64{}
	for _, n := range nodes.Items {
		for device, q := range n.Status.Allocatable {
			if !scheduler.IsAcceleratorResource(device) {
				continue
			}
			count := q.Value()
			if count < 0 || count > (math.MaxInt64-totals[string(device)])/scheduler.MilliGPU {
				return fail("NativeAccountingInvalid", fmt.Errorf("invalid capacity for %s", device))
			}
			totals[string(device)] += count * scheduler.MilliGPU
		}
	}
	var inventory scheduler.DRAInventory
	if len(engine.DRADrivers) > 0 && draErr == nil {
		inventory, draErr = r.loadDRAInventory(ctx)
		if draErr == nil {
			credits := r.draCredits(ctx, inventory, nodes.Items, jobs.Items, allocs)
			for driver := range engine.DRADrivers {
				key := draPoolPrefix + driver
				byNode := inventory.FreeByNode(driver)
				var count int64
				for _, node := range nodes.Items {
					if node.Spec.Unschedulable {
						continue
					}
					for _, cond := range node.Status.Conditions {
						if cond.Type == corev1.NodeReady && cond.Status == corev1.ConditionTrue {
							count += byNode[node.Name]
							break
						}
					}
				}
				if count > (math.MaxInt64-credits[key])/scheduler.MilliGPU {
					draErr = fmt.Errorf("DRA capacity overflows")
					break
				}
				totals[key] = count*scheduler.MilliGPU + credits[key]
			}
		}
	}
	if scheduler.UsesDRA(job) && draErr != nil {
		return fail("NativeDRAInventoryUnavailable", draErr)
	}
	draCaps := map[string]int64{}
	setDRACap := func(w scheduler.NativeWorkload, j *gryviav1.GryviaAIJob) {
		driver, ok := strings.CutPrefix(w.DeviceResource, draPoolPrefix)
		if !ok || draErr != nil {
			return
		}
		count := scheduler.DRAFitDevices(inventory.FreeByNode(driver), nodes.Items,
			r.buildNodeSelector(j), j.Spec.Tolerations, w.GPUPerPod/scheduler.MilliGPU)
		draCaps[w.ID] = count * scheduler.MilliGPU
	}
	setDRACap(w, job)
	usedByDevice := map[string]int64{}
	for _, a := range allocs {
		key := scheduler.NativeDeviceKey(a.DeviceResource)
		if a.GPU < 0 || a.GPU > math.MaxInt64-usedByDevice[key] {
			return fail("NativeAccountingInvalid", fmt.Errorf("invalid allocation for %s", key))
		}
		usedByDevice[key] += a.GPU
	}
	freeFor := func(w scheduler.NativeWorkload) int64 {
		key := scheduler.NativeDeviceKey(w.DeviceResource)
		free := totals[key] - usedByDevice[key]
		if free < 0 {
			return 0
		}
		if strings.HasPrefix(key, draPoolPrefix) {
			if draErr != nil {
				return 0
			}
			if cap := draCaps[w.ID]; free > cap {
				return cap
			}
		}
		return free
	}
	free := freeFor(w)

	// Order all waiting jobs before admitting the current reconcile. Skip blocked
	// heads; already-admitted Pending jobs retain their reservation while placing.
	if !meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeAdmitted) {
		pending := []scheduler.NativeWorkload{w}
		for i := range jobs.Items {
			j := &jobs.Items[i]
			if j.Namespace == job.Namespace && j.Name == job.Name {
				continue
			}
			if !j.DeletionTimestamp.IsZero() || j.Annotations["gryvia.io/cancel"] == "true" {
				continue
			}
			if j.Status.Phase != PhasePending && !(j.Status.Phase == PhaseQueued && isNativeQueued(j)) {
				continue
			}
			if meta.IsStatusConditionTrue(j.Status.Conditions, ConditionNativeAdmitted) {
				continue
			}
			other, err := NativeWorkloadFromAIJob(j)
			if err != nil || other.GPUPerPod <= 0 {
				continue
			}
			if scheduler.UsesDRA(j) {
				if draErr != nil || r.validateAcceleratorBackend(j) != nil {
					continue
				}
				pool, err := r.nativeDRAPool(ctx, j, engine)
				if err != nil {
					continue
				}
				other.DeviceResource = pool
				setDRACap(other, j)
			}
			if err := r.enrichNativePending(ctx, j, &other, engine); err != nil {
				continue // malformed deadline does not poison other workloads
			}
			if _, known := engine.Policies[other.Queue]; known {
				if _, err := engine.Order([]scheduler.NativeWorkload{other}, allocs); err == nil {
					pending = append(pending, other)
				}
			}
		}
		ordered, err := engine.Order(pending, allocs)
		if err != nil {
			return fail("NativeOrderInvalid", err)
		}
		now = time.Now()
		var protectedStart time.Time
		var protectedID string
		for _, candidate := range ordered {
			candidateFree := freeFor(candidate)
			candidateTotal := totals[scheduler.NativeDeviceKey(candidate.DeviceResource)]
			candidatePlan, candidateErr := engine.PlanAdmission(candidate, allocs, candidateFree)
			if candidateErr != nil || !candidatePlan.Allow || candidatePlan.NeedGPU < int64(candidate.Replicas)*candidate.GPUPerPod || (len(candidatePlan.Victims) > 0 && (draining || (r.CheckpointGuard && !checkpointPreemption))) {
				if protectedStart.IsZero() && !strings.HasPrefix(candidate.DeviceResource, draPoolPrefix) {
					if at, ok := engine.PredictStart(candidate, allocs, candidateTotal, now); ok {
						if candidate.ID == w.ID {
							break
						}
						protectedStart, protectedID = at, candidate.ID
						continue
					}
				}
				if !strings.HasPrefix(candidate.DeviceResource, draPoolPrefix) && engine.HoldForBackfill(candidate, allocs, candidateFree, candidateTotal, now) {
					if candidate.ID != w.ID {
						return queue("BackfillCapacityHeld", "holding GPU capacity for aged workload "+candidate.ID)
					}
					break
				}
				continue
			}
			if !protectedStart.IsZero() && !engine.CanPredictivelyBackfill(candidate, candidatePlan, now, protectedStart) {
				if candidate.ID == w.ID {
					return queue("PredictiveBackfillHeld", fmt.Sprintf("holding capacity for %s (estimated start %s); workload cannot fit the backfill window", protectedID, protectedStart.UTC().Format(time.RFC3339)))
				}
				continue
			}
			if candidate.ID != w.ID {
				return queue("WaitingForQueueOrder", "waiting behind "+candidate.ID+" in native queue order")
			}
			break
		}
	}
	plan, err := engine.PlanAdmission(w, allocs, free)
	if err == nil && plan.NeedGPU < int64(w.Replicas)*w.GPUPerPod {
		// The workload builder cannot consume a partial replica reservation yet.
		// Never admit a partial plan and then launch the full declared workload.
		err, plan.Reason = scheduler.ErrGangUnsatisfied, "partial admission requires workload resizing; waiting for full declared shape"
	}
	if err == nil && len(plan.Victims) > 0 {
		if draining {
			return queue("PreemptionDraining", "waiting for previously preempted workloads to release GPU capacity")
		}
		if r.CheckpointGuard && !checkpointPreemption {
			err, plan.Reason = scheduler.ErrNoPreemptionPlan, "preemption deferred: checkpoint guard active"
		} else if checkpointPreemption {
			ready, perr := r.prepareNativePreemption(ctx, plan.Victims, job)
			if perr != nil {
				return fail("PreemptionCheckpointUnavailable", perr)
			}
			if !ready {
				return queue("PreemptionCheckpointPending", "waiting for fresh checkpoints from all selected preemption victims")
			}
		}
	}
	switch {
	case err == nil:
		for _, v := range plan.Victims {
			if perr := r.nativePreempt(ctx, v, job, checkpointPreemption); perr != nil {
				return true, ctrl.Result{}, perr
			}
		}
		if len(plan.Victims) > 0 {
			return queue("PreemptionDraining", "waiting for selected preemption victims to release GPU capacity")
		}
		if job.Status.Phase == PhaseQueued || !meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeAdmitted) ||
			(scheduler.UsesDRA(job) && !meta.IsStatusConditionTrue(job.Status.Conditions, ConditionNativeDRAPool)) {
			released := job.Status.Phase == PhaseQueued
			base := job.DeepCopy()
			job.Status.Phase = PhasePending
			job.Status.Message = ""
			job.Status.QueueExplanation = nil
			meta.RemoveStatusCondition(&job.Status.Conditions, ConditionNativeQueued)
			if scheduler.UsesDRA(job) {
				meta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{Type: ConditionNativeDRAPool,
					Status: metav1.ConditionTrue, Reason: "Reserved", Message: w.DeviceResource, LastTransitionTime: metav1.Now()})
			}
			meta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{Type: ConditionNativeAdmitted,
				Status: metav1.ConditionTrue, Reason: "Admitted", Message: plan.Reason, LastTransitionTime: metav1.Now()})
			if perr := r.Status().Patch(ctx, job, client.MergeFrom(base)); perr != nil {
				return true, ctrl.Result{}, perr
			}
			if released {
				return true, ctrl.Result{Requeue: true}, nil
			}
		}
		return false, ctrl.Result{}, nil
	case errors.Is(err, scheduler.ErrQuotaExceeded), errors.Is(err, scheduler.ErrGangUnsatisfied), errors.Is(err, scheduler.ErrNoPreemptionPlan):
		if scheduler.UsesDRA(job) && !errors.Is(err, scheduler.ErrQuotaExceeded) && free < int64(w.Replicas)*w.GPUPerPod {
			return queue("NativeDRAWaitingForDevices", fmt.Sprintf("DRA pool %s: %d of %d requested devices fit available node-local capacity (%d unsupported or incomplete pools skipped)", w.DeviceResource, free/scheduler.MilliGPU, int64(w.Replicas)*w.GPUPerPod/scheduler.MilliGPU, inventory.SkippedPools))
		}
		msg := fmt.Sprintf("queued by native scheduler: %s (%v)", plan.Reason, err)
		category := categoryInsufficientCapacity
		if errors.Is(err, scheduler.ErrQuotaExceeded) || plan.Reason == "borrowing disabled and guarantee exhausted" {
			category = categoryQuotaExhausted
		}
		explanation := nativeQueueExplanation(category, msg, queueName, engine, allocs)
		if !isNativeQueued(job) || job.Status.Message != msg || !equality.Semantic.DeepEqual(job.Status.QueueExplanation, explanation) {
			base := job.DeepCopy()
			job.Status.Phase = PhaseQueued
			job.Status.Message = msg
			job.Status.QueueExplanation = explanation
			meta.RemoveStatusCondition(&job.Status.Conditions, ConditionNativeAdmitted)
			meta.RemoveStatusCondition(&job.Status.Conditions, ConditionNativeDRAPool)
			meta.SetStatusCondition(&job.Status.Conditions, metav1.Condition{Type: ConditionNativeQueued,
				Status: metav1.ConditionTrue, Reason: "WaitingForCapacity", Message: msg, LastTransitionTime: metav1.Now()})
			if perr := r.Status().Patch(ctx, job, client.MergeFrom(base)); perr != nil {
				return true, ctrl.Result{}, perr
			}
			if r.Recorder != nil {
				r.Recorder.Event(job, corev1.EventTypeNormal, "NativeQueued", msg)
			}
		}
		return true, ctrl.Result{RequeueAfter: nativeRequeue}, nil
	default:
		return fail("NativePlanFailed", err)
	}
}

// nativePreempt marks one victim Preempted; the existing PhasePreempted path tears its workload down.
func (r *GryviaAIJobReconciler) nativePreempt(ctx context.Context, v scheduler.PreemptionVictim, by *gryviav1.GryviaAIJob, checkpointRequired bool) error {
	victim, err := r.nativeVictim(ctx, v, by)
	if err != nil {
		return err
	}
	// A cancelled or edited requester must be replanned, not evict more work.
	var requester gryviav1.GryviaAIJob
	if err := r.Get(ctx, types.NamespacedName{Namespace: by.Namespace, Name: by.Name}, &requester); err != nil {
		return err
	}
	if requester.UID != by.UID || requester.Generation != by.Generation || requester.Annotations[AnnotationCancel] == "true" ||
		!requester.DeletionTimestamp.IsZero() || (requester.Status.Phase != PhasePending &&
		!(requester.Status.Phase == PhaseQueued && isNativeQueued(&requester))) {
		return fmt.Errorf("native preemption requester changed; replan")
	}
	planned, err := NativeWorkloadFromAIJob(by)
	if err != nil {
		return err
	}
	fresh, err := NativeWorkloadFromAIJob(&requester)
	if err != nil {
		return err
	}
	if fresh.Queue != planned.Queue || fresh.Priority != planned.Priority || fresh.Replicas != planned.Replicas ||
		fresh.MinAvailable != planned.MinAvailable || fresh.GPUPerPod != planned.GPUPerPod || fresh.DeviceResource != planned.DeviceResource {
		return fmt.Errorf("native preemption requester allocation changed; replan")
	}
	if checkpointRequired {
		ready, err := r.preemptionCheckpoint(ctx, victim, &requester, time.Now(), false)
		if err != nil {
			return err
		}
		if !ready {
			return fmt.Errorf("native preemption checkpoint is not current; replan")
		}
	}
	base := victim.DeepCopy()
	victim.Status.Phase = PhasePreempted
	victim.Status.Message = fmt.Sprintf("preempted by %s/%s (native scheduler)", by.Namespace, by.Name)
	meta.SetStatusCondition(&victim.Status.Conditions, metav1.Condition{
		Type: ConditionNativePreemptionDraining, Status: metav1.ConditionTrue, Reason: "EvictionStarted",
		Message: "GPU allocation held until workload and nonterminal pods disappear", LastTransitionTime: metav1.Now(),
	})
	if err := r.Status().Patch(ctx, victim, client.MergeFromWithOptions(base, client.MergeFromWithOptimisticLock{})); err != nil {
		return err
	}
	if r.Recorder != nil {
		r.Recorder.Event(victim, corev1.EventTypeWarning, "NativePreempted", victim.Status.Message)
	}
	return nil
}

// applyNativeGPUShare applies the fractional-GPU runtime plan (gryvia.io/gpu-share) to the trainer container.
func applyNativeGPUShare(job *gryviav1.GryviaAIJob, annotations map[string]string, spec *corev1.PodSpec) {
	if job.Annotations[AnnotationGPUShare] == "" {
		return
	}
	req, err := scheduler.ParseGPUShare(job.Annotations, scheduler.GPUsPerPlacedNode(job))
	if err != nil {
		return
	}
	plan, err := scheduler.PlanGPURuntime(req, nil)
	if err != nil {
		return
	}
	pod := corev1.Pod{ObjectMeta: metav1.ObjectMeta{Annotations: annotations}, Spec: *spec}
	if err := scheduler.ApplyRuntimePlan(&pod, 0, plan); err != nil {
		return
	}
	*spec = pod.Spec
}
