// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

import (
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

// Billing bases of a SKU: what a fractional request is billed for.
const (
	// BillingBasisShare bills the compute share (gryvia.io/gpu-share or the MIG profile). The default.
	BillingBasisShare = "share"
	// BillingBasisVRAM bills the fraction of the card's memory the job asks for.
	BillingBasisVRAM = "vram"
	// BillingBasisMax bills whichever of the compute share and the memory fraction is larger.
	BillingBasisMax = "max"
)

// Billing granularity of a SKU.
const (
	// BillingGranularityHour bills in whole hours (default, wall-clock hours).
	BillingGranularityHour = "hour"
	// BillingGranularityMinute prorates to the minute (ceil duration to minutes / 60).
	BillingGranularityMinute = "minute"
)

// GryviaSkuPrice is one price of a SKU for a region and/or tier. At least one of region and tier is set; an
// entry with only a region applies to every tier of that region, and the other way round.
// +kubebuilder:validation:XValidation:rule="has(self.region) || has(self.tier)",message="a price needs a region, a tier or both"
type GryviaSkuPrice struct {
	// Region this price applies to (compared case-insensitively with the tenant's spec.billing.region)
	// +kubebuilder:validation:Pattern=`^[A-Za-z0-9]([-A-Za-z0-9._]{0,61}[A-Za-z0-9])?$`
	Region string `json:"region,omitempty"`

	// Tier this price applies to (compared case-insensitively with the tenant's spec.billing.tier)
	// +kubebuilder:validation:Pattern=`^[A-Za-z0-9]([-A-Za-z0-9._]{0,61}[A-Za-z0-9])?$`
	Tier string `json:"tier,omitempty"`

	// HourlyRate is the price per GPU-hour
	// +kubebuilder:validation:Minimum=0
	HourlyRate float64 `json:"hourlyRate"`

	// Currency is the ISO currency code of hourlyRate; empty means the SKU's currency
	// +kubebuilder:validation:Pattern=`^[A-Z]{3}$`
	Currency string `json:"currency,omitempty"`
}

// GryviaGpuSkuSpec defines one entry of the provider's GPU price catalog.
// +kubebuilder:validation:XValidation:rule="!has(self.billingBasis) || self.billingBasis == 'share' || has(self.memoryGiB)",message="billingBasis vram or max needs memoryGiB"
type GryviaGpuSkuSpec struct {
	// GpuType is the GPU model this SKU prices (matches GryviaAIJob spec.gpuType), e.g. H100
	// +kubebuilder:validation:MinLength=1
	GpuType string `json:"gpuType"`

	// GpusPerUnit is the number of GPUs in one purchasable unit
	// +kubebuilder:default=1
	// +kubebuilder:validation:Minimum=1
	GpusPerUnit int32 `json:"gpusPerUnit,omitempty"`

	// HourlyRate is the price per GPU-hour in the SKU currency
	// +kubebuilder:validation:Minimum=0
	HourlyRate float64 `json:"hourlyRate"`

	// Currency is the ISO currency code of hourlyRate
	// +kubebuilder:default=USD
	Currency string `json:"currency,omitempty"`

	// SpotDiscount is the percentage discount for spot capacity (0-100)
	// +kubebuilder:validation:Minimum=0
	// +kubebuilder:validation:Maximum=100
	SpotDiscount int32 `json:"spotDiscount,omitempty"`

	// MemoryGiB is the memory (VRAM) of one GPU of this SKU. When set, usage records also report VRAM GiB-hours;
	// the price of one VRAM GiB-hour is then hourlyRate / memoryGiB.
	// +kubebuilder:validation:Minimum=1
	// +kubebuilder:validation:Maximum=4096
	MemoryGiB int32 `json:"memoryGiB,omitempty"`

	// Prices overrides hourlyRate and currency for a tenant's region and/or tier (GryviaTenant spec.billing.region
	// and spec.billing.tier). The best match wins: region and tier both equal, then region only, then tier only,
	// then hourlyRate. Each entry may use its own currency.
	// +kubebuilder:validation:MaxItems=64
	// +listType=atomic
	Prices []GryviaSkuPrice `json:"prices,omitempty"`

	// BillingBasis is what a job that asks for part of a GPU is billed for: share (the compute share, default),
	// vram (the memory fraction: gryvia.io/gpu-memory in MiB, else the share or MIG slice) or max (the larger of
	// the two). Use vram only where the sharing backend enforces memory limits: a request is billed as declared.
	// vram and max need memoryGiB.
	// +kubebuilder:validation:Enum=share;vram;max
	BillingBasis string `json:"billingBasis,omitempty"`

	// BillingGranularity controls proration: hour (default, wall-clock hours) or minute (ceil to minutes then /60).
	// +kubebuilder:validation:Enum=hour;minute
	// +kubebuilder:default=hour
	BillingGranularity string `json:"billingGranularity,omitempty"`

	// Description is shown in the catalog
	Description string `json:"description,omitempty"`

	// Enabled controls whether tenants can use and are billed with this SKU
	// +kubebuilder:default=true
	Enabled *bool `json:"enabled,omitempty"`
}

//+kubebuilder:object:root=true
//+kubebuilder:resource:scope=Cluster
//+kubebuilder:printcolumn:name="GPU",type=string,JSONPath=`.spec.gpuType`
//+kubebuilder:printcolumn:name="Rate",type=number,JSONPath=`.spec.hourlyRate`
//+kubebuilder:printcolumn:name="Currency",type=string,JSONPath=`.spec.currency`
//+kubebuilder:printcolumn:name="Enabled",type=boolean,JSONPath=`.spec.enabled`

// GryviaGpuSku is the Schema for the gryviagpuskus API. It is pure data (no controller).
type GryviaGpuSku struct {
	metav1.TypeMeta   `json:",inline"`
	metav1.ObjectMeta `json:"metadata,omitempty"`

	Spec GryviaGpuSkuSpec `json:"spec,omitempty"`
}

//+kubebuilder:object:root=true

// GryviaGpuSkuList contains a list of GryviaGpuSku
type GryviaGpuSkuList struct {
	metav1.TypeMeta `json:",inline"`
	metav1.ListMeta `json:"metadata,omitempty"`
	Items           []GryviaGpuSku `json:"items"`
}

func init() {
	SchemeBuilder.Register(&GryviaGpuSku{}, &GryviaGpuSkuList{})
}
