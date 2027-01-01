// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"fmt"
	"strings"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/util/validation"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

const (
	AnnotationAcceleratorResource                     = "gryvia.io/accelerator-resource"
	AnnotationDRAClaimTemplate                        = "gryvia.io/dra-claim-template"
	NVIDIADevice                  corev1.ResourceName = "nvidia.com/gpu"
	AMDDevice                     corev1.ResourceName = "amd.com/gpu"
	IntelI915                     corev1.ResourceName = "gpu.intel.com/i915"
	IntelXe                       corev1.ResourceName = "gpu.intel.com/xe"
)

// AcceleratorResource returns the exact device-plugin resource, not a vendor
// label or an interchangeable GPU count. The default remains NVIDIA.
func AcceleratorResource(job *gryviav1.GryviaAIJob) corev1.ResourceName {
	if job.Spec.MigProfile != "" {
		return MigResourceName(job.Spec.MigProfile)
	}
	if name := job.Annotations[AnnotationAcceleratorResource]; name != "" {
		return corev1.ResourceName(name)
	}
	return NVIDIADevice
}

func IsAcceleratorResource(name corev1.ResourceName) bool {
	switch name {
	case NVIDIADevice, AMDDevice, IntelI915, IntelXe:
		return true
	}
	return strings.HasPrefix(string(name), "nvidia.com/mig-")
}

func UsesDRA(job *gryviav1.GryviaAIJob) bool {
	return job.Annotations[AnnotationDRAClaimTemplate] != ""
}

// ValidateAccelerator prevents mixing distinct allocation backends. Explicit
// device-plugin requests must use spec.gpus/distributed.gpusPerNode rather
// than independently declared limits that could evade quota accounting.
func ValidateAccelerator(job *gryviav1.GryviaAIJob) error {
	raw := job.Annotations[AnnotationAcceleratorResource]
	dra := UsesDRA(job)
	if raw == "" && !dra {
		if strings.EqualFold(strings.TrimSpace(job.Annotations[AnnotationGPUIsolation]), GPUIsolationDRA) {
			return fmt.Errorf("DRA requires %s", AnnotationDRAClaimTemplate)
		}
		return nil
	}
	if job.Spec.Distributed != nil && job.Spec.Distributed.Enabled && job.Spec.Distributed.GpusPerNode <= 0 {
		return fmt.Errorf("distributed accelerator allocation requires distributed.gpusPerNode")
	}
	if GPUsPerPlacedNode(job) <= 0 {
		return fmt.Errorf("explicit accelerator allocation requires a positive GPU count")
	}
	if raw != "" {
		switch corev1.ResourceName(raw) {
		case NVIDIADevice, AMDDevice, IntelI915, IntelXe:
		default:
			return fmt.Errorf("unsupported accelerator resource %q", raw)
		}
	}
	if (raw != "" && dra) || job.Spec.MigProfile != "" || job.Annotations[AnnotationGPUShare] != "" ||
		job.Annotations[AnnotationMIGProfile] != "" {
		return fmt.Errorf("explicit accelerator resources, DRA, MIG and fractional shares are mutually exclusive")
	}
	mode := job.Annotations[AnnotationGPUIsolation]
	if mode != "" && ((!dra && mode != GPUIsolationFull) || (dra && mode != GPUIsolationDRA)) {
		return fmt.Errorf("GPU isolation %q conflicts with selected accelerator backend", mode)
	}
	if dra {
		if len(validation.IsDNS1123Subdomain(job.Annotations[AnnotationDRAClaimTemplate])) != 0 {
			return fmt.Errorf("DRA claim template must be a valid namespaced object name")
		}
		if job.Spec.WorkloadKind == gryviav1.WorkloadKindStatefulSet ||
			(job.Spec.WorkloadKind == "" && job.Spec.Type == "inference") {
			return fmt.Errorf("DRA currently requires workloadKind: job")
		}
	}
	for _, resources := range []corev1.ResourceList{job.Spec.Resources.Requests, job.Spec.Resources.Limits} {
		for name := range resources {
			if IsAcceleratorResource(name) {
				return fmt.Errorf("declare accelerator count using spec.gpus, not resources[%s]", name)
			}
		}
	}
	if len(job.Spec.Resources.Claims) != 0 {
		return fmt.Errorf("explicit accelerator allocation cannot be combined with custom resource claims")
	}
	return nil
}

// NativeDeviceKey preserves the historic NVIDIA default for zero-valued
// workloads and allocation records.
func NativeDeviceKey(name string) string {
	if name == "" {
		return string(NVIDIADevice)
	}
	return name
}
