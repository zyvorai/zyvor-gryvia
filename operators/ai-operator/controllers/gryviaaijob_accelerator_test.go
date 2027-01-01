// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"testing"

	"k8s.io/apimachinery/pkg/api/meta"
	"k8s.io/apimachinery/pkg/api/resource"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"

	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/scheduler"
)

func TestNativeGateSeparatesAcceleratorPools(t *testing.T) {
	amd := gateJob("amd", 100)
	amd.Annotations = map[string]string{scheduler.AnnotationAcceleratorResource: string(scheduler.AMDDevice)}
	nvidia := gateJob("nvidia", 1)
	node := gateNode()
	r, c := newAIJobReconciler(amd, nvidia, node, gatePolicy(validGatePolicy))
	r.NativeQueueScheduler = true
	done, current := callGate(t, r, c, amd.Name)
	if !done || current.Status.Phase != PhaseQueued {
		t.Fatal("AMD job admitted using NVIDIA capacity")
	}
	done, current = callGate(t, r, c, nvidia.Name)
	if done || !meta.IsStatusConditionTrue(current.Status.Conditions, ConditionNativeAdmitted) {
		t.Fatal("unavailable AMD head blocked NVIDIA admission")
	}
}

func TestNativeGateSharesQuotaAcrossAcceleratorPools(t *testing.T) {
	amd := gateJob("amd", 100)
	amd.Annotations = map[string]string{scheduler.AnnotationAcceleratorResource: string(scheduler.AMDDevice)}
	nvidia := gateJob("nvidia", 1)
	nvidia.Spec.GPUs = 8
	nvidia.Status.Phase = PhaseRunning
	node := gateNode()
	node.Status.Allocatable[scheduler.AMDDevice] = resource.MustParse("8")
	r, c := newAIJobReconciler(amd, nvidia, node, gatePolicy(validGatePolicy))
	r.NativeQueueScheduler = true
	done, current := callGate(t, r, c, amd.Name)
	if !done || current.Status.Phase != PhaseQueued {
		t.Fatal("AMD job bypassed shared GPU quota")
	}
}

func TestAcceleratorPodResourcesAndDRAClaim(t *testing.T) {
	r := &GryviaAIJobReconciler{}
	job := gateJob("amd", 1)
	job.Annotations = map[string]string{scheduler.AnnotationAcceleratorResource: string(scheduler.AMDDevice)}
	res := r.buildResources(job, 2)
	q := res.Limits[scheduler.AMDDevice]
	req := res.Requests[scheduler.AMDDevice]
	if q.Value() != 2 || req.Value() != 2 || len(res.Limits) != 1 {
		t.Fatalf("wrong accelerator resources: %+v", res)
	}
	job.Annotations = map[string]string{scheduler.AnnotationDRAClaimTemplate: "gpu-template"}
	bj, err := r.buildJob(job)
	if err != nil {
		t.Fatal(err)
	}
	spec := bj.Spec.Template.Spec
	if len(spec.ResourceClaims) != 1 || spec.ResourceClaims[0].ResourceClaimTemplateName == nil ||
		*spec.ResourceClaims[0].ResourceClaimTemplateName != "gpu-template" || len(spec.Containers[0].Resources.Claims) != 1 ||
		spec.Containers[0].Resources.Claims[0].Name != spec.ResourceClaims[0].Name {
		t.Fatalf("missing per-pod claim reference: %+v", spec)
	}
	if _, exists := spec.Containers[0].Resources.Limits[scheduler.NVIDIADevice]; exists {
		t.Fatal("DRA pod also requested a device-plugin GPU")
	}
	r.NativeQueueScheduler = true
	if r.validateAcceleratorBackend(job) != nil {
		t.Fatal("native DRA compatibility is checked by queue policy")
	}
}

func TestDRAClaimTemplateRequiresExactCount(t *testing.T) {
	exact := map[string]interface{}{"deviceClassName": "gpu.example.com", "count": int64(2), "allocationMode": "ExactCount"}
	request := map[string]interface{}{"name": "gpu", "exactly": exact}
	template := &unstructured.Unstructured{Object: map[string]interface{}{
		"spec": map[string]interface{}{"spec": map[string]interface{}{"devices": map[string]interface{}{"requests": []interface{}{request}}}},
	}}
	if err := validateAcceleratorClaimTemplate(template, 2); err != nil {
		t.Fatal(err)
	}
	if validateAcceleratorClaimTemplate(template, 1) == nil {
		t.Fatal("GPU quota shape mismatch accepted")
	}
	exact["allocationMode"] = "All"
	if validateAcceleratorClaimTemplate(template, 2) == nil {
		t.Fatal("unbounded device allocation accepted")
	}
}
