// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"testing"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

func TestNativeDRARequiresOptIn(t *testing.T) {
	job := gateJob("dra", 10)
	job.Annotations = map[string]string{scheduler.AnnotationDRAClaimTemplate: "gpu-template"}
	r, c := newAIJobReconciler(job, gateNode(), gatePolicy(validGatePolicy))
	r.NativeQueueScheduler = true
	done, current := callGate(t, r, c, job.Name)
	condition := meta.FindStatusCondition(current.Status.Conditions, ConditionNativeQueued)
	if !done || condition == nil || condition.Reason != "NativeDRAUnsupported" || meta.IsStatusConditionTrue(current.Status.Conditions, ConditionNativeAdmitted) {
		t.Fatalf("DRA job bypassed native admission: %+v", current.Status)
	}
}

func TestNativeDRAClassNameRejectsAdminAccessAndConstraints(t *testing.T) {
	exact := map[string]interface{}{"deviceClassName": "gpu", "count": int64(2)}
	devices := map[string]interface{}{"requests": []interface{}{map[string]interface{}{"name": "gpu", "exactly": exact}}}
	template := &unstructured.Unstructured{Object: map[string]interface{}{"spec": map[string]interface{}{
		"spec": map[string]interface{}{"devices": devices},
	}}}
	if class, err := nativeDRAClassName(template, 2); err != nil || class != "gpu" {
		t.Fatalf("valid exact request rejected: %s %v", class, err)
	}
	exact["adminAccess"] = true
	if _, err := nativeDRAClassName(template, 2); err == nil {
		t.Fatal("admin-access request accepted")
	}
	delete(exact, "adminAccess")
	devices["constraints"] = []interface{}{map[string]interface{}{"matchAttribute": "example.com/model"}}
	if _, err := nativeDRAClassName(template, 2); err == nil {
		t.Fatal("constraints must not be guessed")
	}
}

func TestOwnedDRACreditsRequireMatchingPodAndCap(t *testing.T) {
	key := draPoolPrefix + "gpu.example.com"
	id1 := scheduler.DRADeviceID{Driver: "gpu.example.com", Pool: "node", Device: "a"}
	id2 := scheduler.DRADeviceID{Driver: "gpu.example.com", Pool: "node", Device: "b"}
	name := "claim"
	yes := true
	pod := corev1.Pod{ObjectMeta: metav1.ObjectMeta{Namespace: "ns", UID: "pod",
		OwnerReferences: []metav1.OwnerReference{{Kind: "Job", UID: "batch", Controller: &yes}}},
		Status: corev1.PodStatus{ResourceClaimStatuses: []corev1.PodResourceClaimStatus{{Name: acceleratorClaim, ResourceClaimName: &name}}},
	}
	inv := scheduler.DRAInventory{
		Devices:   map[scheduler.DRADeviceID]string{id1: "node", id2: "node"},
		Allocated: map[scheduler.DRADeviceID]bool{id1: true, id2: true},
		Claims: map[types.NamespacedName]scheduler.DRAClaimAllocation{
			{Namespace: "ns", Name: name}: {Owner: "pod", Devices: []scheduler.DRADeviceID{id1, id2}},
		},
	}
	batches := map[types.UID]scheduler.NativeAllocation{"batch": {DeviceResource: key, WorkloadID: "ns/train", GPU: 1000}}
	if got := ownedDRACredits(inv, []corev1.Pod{pod, pod}, batches, map[string]bool{"node": true}); got[key] != 1000 {
		t.Fatalf("credit exceeded declared allocation: %v", got)
	}
	pod.UID = "foreign"
	if got := ownedDRACredits(inv, []corev1.Pod{pod}, batches, map[string]bool{"node": true}); got[key] != 0 {
		t.Fatal("foreign claim credited to reservation")
	}
}

// A small simulated API fixture exercises the real queue gate without requiring
// a DRA-enabled API server. Regular objects still use the existing fake client.
type draFixtureClient struct {
	client.Client
	objects map[string]*unstructured.Unstructured
	lists   map[string][]unstructured.Unstructured
}

func (c draFixtureClient) Get(ctx context.Context, key client.ObjectKey, obj client.Object, opts ...client.GetOption) error {
	if u, ok := obj.(*unstructured.Unstructured); ok {
		value := c.objects[u.GetKind()+"/"+key.Namespace+"/"+key.Name]
		if value == nil {
			return fmt.Errorf("fixture object missing")
		}
		*u = *value.DeepCopy()
		return nil
	}
	return c.Client.Get(ctx, key, obj, opts...)
}

