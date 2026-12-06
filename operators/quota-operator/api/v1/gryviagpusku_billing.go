// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

import (
	"math"
	"strconv"
	"strings"
)

// annotationGPUMemory is the GPU memory a fractional job asks for on each GPU, in MiB.
const annotationGPUMemory = "gryvia.io/gpu-memory"

// minBilledGPUs keeps a tiny memory request from rounding to zero: a record with effectiveGpus 0 reads as
// "whole GPUs".
const minBilledGPUs = 0.001

// Billing is what one run of a job is billed for.
type Billing struct {
	// GPUs is the billed GPU count (a usage record's effectiveGpus)
	GPUs float64
	// VramGiB is the GPU memory asked for over all GPUs; 0 when the SKU does not declare memoryGiB
	VramGiB float64
	// Basis is the SKU's billing basis when it is vram or max, else empty
	Basis string
}

// Bill applies a SKU's memory size and billing basis to a job. A nil SKU, or one without memoryGiB, bills the
// compute share (EffectiveGPUs).
func (s GryviaAIJobSpec) Bill(annotations map[string]string, sku *GryviaGpuSkuSpec) Billing {
	compute := s.EffectiveGPUs(annotations)
	b := Billing{GPUs: compute}
	if sku == nil || sku.MemoryGiB <= 0 || s.TotalGPUs() <= 0 {
		return b
	}
	vram := s.vramGPUs(annotations, float64(sku.MemoryGiB))
	b.VramGiB = roundGPUs(vram * float64(sku.MemoryGiB))
	switch sku.BillingBasis {
	case BillingBasisVRAM:
		b.GPUs, b.Basis = vram, BillingBasisVRAM
	case BillingBasisMax:
		b.GPUs, b.Basis = math.Max(compute, vram), BillingBasisMax
	default:
		return b
	}
	b.GPUs = math.Max(roundGPUs(b.GPUs), minBilledGPUs)
	return b
}

// vramGPUs is the memory a job asks for, in units of one whole GPU's memory. gryvia.io/gpu-memory counts only
// for a share below one GPU (that is when the sharing backends apply it); a share above 1 is an absolute GPU
// count and is taken as that much memory.
func (s GryviaAIJobSpec) vramGPUs(annotations map[string]string, memoryGiB float64) float64 {
	whole := float64(s.TotalGPUs())
	share, err := strconv.ParseFloat(strings.TrimSpace(annotations[annotationGPUShare]), 64)
	if err == nil && share > 0 {
		switch {
		case share > 1:
			return share
		case share == 1:
			return whole
		}
		mib, err := strconv.ParseInt(strings.TrimSpace(annotations[annotationGPUMemory]), 10, 64)
		if err == nil && mib > 0 {
			return whole * math.Min(1, float64(mib)/(memoryGiB*1024))
		}
		return whole * share
	}
	if s.MigProfile != "" {
		if m := migMemoryRe.FindStringSubmatch(strings.TrimSpace(s.MigProfile)); len(m) == 2 {
			if slice, err := strconv.ParseFloat(m[1], 64); err == nil && slice > 0 {
				return whole * math.Min(1, slice/memoryGiB)
			}
		}
	}
	return whole
}
