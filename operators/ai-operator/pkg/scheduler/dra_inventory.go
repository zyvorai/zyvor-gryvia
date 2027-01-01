// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"fmt"
	"regexp"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/apimachinery/pkg/util/validation"
)

// DRADeviceID is the driver-scoped identity, not the ResourceSlice name.
type DRADeviceID struct {
	Driver, Pool, Device string
}

type DRAClaimAllocation struct {
	Owner   types.UID // controller owner, if present
	Devices []DRADeviceID
}

type DRAInventory struct {
	Devices      map[DRADeviceID]string // eligible device -> node
	Allocated    map[DRADeviceID]bool
	Claims       map[types.NamespacedName]DRAClaimAllocation
	SkippedPools int
}

type draPoolKey struct{ driver, pool string }
type draPool struct {
	generation   int64
	expected     int64
	slices       []unstructured.Unstructured
	inconsistent bool
}

// BuildDRAInventory uses only complete newest-generation node-local pools.
// Unsupported shared/networked/tainted devices are excluded, not approximated.
// Allocation status from every namespace is accounted, including deleting
// claims, until Kubernetes clears the allocation or removes the claim.
func BuildDRAInventory(slices, claims []unstructured.Unstructured) (DRAInventory, error) {
	out := DRAInventory{Devices: map[DRADeviceID]string{}, Allocated: map[DRADeviceID]bool{}, Claims: map[types.NamespacedName]DRAClaimAllocation{}}
	pools := map[draPoolKey]*draPool{}
	for _, slice := range slices {
		driver, _, _ := unstructured.NestedString(slice.Object, "spec", "driver")
		name, _, _ := unstructured.NestedString(slice.Object, "spec", "pool", "name")
		gen, genOK, genErr := unstructured.NestedInt64(slice.Object, "spec", "pool", "generation")
		count, countOK, countErr := unstructured.NestedInt64(slice.Object, "spec", "pool", "resourceSliceCount")
		if driver == "" || name == "" || !genOK || genErr != nil || gen < 0 || !countOK || countErr != nil || count <= 0 {
			return DRAInventory{}, fmt.Errorf("invalid ResourceSlice pool metadata: %s", slice.GetName())
		}
		key := draPoolKey{driver, name}
		p := pools[key]
		if p == nil || gen > p.generation {
			p = &draPool{generation: gen, expected: count}
			pools[key] = p
		}
		if gen != p.generation {
			continue
		}
		if count != p.expected || slice.GetDeletionTimestamp() != nil {
			p.inconsistent = true
		}
		p.slices = append(p.slices, slice)
	}
	for key, pool := range pools {
		if pool.inconsistent || int64(len(pool.slices)) != pool.expected {
			out.SkippedPools++
			continue
		}
		devices := map[DRADeviceID]string{}
		seen := map[string]bool{}
		valid := true
		for _, slice := range pool.slices {
			node, _, _ := unstructured.NestedString(slice.Object, "spec", "nodeName")
			allNodes, _, _ := unstructured.NestedBool(slice.Object, "spec", "allNodes")
			perDevice, _, _ := unstructured.NestedBool(slice.Object, "spec", "perDeviceNodeSelection")
			selector, _, _ := unstructured.NestedFieldNoCopy(slice.Object, "spec", "nodeSelector")
			counters, _, _ := unstructured.NestedSlice(slice.Object, "spec", "sharedCounters")
			if node == "" || allNodes || perDevice || selector != nil || len(counters) > 0 {
				valid = false
				break
			}
			items, _, err := unstructured.NestedSlice(slice.Object, "spec", "devices")
			if err != nil {
				valid = false
				break
			}
			for _, raw := range items {
				d, ok := raw.(map[string]interface{})
				name, nameOK := d["name"].(string)
				if !ok || !nameOK || name == "" || seen[name] {
					valid = false
					break
				}
				seen[name] = true
				if !exclusiveDRADevice(d) {
					continue
				}
				devices[DRADeviceID{key.driver, key.pool, name}] = node
			}
		}
		if !valid {
			out.SkippedPools++
			continue
		}
		for id, node := range devices {
			out.Devices[id] = node
		}
	}
	for _, claim := range claims {
		result, found, err := unstructured.NestedSlice(claim.Object, "status", "allocation", "devices", "results")
		if err != nil {
			return DRAInventory{}, fmt.Errorf("invalid claim allocation: %s/%s", claim.GetNamespace(), claim.GetName())
		}
		if !found {
			continue
		}
		var alloc DRAClaimAllocation
		if owner := metav1.GetControllerOf(&claim); owner != nil && owner.Kind == "Pod" {
			alloc.Owner = owner.UID
		}
		for _, raw := range result {
			d, ok := raw.(map[string]interface{})
			driver, _ := d["driver"].(string)
			pool, _ := d["pool"].(string)
			device, _ := d["device"].(string)
			if !ok || driver == "" || pool == "" || device == "" {
				return DRAInventory{}, fmt.Errorf("malformed device allocation on claim %s/%s", claim.GetNamespace(), claim.GetName())
			}
			id := DRADeviceID{driver, pool, device}
			out.Allocated[id] = true
			alloc.Devices = append(alloc.Devices, id)
		}
		out.Claims[types.NamespacedName{Namespace: claim.GetNamespace(), Name: claim.GetName()}] = alloc
	}
	return out, nil
}

