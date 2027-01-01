// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"regexp"
	"sort"
	"strings"
	"time"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	policyv1 "k8s.io/api/policy/v1"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/gpu-operator/api/v1"
)

const (
	maintenanceAnnotation = "gryvia.io/maintenance-policy"
	maintenanceOptIn      = "gryvia.io/allow-maintenance-eviction"
	maintenanceCondition  = "MaintenanceReady"
	maintenanceOwner      = "gryvia.io/maintenance-owner"
	maintenanceEviction   = "gryvia.io/maintenance-eviction-pod"
)

type maintenanceNode struct {
	Name string `json:"name"`
	UID  string `json:"uid"`
}

type maintenanceCheckpoint struct {
	JobUID      string          `json:"jobUID"`
	Step        int64           `json:"step"`
	SHA256      string          `json:"sha256"`
	VerifiedAt  time.Time       `json:"verifiedAt"`
	Destination maintenanceNode `json:"destination"`
}

type maintenancePolicy struct {
	Mode                    string                  `json:"mode"`
	Start                   time.Time               `json:"start"`
	End                     time.Time               `json:"end"`
	Nodes                   []maintenanceNode       `json:"nodes"`
	CheckpointMaxAgeSeconds int64                   `json:"checkpointMaxAgeSeconds"`
	MaxLostSteps            int64                   `json:"maxLostSteps"`
	Checkpoints             []maintenanceCheckpoint `json:"checkpoints"`
}

var maintenanceDigest = regexp.MustCompile("^[0-9a-f]{64}$")

func validMaintenanceNode(n maintenanceNode) bool {
	return n.Name != "" && len(n.Name) <= 253 && n.UID != "" && len(n.UID) <= 128
}

func parseMaintenancePolicy(hc *gryviav1.GryviaHealthCheck) (maintenancePolicy, error) {
	var p maintenancePolicy
	raw := hc.Annotations[maintenanceAnnotation]
	if len(raw) == 0 || len(raw) > 32768 {
		return p, fmt.Errorf("maintenance policy is empty or too large")
	}
	decoder := json.NewDecoder(strings.NewReader(raw))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&p); err != nil {
		return p, fmt.Errorf("invalid maintenance policy: %w", err)
	}
	if err := decoder.Decode(new(any)); err != io.EOF {
		return p, fmt.Errorf("maintenance policy contains trailing data")
	}
	if (p.Mode != "scheduled" && p.Mode != "failure") || p.Start.IsZero() || !p.End.After(p.Start) ||
		p.End.Sub(p.Start) > 24*time.Hour || len(p.Nodes) == 0 || len(p.Nodes) > 4 ||
		p.CheckpointMaxAgeSeconds < 30 || p.CheckpointMaxAgeSeconds > 3600 ||
		p.MaxLostSteps < 0 || p.MaxLostSteps > 100000 || len(p.Checkpoints) > 1 {
		return p, fmt.Errorf("invalid maintenance mode, bounded window, nodes or checkpoint limits")
	}
	if hc.Spec.Target.Type != "node" || len(hc.Spec.Target.Selector) == 0 ||
		hc.Spec.OnFailure == nil || !hc.Spec.OnFailure.Drain {
		return p, fmt.Errorf("maintenance requires an explicit node selector and onFailure.drain")
	}
	if hc.Spec.OnFailure.AutoRemediate || hc.Spec.Remediation != nil {
		return p, fmt.Errorf("maintenance cannot be combined with reset/reboot remediation")
	}
	seen := map[string]bool{}
	for _, n := range p.Nodes {
		if !validMaintenanceNode(n) || seen[n.Name] {
			return p, fmt.Errorf("invalid or duplicate maintenance node")
		}
		seen[n.Name] = true
	}
	jobs := map[string]bool{}
	for _, c := range p.Checkpoints {
		if c.JobUID == "" || jobs[c.JobUID] || c.Step < 0 || !maintenanceDigest.MatchString(c.SHA256) ||
			c.VerifiedAt.IsZero() || !validMaintenanceNode(c.Destination) || seen[c.Destination.Name] {
			return p, fmt.Errorf("invalid checkpoint approval or destination is a maintenance source")
		}
		jobs[c.JobUID] = true
	}
	return p, nil
}

