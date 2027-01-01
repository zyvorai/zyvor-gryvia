// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func acceleratorJob(name corev1.ResourceName) *gryviav1.GryviaAIJob {
	j := &gryviav1.GryviaAIJob{ObjectMeta: metav1.ObjectMeta{Annotations: map[string]string{AnnotationAcceleratorResource: string(name)}}}
	j.Spec.GPUs = 2
	return j
}

func TestExplicitAcceleratorPlacementUsesAdvertisedResource(t *testing.T) {
	node := func(name string, device corev1.ResourceName) corev1.Node {
		return corev1.Node{ObjectMeta: metav1.ObjectMeta{Name: name, Labels: map[string]string{"gryvia.io/gpu-count": "99"}},
			Status: corev1.NodeStatus{Allocatable: corev1.ResourceList{device: resource.MustParse("4")},
				Conditions: []corev1.NodeCondition{{Type: corev1.NodeReady, Status: corev1.ConditionTrue}}}}
	}
	nodes := []corev1.Node{node("nvidia", NVIDIADevice), node("amd", AMDDevice), node("intel", IntelXe)}
	legacy := acceleratorJob("")
	if got := filterNodes(nodes, legacy, nil, 2); len(got) != 1 || got[0].Name != "nvidia" {
		t.Fatalf("default NVIDIA placement must not use AMD or Intel labels: %v", got)
	}
	for _, tc := range []struct {
		device corev1.ResourceName
		node   string
	}{{NVIDIADevice, "nvidia"}, {AMDDevice, "amd"}, {IntelXe, "intel"}} {
		job := acceleratorJob(tc.device)
		if err := ValidateAccelerator(job); err != nil {
			t.Fatal(err)
		}
		got := filterNodes(nodes, job, nil, 2)
		if len(got) != 1 || got[0].Name != tc.node {
			t.Fatalf("%s selected wrong node: %v", tc.device, got)
		}
		if got := filterNodes(nodes, job, map[string]int64{tc.node: 3}, 2); len(got) != 0 {
			t.Fatalf("%s admitted despite occupied devices: %v", tc.device, got)
		}
	}
}

func TestExplicitAcceleratorRejectsConflicts(t *testing.T) {
	job := acceleratorJob("example.com/not-gpu")
	if ValidateAccelerator(job) == nil {
		t.Fatal("arbitrary resource accepted")
	}
	job = acceleratorJob(AMDDevice)
	job.Annotations[AnnotationGPUShare] = "0.5"
	if ValidateAccelerator(job) == nil {
		t.Fatal("fractional request accepted on explicit whole-device backend")
	}
	delete(job.Annotations, AnnotationGPUShare)
	job.Spec.Resources.Limits = corev1.ResourceList{NVIDIADevice: resource.MustParse("1")}
	if ValidateAccelerator(job) == nil {
		t.Fatal("mixed declared accelerator resources accepted")
	}
}

func TestNativePreemptionOnlyReclaimsMatchingDevice(t *testing.T) {
	e, err := NewNativeQueueEngine([]NativeQueuePolicy{{Name: "q", Borrow: true}})
	if err != nil {
		t.Fatal(err)
	}
	w := NativeWorkload{ID: "head", Queue: "q", DeviceResource: string(AMDDevice), Priority: 10, Replicas: 1, GPUPerPod: 1000}
	a := []NativeAllocation{{WorkloadID: "nvidia", Queue: "q", GPU: 1000, Preemptible: true}}
	if p, err := e.PlanAdmission(w, a, 0); err == nil || len(p.Victims) != 0 {
		t.Fatalf("wrong-vendor preemption: %+v %v", p, err)
	}
	a = append(a, NativeAllocation{WorkloadID: "amd", Queue: "q", DeviceResource: string(AMDDevice), GPU: 1000, Preemptible: true})
	p, err := e.PlanAdmission(w, a, 0)
	if err != nil || len(p.Victims) != 1 || p.Victims[0].WorkloadID != "amd" {
		t.Fatalf("expected only matching device victim: %+v %v", p, err)
	}
}

func TestPredictStartDoesNotCountOtherVendorCapacity(t *testing.T) {
	e, err := NewNativeQueueEngine([]NativeQueuePolicy{{Name: "q", Borrow: true}})
	if err != nil {
		t.Fatal(err)
	}
	e.PredictiveBackfill = true
	now := time.Unix(10000, 0)
	w := NativeWorkload{ID: "head", Queue: "q", DeviceResource: string(AMDDevice), Replicas: 1, GPUPerPod: 1000}
	a := []NativeAllocation{
		{WorkloadID: "nvidia", Queue: "q", GPU: 8000, ExpectedRelease: now.Add(time.Minute)},
		{WorkloadID: "amd", Queue: "q", GPU: 1000, DeviceResource: string(AMDDevice), ExpectedRelease: now.Add(2 * time.Minute)},
	}
	if at, ok := e.PredictStart(w, a, 1000, now); !ok || !at.Equal(now.Add(2*time.Minute)) {
		t.Fatalf("wrong pool release timing: %v %v", at, ok)
	}
}

func TestHoldsAreScopedByDevice(t *testing.T) {
	h := NewGPUHolds()
	now := time.Unix(10000, 0)
	h.Hold("nvidia", []string{"mixed"}, 2, time.Minute, now)
	h.HoldDevice("amd", string(AMDDevice), []string{"mixed"}, 4, time.Minute, now)
	if h.Held("", now)["mixed"] != 2 || h.HeldDevice("", string(AMDDevice), now)["mixed"] != 4 {
		t.Fatal("holds leaked across device pools")
	}
}
