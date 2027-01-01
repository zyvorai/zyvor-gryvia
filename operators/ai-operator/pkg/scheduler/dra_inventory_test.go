// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"testing"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
)

const testDRADriver = "gpu.example.com"

func sliceFor(name, pool, node string, generation, count int64, devices ...map[string]interface{}) unstructured.Unstructured {
	items := make([]interface{}, 0, len(devices))
	for _, d := range devices {
		items = append(items, d)
	}
	return unstructured.Unstructured{Object: map[string]interface{}{
		"metadata": map[string]interface{}{"name": name},
		"spec": map[string]interface{}{
			"driver": testDRADriver, "nodeName": node,
			"pool":    map[string]interface{}{"name": pool, "generation": generation, "resourceSliceCount": count},
			"devices": items,
		},
	}}
}

func draDevice(name string) map[string]interface{} { return map[string]interface{}{"name": name} }

func claimFor(pool, device string) unstructured.Unstructured {
	return unstructured.Unstructured{Object: map[string]interface{}{
		"metadata": map[string]interface{}{"name": "claim", "namespace": "external"},
		"status": map[string]interface{}{"allocation": map[string]interface{}{"devices": map[string]interface{}{
			"results": []interface{}{map[string]interface{}{"driver": testDRADriver, "pool": pool, "device": device}},
		}}},
	}}
}

func TestDRAInventoryNewestCompleteGeneration(t *testing.T) {
	old := sliceFor("old", "pool", "node", 1, 1, draDevice("old"))
	new1 := sliceFor("new1", "pool", "node", 2, 2, draDevice("a"))
	new2 := sliceFor("new2", "pool", "node", 2, 2, draDevice("b"))
	inv, err := BuildDRAInventory([]unstructured.Unstructured{old, new1}, nil)
	if err != nil || len(inv.Devices) != 0 || inv.SkippedPools != 1 {
		t.Fatalf("incomplete generation must not fall back: %+v %v", inv, err)
	}
	inv, err = BuildDRAInventory([]unstructured.Unstructured{new2, old, new1}, nil)
	if err != nil || len(inv.Devices) != 2 || inv.FreeByNode(testDRADriver)["node"] != 2 {
		t.Fatalf("newest complete pool not selected: %+v %v", inv, err)
	}
}

func TestDRAInventoryExcludesAllocatedTaintedAndSharedDevices(t *testing.T) {
	tainted := draDevice("tainted")
	tainted["taints"] = []interface{}{map[string]interface{}{"key": "unhealthy", "effect": "NoSchedule"}}
	shared := draDevice("shared")
	shared["allowMultipleAllocations"] = true
	slice := sliceFor("slice", "pool", "node", 1, 1, draDevice("free"), draDevice("busy"), tainted, shared)
	claim := claimFor("pool", "busy")
	inv, err := BuildDRAInventory([]unstructured.Unstructured{slice}, []unstructured.Unstructured{claim})
	if err != nil || len(inv.Devices) != 2 || inv.FreeByNode(testDRADriver)["node"] != 1 || !inv.Allocated[DRADeviceID{testDRADriver, "pool", "busy"}] {
		t.Fatalf("external allocation or unsupported device counted: %+v %v", inv, err)
	}
}

func TestDRAInventoryDuplicateDeviceAndNetworkPools(t *testing.T) {
	a := sliceFor("a", "dup", "node", 1, 2, draDevice("same"))
	b := sliceFor("b", "dup", "node", 1, 2, draDevice("same"))
	network := sliceFor("net", "net", "", 1, 1, draDevice("network"))
	_ = unstructured.SetNestedField(network.Object, true, "spec", "allNodes")
	inv, err := BuildDRAInventory([]unstructured.Unstructured{a, b, network}, nil)
	if err != nil || len(inv.Devices) != 0 || inv.SkippedPools != 2 {
		t.Fatalf("unsafe inventory accepted: %+v %v", inv, err)
	}
}

func TestDRAInventoryMalformedAllocationFailsClosed(t *testing.T) {
	claim := claimFor("pool", "")
	if _, err := BuildDRAInventory(nil, []unstructured.Unstructured{claim}); err == nil {
		t.Fatal("malformed allocation cannot be ignored")
	}
}

func TestDRAClassOnlySupportsExactDriverSelector(t *testing.T) {
	class := &unstructured.Unstructured{Object: map[string]interface{}{"spec": map[string]interface{}{
		"selectors": []interface{}{map[string]interface{}{"cel": map[string]interface{}{"expression": `device.driver == "gpu.example.com"`}}},
	}}}
	if got, err := DRAClassDriver(class); err != nil || got != testDRADriver {
		t.Fatalf("driver selector rejected: %q %v", got, err)
	}
	class.Object["spec"] = map[string]interface{}{"selectors": []interface{}{map[string]interface{}{"cel": map[string]interface{}{
		"expression": `device.driver == "gpu.example.com" && true`,
	}}}}
	if _, err := DRAClassDriver(class); err == nil {
		t.Fatal("unsupported CEL must not be approximated")
	}
}

func TestDRAFitDevicesUsesWholeNodeLocalSlots(t *testing.T) {
	node := func(name, label string, ready bool) corev1.Node {
		status := corev1.ConditionFalse
		if ready {
			status = corev1.ConditionTrue
		}
		return corev1.Node{ObjectMeta: metav1.ObjectMeta{Name: name, Labels: map[string]string{"pool": label}},
			Status: corev1.NodeStatus{Conditions: []corev1.NodeCondition{{Type: corev1.NodeReady, Status: status}}}}
	}
	nodes := []corev1.Node{node("a", "gpu", true), node("b", "gpu", true), node("c", "other", true), node("d", "gpu", false)}
	free := map[string]int64{"a": 3, "b": 1, "c": 8, "d": 8}
	if got := DRAFitDevices(free, nodes, map[string]string{"pool": "gpu"}, nil, 2); got != 2 {
		t.Fatalf("conflated node fragments or wrong pool: %d", got)
	}
	nodes[0].Spec.Taints = []corev1.Taint{{Key: "dedicated", Value: "gpu", Effect: corev1.TaintEffectNoSchedule}}
	if got := DRAFitDevices(free, nodes, map[string]string{"pool": "gpu"}, nil, 2); got != 0 {
		t.Fatalf("untolerated node must not fit: %d", got)
	}
}