func (r *GryviaHealthCheckReconciler) maintenanceReader() client.Reader {
	if r.APIReader != nil {
		return r.APIReader
	}
	return r.Client
}

func (r *GryviaHealthCheckReconciler) maintenanceNow() time.Time {
	if r.Now != nil {
		return r.Now()
	}
	return time.Now()
}

func maintenanceWithin(p maintenancePolicy, now time.Time) bool {
	return !now.Before(p.Start) && now.Before(p.End)
}

func maintenanceStatus(hc *gryviav1.GryviaHealthCheck, status metav1.ConditionStatus, reason, msg string) {
	meta.SetStatusCondition(&hc.Status.Conditions, metav1.Condition{
		Type: maintenanceCondition, Status: status, Reason: reason, Message: msg, ObservedGeneration: hc.Generation,
	})
}

func (r *GryviaHealthCheckReconciler) reservationNodes(ctx context.Context) (map[string]bool, error) {
	list := &unstructured.UnstructuredList{}
	list.SetGroupVersionKind(schema.GroupVersionKind{Group: "gryvia.io", Version: "v1alpha1", Kind: "GryviaReservationList"})
	if err := r.maintenanceReader().List(ctx, list); err != nil {
		return nil, fmt.Errorf("reservation inventory unavailable: %w", err)
	}
	reserved := map[string]bool{}
	for _, item := range list.Items {
		nodes, _, err := unstructured.NestedStringSlice(item.Object, "status", "allocatedNodes")
		if err != nil {
			return nil, fmt.Errorf("reservation inventory malformed: %w", err)
		}
		// Even expired status may still have a node claim during reconciliation.
		for _, name := range nodes {
			reserved[name] = true
		}
	}
	return reserved, nil
}

func maintenanceReserved(node *corev1.Node, reserved map[string]bool) bool {
	if reserved[node.Name] || node.Labels["gryvia.io/reserved-for"] != "" || node.Labels["gryvia.io/reserved-by"] != "" {
		return true
	}
	for _, taint := range node.Spec.Taints {
		if taint.Key == "gryvia.io/reserved" {
			return true
		}
	}
	return false
}

func (r *GryviaHealthCheckReconciler) maintenanceNode(ctx context.Context, ref maintenanceNode, reserved map[string]bool) (*corev1.Node, error) {
	node := &corev1.Node{}
	if err := r.maintenanceReader().Get(ctx, types.NamespacedName{Name: ref.Name}, node); err != nil {
		return nil, err
	}
	if string(node.UID) != ref.UID || node.DeletionTimestamp != nil || maintenanceReserved(node, reserved) {
		return nil, fmt.Errorf("node %s replaced, deleting or reservation-protected", ref.Name)
	}
	return node, nil
}

func maintenanceTerminal(pod *corev1.Pod) bool {
	return pod.Status.Phase == corev1.PodSucceeded || pod.Status.Phase == corev1.PodFailed
}

func maintenanceIgnored(pod *corev1.Pod) bool {
	owner := metav1.GetControllerOf(pod)
	return (owner != nil && owner.Kind == "DaemonSet") || pod.Annotations[corev1.MirrorPodAnnotationKey] != ""
}

// Conservative accounting: sum all app/init requests and overhead; it may
// overestimate an init peak but never credits capacity from an unfinished pod.
func maintenanceGPU(pod *corev1.Pod) map[corev1.ResourceName]int64 {
	out := map[corev1.ResourceName]int64{}
	isGPU := func(name corev1.ResourceName) bool {
		return strings.Contains(string(name), "/")
	}
	for _, containers := range [][]corev1.Container{pod.Spec.Containers, pod.Spec.InitContainers} {
		for _, c := range containers {
			for name, q := range c.Resources.Requests {
				if isGPU(name) {
					out[name] += q.Value()
				}
			}
			for name, q := range c.Resources.Limits {
				if _, ok := c.Resources.Requests[name]; !ok && isGPU(name) {
					out[name] += q.Value()
				}
			}
		}
	}
	for name, q := range pod.Spec.Overhead {
		if isGPU(name) {
			out[name] += q.Value()
		}
	}
	return out
}