func (c draFixtureClient) List(ctx context.Context, list client.ObjectList, opts ...client.ListOption) error {
	if u, ok := list.(*unstructured.UnstructuredList); ok {
		u.Items = append([]unstructured.Unstructured(nil), c.lists[u.GetKind()]...)
		return nil
	}
	return c.Client.List(ctx, list, opts...)
}

func TestNativeDRAQueueReservesUnallocatedDemand(t *testing.T) {
	first, second := gateJob("first", 100), gateJob("second", 10)
	for _, job := range []*gryviav1.GryviaAIJob{first, second} {
		job.Annotations = map[string]string{scheduler.AnnotationDRAClaimTemplate: "gpu-template"}
		job.Spec.GpuType = ""
	}
	node := gateNode()
	node.Status.Conditions = []corev1.NodeCondition{{Type: corev1.NodeReady, Status: corev1.ConditionTrue}}
	policy := gatePolicy("draDrivers: [gpu.example.com]\n" + validGatePolicy)
	r, c := newAIJobReconciler(first, second, node, policy)
	r.NativeQueueScheduler = true
	template := &unstructured.Unstructured{Object: map[string]interface{}{"spec": map[string]interface{}{
		"spec": map[string]interface{}{"devices": map[string]interface{}{"requests": []interface{}{
			map[string]interface{}{"name": "gpu", "exactly": map[string]interface{}{"deviceClassName": "test-class", "count": int64(1)}},
		}}},
	}}}
	class := &unstructured.Unstructured{Object: map[string]interface{}{"spec": map[string]interface{}{
		"selectors": []interface{}{map[string]interface{}{"cel": map[string]interface{}{"expression": `device.driver == "gpu.example.com"`}}},
	}}}
	slice := unstructured.Unstructured{Object: map[string]interface{}{"spec": map[string]interface{}{
		"driver": "gpu.example.com", "nodeName": node.Name,
		"pool":    map[string]interface{}{"name": "pool", "generation": int64(1), "resourceSliceCount": int64(1)},
		"devices": []interface{}{map[string]interface{}{"name": "gpu0"}},
	}}}
	r.Client = draFixtureClient{Client: c, objects: map[string]*unstructured.Unstructured{
		"ResourceClaimTemplate/default/gpu-template": template, "DeviceClass//test-class": class,
	}, lists: map[string][]unstructured.Unstructured{"ResourceSliceList": {slice}}}
	done, current := callGate(t, r, c, first.Name)
	condition := meta.FindStatusCondition(current.Status.Conditions, ConditionNativeDRAPool)
	if done || condition == nil || condition.Message != draPoolPrefix+"gpu.example.com" {
		t.Fatalf("first job not admitted: %+v", current.Status)
	}
	done, current = callGate(t, r, c, second.Name)
	if !done || current.Status.Phase != PhaseQueued {
		t.Fatalf("second job bypassed unallocated reservation: %+v", current.Status)
	}
}

func TestObservedDRADevicesIgnoreForeignAndTerminalPods(t *testing.T) {
	yes := true
	batch := &batchv1.Job{ObjectMeta: metav1.ObjectMeta{UID: "batch"}}
	name := "claim"
	pod := corev1.Pod{ObjectMeta: metav1.ObjectMeta{UID: "pod", Namespace: "ns",
		OwnerReferences: []metav1.OwnerReference{{Kind: "Job", UID: "batch", Controller: &yes}}},
		Spec:   corev1.PodSpec{NodeName: "gpu-node"},
		Status: corev1.PodStatus{ResourceClaimStatuses: []corev1.PodResourceClaimStatus{{Name: acceleratorClaim, ResourceClaimName: &name}}},
	}
	id := scheduler.DRADeviceID{Driver: "gpu.example.com", Pool: "pool", Device: "gpu"}
	inv := scheduler.DRAInventory{Claims: map[types.NamespacedName]scheduler.DRAClaimAllocation{
		{Namespace: "ns", Name: name}: {Owner: "pod", Devices: []scheduler.DRADeviceID{id, id}},
	}}
	count, nodes := observedDRADevices(inv, []corev1.Pod{pod}, batch, 2)
	if count != 1 || len(nodes) != 1 || nodes[0] != "gpu-node" {
		t.Fatalf("wrong observed allocation: %d %v", count, nodes)
	}
	pod.Status.Phase = corev1.PodSucceeded
	if count, _ := observedDRADevices(inv, []corev1.Pod{pod}, batch, 2); count != 0 {
		t.Fatal("terminal pod counted")
	}
}