func exclusiveDRADevice(d map[string]interface{}) bool {
	if shared, _, err := unstructured.NestedBool(d, "allowMultipleAllocations"); err != nil || shared {
		return false
	}
	for _, field := range []string{"taints", "consumesCounters", "bindingConditions", "bindingFailureConditions"} {
		items, _, err := unstructured.NestedSlice(d, field)
		if err != nil || len(items) != 0 {
			return false
		}
	}
	// Per-device node-selection is deliberately unsupported.
	for _, field := range []string{"nodeName", "nodeSelector", "allNodes"} {
		if d[field] != nil {
			return false
		}
	}
	return true
}

func (i DRAInventory) FreeByNode(driver string) map[string]int64 {
	out := map[string]int64{}
	for id, node := range i.Devices {
		if id.Driver == driver && !i.Allocated[id] {
			out[node]++
		}
	}
	return out
}

var draDriverSelector = regexp.MustCompile(`^\s*device\.driver\s*==\s*"([a-z0-9.-]+)"\s*$`)

// DRAClassDriver only interprets a deliberately restricted CEL subset. General
// CEL selectors are delegated to kube-scheduler and cannot be estimated here.
func DRAClassDriver(class *unstructured.Unstructured) (string, error) {
	selectors, found, err := unstructured.NestedSlice(class.Object, "spec", "selectors")
	if err != nil || !found || len(selectors) != 1 {
		return "", fmt.Errorf("native DRA requires one driver-only DeviceClass selector")
	}
	s, ok := selectors[0].(map[string]interface{})
	expr, _, err := unstructured.NestedString(s, "cel", "expression")
	match := draDriverSelector.FindStringSubmatch(expr)
	if !ok || err != nil || len(match) != 2 || len(validation.IsDNS1123Subdomain(match[1])) != 0 {
		return "", fmt.Errorf("native DRA supports only device.driver == \"driver.name\"")
	}
	return match[1], nil
}

// DRAEligibleNode evaluates the basic hard node placement constraints used by
// the advisory matcher. Other kube-scheduler predicates remain authoritative.
func DRAEligibleNode(node corev1.Node, selector map[string]string, tolerations []corev1.Toleration) bool {
	return isNodeReady(node) && !node.Spec.Unschedulable && matchesNodeSelector(node, selector) && elasticTolerates(node.Spec.Taints, tolerations)
}

// DRAFitDevices counts whole per-pod slots rather than summing fragments.
func DRAFitDevices(free map[string]int64, nodes []corev1.Node, selector map[string]string, tolerations []corev1.Toleration, perPod int64) int64 {
	if perPod <= 0 {
		return 0
	}
	var total int64
	for _, node := range nodes {
		if DRAEligibleNode(node, selector, tolerations) {
			total += (free[node.Name] / perPod) * perPod
		}
	}
	return total
}