func (r *GryviaHealthCheckReconciler) checkpointApproval(ctx context.Context, pod *corev1.Pod, p maintenancePolicy, now time.Time) (maintenanceCheckpoint, error) {
	var approval maintenanceCheckpoint
	owner := metav1.GetControllerOf(pod)
	if owner == nil || owner.Kind != "Job" || owner.APIVersion != "batch/v1" {
		return approval, fmt.Errorf("GPU pod is not owned by a batch Job")
	}
	job := &batchv1.Job{}
	if err := r.maintenanceReader().Get(ctx, types.NamespacedName{Namespace: pod.Namespace, Name: owner.Name}, job); err != nil {
		return approval, err
	}
	if job.UID != owner.UID || job.DeletionTimestamp != nil {
		return approval, fmt.Errorf("batch Job identity changed")
	}
	parent := metav1.GetControllerOf(job)
	if parent == nil || parent.Kind != "GryviaAIJob" || parent.APIVersion != "gryvia.io/v1alpha1" {
		return approval, fmt.Errorf("GPU batch Job is not owned by GryviaAIJob")
	}
	obj := &unstructured.Unstructured{}
	obj.SetGroupVersionKind(schema.GroupVersionKind{Group: "gryvia.io", Version: "v1alpha1", Kind: "GryviaAIJob"})
	if err := r.maintenanceReader().Get(ctx, types.NamespacedName{Namespace: pod.Namespace, Name: parent.Name}, obj); err != nil {
		return approval, err
	}
	if obj.GetUID() != parent.UID || obj.GetDeletionTimestamp() != nil || obj.GetAnnotations()[maintenanceOptIn] != "true" {
		return approval, fmt.Errorf("AIJob identity changed or maintenance opt-in missing")
	}
	if obj.GetAnnotations()["gryvia.io/reservation"] != "" || obj.GetLabels()["gryvia.io/reservation"] != "" {
		return approval, fmt.Errorf("AIJob uses a reservation")
	}
	distributed, _, err := unstructured.NestedBool(obj.Object, "spec", "distributed", "enabled")
	if err != nil || distributed || job.Spec.Parallelism != nil && *job.Spec.Parallelism != 1 ||
		job.Spec.Completions != nil && *job.Spec.Completions != 1 {
		return approval, fmt.Errorf("distributed or multi-pod job requires gang-aware recovery")
	}
	storage, _, err := unstructured.NestedString(obj.Object, "spec", "storage")
	if err != nil || storage == "" {
		return approval, fmt.Errorf("AIJob lacks persistent checkpoint storage")
	}
	cp, found, err := unstructured.NestedMap(obj.Object, "status", "checkpoint")
	if err != nil || !found {
		return approval, fmt.Errorf("AIJob lacks checkpoint guard status")
	}
	guard, _, _ := unstructured.NestedString(cp, "guard")
	step, stepOK, stepErr := unstructured.NestedInt64(cp, "lastCommittedStep")
	current, currentOK, currentErr := unstructured.NestedInt64(cp, "currentStep")
	at, _, _ := unstructured.NestedString(cp, "lastCommittedAt")
	committed, timeErr := time.Parse(time.RFC3339, at)
	age := time.Duration(p.CheckpointMaxAgeSeconds) * time.Second
	if guard == "" || !stepOK || !currentOK || stepErr != nil || currentErr != nil || step < 0 ||
		current < step || current-step > p.MaxLostSteps || timeErr != nil || committed.After(now) || now.Sub(committed) > age {
		return approval, fmt.Errorf("checkpoint missing, stale or exceeds allowed lost steps")
	}
	for _, c := range p.Checkpoints {
		if c.JobUID == string(obj.GetUID()) && c.Step == step && !c.VerifiedAt.Before(committed) &&
			!c.VerifiedAt.After(now) && now.Sub(c.VerifiedAt) <= age {
			return c, nil
		}
	}
	return approval, fmt.Errorf("no matching fresh operator-approved checkpoint digest")
}

