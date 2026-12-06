// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

import (
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

// GryviaGpuPoolSpec defines the desired state of GryviaGpuPool
type GryviaGpuPoolSpec struct {
	// NodeSelector selects the GryviaGpuNodes that belong to this pool
	NodeSelector map[string]string `json:"nodeSelector,omitempty"`

	// SharingRatio is the maximum overcommit ratio (1.0 = no overcommit, 2.0 = up to 2x physical GPUs)
	// +kubebuilder:validation:Minimum=1
	// +kubebuilder:validation:Maximum=16
	SharingRatio float64 `json:"sharingRatio,omitempty"`

	// Isolation is the preferred isolation mode for workloads in this pool
	// +kubebuilder:validation:Enum=dedicated;mig;mps;time-slice
	Isolation string `json:"isolation,omitempty"`

	// Overcommit controls how overcommit is enforced
	// +kubebuilder:validation:Enum=none;soft;hard
	Overcommit string `json:"overcommit,omitempty"`

	// MaxVGpusPerCard is the maximum number of virtual GPUs that may be created from one physical card
	// +kubebuilder:validation:Minimum=1
	// +kubebuilder:validation:Maximum=48
	MaxVGpusPerCard int `json:"maxVGpusPerCard,omitempty"`

	// AllowedTenants restricts which tenants may schedule into this pool (empty or ["*"] means all)
	AllowedTenants []string `json:"allowedTenants,omitempty"`

	// SharingPolicyRef optionally points to a GryviaGPUSharingPolicy that implements the isolation mode
	SharingPolicyRef string `json:"sharingPolicyRef,omitempty"`
}

// GryviaGpuPoolStatus defines the observed state of GryviaGpuPool
type GryviaGpuPoolStatus struct {
	// PhysicalGPUs is the number of physical GPUs currently in the pool
	PhysicalGPUs int `json:"physicalGPUs,omitempty"`

	// AllocatedVGpus is the number of virtual GPU units currently allocated
	AllocatedVGpus int `json:"allocatedVGpus,omitempty"`

	// EffectiveCapacity is the maximum virtual GPUs allowed by the sharing ratio
	EffectiveCapacity int `json:"effectiveCapacity,omitempty"`

	// Utilization is allocated / effective capacity (0-1)
	Utilization float64 `json:"utilization,omitempty"`

	// Nodes lists the GryviaGpuNode names currently matched
	Nodes []string `json:"nodes,omitempty"`

	// Conditions represent the latest available observations
	Conditions []metav1.Condition `json:"conditions,omitempty"`
}

//+kubebuilder:object:root=true
//+kubebuilder:subresource:status
//+kubebuilder:resource:scope=Cluster
//+kubebuilder:printcolumn:name="Physical",type=integer,JSONPath=.status.physicalGPUs
//+kubebuilder:printcolumn:name="Allocated",type=integer,JSONPath=.status.allocatedVGpus
//+kubebuilder:printcolumn:name="Capacity",type=integer,JSONPath=.status.effectiveCapacity
//+kubebuilder:printcolumn:name="Util",type=number,JSONPath=.status.utilization
//+kubebuilder:printcolumn:name="Age",type=date,JSONPath=.metadata.creationTimestamp

// GryviaGpuPool is the Schema for the gryviagpupools API
type GryviaGpuPool struct {
	metav1.TypeMeta   `json:",inline"`
	metav1.ObjectMeta `json:"metadata,omitempty"`

	Spec   GryviaGpuPoolSpec   `json:"spec,omitempty"`
	Status GryviaGpuPoolStatus `json:"status,omitempty"`
}

//+kubebuilder:object:root=true

// GryviaGpuPoolList contains a list of GryviaGpuPool
type GryviaGpuPoolList struct {
	metav1.TypeMeta `json:",inline"`
	metav1.ListMeta `json:"metadata,omitempty"`
	Items           []GryviaGpuPool `json:"items"`
}

func init() {
	SchemeBuilder.Register(&GryviaGpuPool{}, &GryviaGpuPoolList{})
}