func requiredMaintenanceAffinity(pod *corev1.Pod) bool {
	if a := pod.Spec.Affinity; a != nil {
		if a.NodeAffinity != nil && a.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution != nil ||
			a.PodAffinity != nil && len(a.PodAffinity.RequiredDuringSchedulingIgnoredDuringExecution) > 0 ||
			a.PodAntiAffinity != nil && len(a.PodAntiAffinity.RequiredDuringSchedulingIgnoredDuringExecution) > 0 {
			return true
		}
	}
	for _, constraint := range pod.Spec.TopologySpreadConstraints {
		if constraint.WhenUnsatisfiable == corev1.DoNotSchedule {
			return true
		}
	}
	return false
}

// destinationCheck is a conservative, advisory capacity screen, not a hold.
// Kubernetes still decides actual pod placement after a PDB-respecting eviction.
func (r *GryviaHealthCheckReconciler) destinationCheck(ctx context.Context, pod *corev1.Pod, approval maintenanceCheckpoint,
	pods []corev1.Pod, reserved map[string]bool) error {
	dest, err := r.maintenanceNode(ctx, approval.Destination, reserved)
	if err != nil {
		return err
	}
	ready := false
	for _, cond := range dest.Status.Conditions {
		if cond.Type == corev1.NodeReady && cond.Status == corev1.ConditionTrue {
			ready = true
		}
	}
	if !ready || dest.Spec.Unschedulable || dest.Annotations[quarantineOwner] != "" || dest.Annotations[maintenanceOwner] != "" ||
		requiredMaintenanceAffinity(pod) {
		return fmt.Errorf("destination unavailable or pod affinity requires separate scheduler validation")
	}
	for _, taint := range dest.Spec.Taints {
		if taint.Effect == corev1.TaintEffectNoSchedule || taint.Effect == corev1.TaintEffectNoExecute {
			return fmt.Errorf("destination has a scheduling taint")
		}
	}
	for k, v := range pod.Spec.NodeSelector {
		if dest.Labels[k] != v {
			return fmt.Errorf("destination does not match pod node selector")
		}
	}
	if dest.Labels["gryvia.io/gpu-sharing"] != "" && dest.Labels["gryvia.io/gpu-sharing"] != "none" ||
		dest.Labels["nvidia.com/gpu.replicas"] != "" && dest.Labels["nvidia.com/gpu.replicas"] != "1" ||
		dest.Labels["nvidia.com/mig.strategy"] != "" && dest.Labels["nvidia.com/mig.strategy"] != "none" {
		return fmt.Errorf("destination advertises sharing or MIG")
	}
	used := map[corev1.ResourceName]int64{}
	for i := range pods {
		q := &pods[i]
		if q.Spec.NodeName == dest.Name && !maintenanceTerminal(q) {
			for resource, n := range maintenanceGPU(q) {
				used[resource] += n
			}
		}
	}
	for resource, n := range maintenanceGPU(pod) {
		if resource != "nvidia.com/gpu" || n <= 0 {
			return fmt.Errorf("maintenance supports whole NVIDIA GPUs only")
		}
		alloc := dest.Status.Allocatable[resource]
		if alloc.Value()-used[resource] < n {
			return fmt.Errorf("destination lacks unrequested GPU capacity")
		}
	}
	return nil
}

func (r *GryviaHealthCheckReconciler) maintenanceStorage(ctx context.Context, pod *corev1.Pod) error {
	found := false
	for _, volume := range pod.Spec.Volumes {
		if volume.PersistentVolumeClaim == nil {
			continue
		}
		claim := &corev1.PersistentVolumeClaim{}
		if err := r.maintenanceReader().Get(ctx, types.NamespacedName{
			Namespace: pod.Namespace, Name: volume.PersistentVolumeClaim.ClaimName,
		}, claim); err != nil {
			return err
		}
		rwx := false
		for _, mode := range claim.Status.AccessModes {
			if mode == corev1.ReadWriteMany {
				rwx = true
			}
		}
		if !rwx || claim.Status.Phase != corev1.ClaimBound || claim.Spec.VolumeName == "" {
			return fmt.Errorf("GPU workload PVC is not bound RWX storage")
		}
		pv := &corev1.PersistentVolume{}
		if err := r.maintenanceReader().Get(ctx, types.NamespacedName{Name: claim.Spec.VolumeName}, pv); err != nil {
			return err
		}
		if pv.Spec.NodeAffinity != nil || pv.Spec.Local != nil || pv.Spec.HostPath != nil ||
			pv.Spec.ClaimRef == nil || pv.Spec.ClaimRef.UID != claim.UID {
			return fmt.Errorf("GPU workload PV is local, topology-restricted or claim identity changed")
		}
		found = true
	}
	if !found {
		return fmt.Errorf("GPU workload has no portable bound RWX PVC")
	}
	return nil
}

func (r *GryviaHealthCheckReconciler) maintenancePreflight(ctx context.Context, node *corev1.Node, p maintenancePolicy,
	reserved map[string]bool, now time.Time) ([]corev1.Pod, bool, error) {
	pods := &corev1.PodList{}
	if err := r.maintenanceReader().List(ctx, pods); err != nil {
		return nil, false, err
	}
	var candidates []corev1.Pod
	waiting := false
	for i := range pods.Items {
		pod := &pods.Items[i]
		if pod.Spec.NodeName != node.Name || maintenanceTerminal(pod) || maintenanceIgnored(pod) {
			continue
		}
		if pod.DeletionTimestamp != nil {
			waiting = true
			continue
		}
		if metav1.GetControllerOf(pod) == nil || pod.UID == "" || len(pod.Spec.ResourceClaims) > 0 {
			return nil, false, fmt.Errorf("unmanaged or DRA pod %s/%s blocks maintenance", pod.Namespace, pod.Name)
		}
		for _, v := range pod.Spec.Volumes {
			if v.EmptyDir != nil || v.HostPath != nil || v.Ephemeral != nil {
				return nil, false, fmt.Errorf("local ephemeral data in %s/%s blocks maintenance", pod.Namespace, pod.Name)
			}
		}
		if len(maintenanceGPU(pod)) > 0 {
			if node.Labels["gryvia.io/gpu-sharing"] != "" && node.Labels["gryvia.io/gpu-sharing"] != "none" ||
				node.Labels["nvidia.com/gpu.replicas"] != "" && node.Labels["nvidia.com/gpu.replicas"] != "1" ||
				node.Labels["nvidia.com/mig.strategy"] != "" && node.Labels["nvidia.com/mig.strategy"] != "none" {
				return nil, false, fmt.Errorf("shared or MIG source GPU requires separate recovery policy")
			}
			// A nominally single-replica Job can briefly have overlapping pods.
			// Do not disrupt one rank while another replacement still exists.
			owner := metav1.GetControllerOf(pod)
			for j := range pods.Items {
				other := &pods.Items[j]
				otherOwner := metav1.GetControllerOf(other)
				if other.UID != pod.UID && !maintenanceTerminal(other) && otherOwner != nil &&
					other.Namespace == pod.Namespace && otherOwner.UID == owner.UID {
					return nil, false, fmt.Errorf("overlapping batch pods block single-worker maintenance")
				}
			}
			if err := r.maintenanceStorage(ctx, pod); err != nil {
				return nil, false, fmt.Errorf("%s/%s: %w", pod.Namespace, pod.Name, err)
			}
			approval, err := r.checkpointApproval(ctx, pod, p, now)
			if err != nil {
				return nil, false, fmt.Errorf("%s/%s: %w", pod.Namespace, pod.Name, err)
			}
			if err := r.destinationCheck(ctx, pod, approval, pods.Items, reserved); err != nil {
				return nil, false, fmt.Errorf("%s/%s: %w", pod.Namespace, pod.Name, err)
			}
		} else if pod.Annotations[maintenanceOptIn] != "true" {
			return nil, false, fmt.Errorf("CPU pod %s/%s lacks maintenance opt-in", pod.Namespace, pod.Name)
		}
		candidates = append(candidates, *pod)
	}
	sort.Slice(candidates, func(i, j int) bool {
		return candidates[i].Namespace+"/"+candidates[i].Name < candidates[j].Namespace+"/"+candidates[j].Name
	})
	return candidates, waiting, nil
}

// Revalidation uses uncached reads, UID checks and optimistic resourceVersion
// writes. There is intentionally no automatic uncordon, GPU reset, or force
// deletion on the maintenance path.
func (r *GryviaHealthCheckReconciler) maintenanceCurrent(ctx context.Context, hc *gryviav1.GryviaHealthCheck, p maintenancePolicy) error {
	if !maintenanceWithin(p, r.maintenanceNow()) {
		return fmt.Errorf("maintenance window closed")
	}
	fresh := &gryviav1.GryviaHealthCheck{}
	if err := r.maintenanceReader().Get(ctx, client.ObjectKeyFromObject(hc), fresh); err != nil {
		return err
	}
	if fresh.UID != hc.UID || fresh.Generation != hc.Generation || fresh.DeletionTimestamp != nil ||
		fresh.Annotations[maintenanceAnnotation] != hc.Annotations[maintenanceAnnotation] {
		return fmt.Errorf("maintenance authorization changed")
	}
	return nil
}

func (r *GryviaHealthCheckReconciler) reconcileMaintenance(ctx context.Context, hc *gryviav1.GryviaHealthCheck,
	nodes []corev1.Node, affected []gryviav1.AffectedResource, now time.Time) error {
	block := func(err error) error {
		maintenanceStatus(hc, metav1.ConditionFalse, "Blocked", err.Error())
		return err
	}
	p, err := parseMaintenancePolicy(hc)
	if err != nil {
		return block(err)
	}
	if !r.EnableRemediation {
		maintenanceStatus(hc, metav1.ConditionFalse, "Disabled", "GPU remediation is disabled")
		return nil
	}
	if !maintenanceWithin(p, now) {
		reason := "WaitingForWindow"
		if !now.Before(p.End) {
			reason = "WindowClosed"
		}
		maintenanceStatus(hc, metav1.ConditionFalse, reason, "No maintenance mutations outside the authorized window")
		return nil
	}
	selected := map[string]types.UID{}
	for i := range nodes {
		selected[nodes[i].Name] = nodes[i].UID
	}
	failed := map[string]bool{}
	for _, a := range affected {
		if a.Type == "node" && a.Status == healthUnhealthy {
			failed[a.Name] = true
		}
	}
	for _, ref := range p.Nodes {
		if selected[ref.Name] != types.UID(ref.UID) {
			return block(fmt.Errorf("node %s does not match the authorized target selector and UID", ref.Name))
		}
	}
	reserved, err := r.reservationNodes(ctx)
	if err != nil {
		return block(err)
	}
	for _, ref := range p.Nodes {
		if p.Mode == "failure" && !failed[ref.Name] {
			continue
		}
		node, err := r.maintenanceNode(ctx, ref, reserved)
		if err != nil {
			return block(err)
		}
		owner := node.Annotations[maintenanceOwner]
		if (owner != "" && owner != string(hc.UID)) || (node.Spec.Unschedulable && owner != string(hc.UID)) ||
			node.Annotations["gryvia.io/gpu-reset-request"] != "" || node.Annotations[quarantineOwner] != "" {
			return block(fmt.Errorf("node %s already cordoned/quarantined or has a recovery request", ref.Name))
		}
		for k, v := range hc.Spec.Target.Selector {
			if node.Labels[k] != v {
				return block(fmt.Errorf("node %s changed target labels", ref.Name))
			}
		}
		candidates, waiting, err := r.maintenancePreflight(ctx, node, p, reserved, now)
		if err != nil {
			return block(err)
		}
		if waiting {
			maintenanceStatus(hc, metav1.ConditionFalse, "WaitingForTermination", "Waiting for existing termination on "+node.Name)
			return nil
		}
		if err := r.maintenanceCurrent(ctx, hc, p); err != nil {
			return block(err)
		}
		// Recheck reservation claims immediately before any mutation.
		freshReserved, err := r.reservationNodes(ctx)
		if err != nil {
			return block(err)
		}
		freshNode, err := r.maintenanceNode(ctx, ref, freshReserved)
		if err != nil {
			return block(err)
		}
		if freshNode.ResourceVersion != node.ResourceVersion {
			return block(fmt.Errorf("node %s changed during preflight", node.Name))
		}
		if !node.Spec.Unschedulable {
			base := node.DeepCopy()
			node.Spec.Unschedulable = true
			if node.Annotations == nil {
				node.Annotations = map[string]string{}
			}
			node.Annotations[maintenanceOwner] = string(hc.UID)
			if err := r.Patch(ctx, node, client.MergeFromWithOptions(base, client.MergeFromWithOptimisticLock{})); err != nil {
				return block(err)
			}
			maintenanceStatus(hc, metav1.ConditionFalse, "Cordoned", "Cordoned "+node.Name+"; revalidate all pods before eviction")
			return nil
		}
		if len(candidates) == 0 {
			continue
		}
		// All pods passed preflight. Evict at most ONE pod this reconcile,
		// and never force-delete on PDB denial or API error.
		pod := &candidates[0]
		freshPod := &corev1.Pod{}
		if err := r.maintenanceReader().Get(ctx, client.ObjectKeyFromObject(pod), freshPod); err != nil {
			return block(err)
		}
		if freshPod.UID != pod.UID || freshPod.ResourceVersion != pod.ResourceVersion || freshPod.Spec.NodeName != node.Name ||
			freshPod.DeletionTimestamp != nil || maintenanceTerminal(freshPod) {
			return block(fmt.Errorf("pod identity or state changed during preflight"))
		}
		if err := r.maintenanceCurrent(ctx, hc, p); err != nil {
			return block(err)
		}
		if len(maintenanceGPU(freshPod)) > 0 {
			if node.Annotations[maintenanceEviction] != "" {
				return block(fmt.Errorf("a GPU eviction on this node has already been claimed; review before retry"))
			}
			base := node.DeepCopy()
			node.Annotations[maintenanceEviction] = string(freshPod.UID)
			if err := r.Patch(ctx, node, client.MergeFromWithOptions(base, client.MergeFromWithOptimisticLock{})); err != nil {
				return block(err)
			}
			// The claim is intentionally retained if eviction fails or its outcome
			// is uncertain; never automatically replay a disruptive GPU action.
			if err := r.maintenanceCurrent(ctx, hc, p); err != nil {
				return block(err)
			}
			reserved, err := r.reservationNodes(ctx)
			if err != nil {
				return block(err)
			}
			currentNode, err := r.maintenanceNode(ctx, ref, reserved)
			if err != nil {
				return block(err)
			}
			if !currentNode.Spec.Unschedulable || currentNode.Annotations[maintenanceOwner] != string(hc.UID) ||
				currentNode.Annotations[maintenanceEviction] != string(freshPod.UID) {
				return block(fmt.Errorf("maintenance ownership changed before eviction"))
			}
			again, waiting, err := r.maintenancePreflight(ctx, currentNode, p, reserved, r.maintenanceNow())
			if err != nil {
				return block(err)
			}
			matched := false
			for i := range again {
				if again[i].UID == freshPod.UID && again[i].ResourceVersion == freshPod.ResourceVersion {
					matched = true
				}
			}
			if waiting || !matched {
				return block(fmt.Errorf("maintenance preflight changed before GPU eviction"))
			}
			if err := r.maintenanceCurrent(ctx, hc, p); err != nil {
				return block(err)
			}
		}
		uid, rv := freshPod.UID, freshPod.ResourceVersion
		eviction := &policyv1.Eviction{ObjectMeta: metav1.ObjectMeta{Namespace: pod.Namespace, Name: pod.Name},
			DeleteOptions: &metav1.DeleteOptions{Preconditions: &metav1.Preconditions{UID: &uid, ResourceVersion: &rv}}}
		if err := r.SubResource("eviction").Create(ctx, freshPod, eviction); err != nil {
			return block(fmt.Errorf("PDB-respecting eviction refused: %w", err))
		}
		t := metav1.NewTime(r.maintenanceNow())
		hc.Status.RemediationHistory = append(hc.Status.RemediationHistory, gryviav1.RemediationEvent{
			Timestamp: &t, Action: "maintenance-eviction", Success: true, Message: pod.Namespace + "/" + pod.Name,
		})
		maintenanceStatus(hc, metav1.ConditionFalse, "EvictionRequested", "One eviction requested; revalidate before continuing")
		return nil
	}
	maintenanceStatus(hc, metav1.ConditionTrue, "NoEligiblePods", "Authorized nodes have no eligible pods to evict; cordons require manual release")
	return nil
}
