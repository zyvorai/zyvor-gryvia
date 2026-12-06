// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

import "testing"

func TestBill(t *testing.T) {
	sku := func(basis string, mem int32) *GryviaGpuSkuSpec {
		return &GryviaGpuSkuSpec{GpuType: "H100", MemoryGiB: mem, BillingBasis: basis}
	}
	share := func(s, mem string) map[string]string {
		a := map[string]string{}
		if s != "" {
			a["gryvia.io/gpu-share"] = s
		}
		if mem != "" {
			a["gryvia.io/gpu-memory"] = mem
		}
		return a
	}
	one := GryviaAIJobSpec{GPUs: 1}
	for _, c := range []struct {
		name  string
		spec  GryviaAIJobSpec
		ann   map[string]string
		sku   *GryviaGpuSkuSpec
		gpus  float64
		vram  float64
		basis string
	}{
		{"no sku", one, share("0.5", "1024"), nil, 0.5, 0, ""},
		{"no memory size", one, share("0.5", "1024"), sku("", 0), 0.5, 0, ""},
		{"share basis reports vram", one, share("0.25", "61440"), sku("share", 80), 0.25, 60, ""},
		{"vram basis bills memory", one, share("0.25", "61440"), sku("vram", 80), 0.75, 60, "vram"},
		{"vram basis below share", one, share("0.5", "8192"), sku("vram", 80), 0.1, 8, "vram"},
		{"max basis keeps share", one, share("0.5", "8192"), sku("max", 80), 0.5, 8, "max"},
		{"max basis keeps memory", one, share("0.25", "61440"), sku("max", 80), 0.75, 60, "max"},
		{"vram without memory annotation follows share", one, share("0.5", ""), sku("vram", 80), 0.5, 40, "vram"},
		{"memory above the card is capped", one, share("0.5", "999999999"), sku("vram", 80), 1, 80, "vram"},
		{"whole job ignores the memory annotation", one, share("", "1024"), sku("vram", 80), 1, 80, "vram"},
		{"share of one ignores the memory annotation", one, share("1", "1024"), sku("vram", 80), 1, 80, "vram"},
		{"absolute share", GryviaAIJobSpec{GPUs: 4}, share("2.5", "1024"), sku("vram", 80), 2.5, 200, "vram"},
		{"mig slice of the sku's card", GryviaAIJobSpec{GPUs: 1, GpuType: "H100", MigProfile: "1g.12gb"}, nil, sku("vram", 96), 0.125, 12, "vram"},
		{"distributed", GryviaAIJobSpec{Distributed: &GryviaAIJobDistributedSpec{Enabled: true, Nodes: 2, GpusPerNode: 4}}, share("0.5", "20480"), sku("vram", 80), 2, 160, "vram"},
		{"tiny request never rounds to zero", one, share("0.5", "1"), sku("vram", 80), 0.001, 0.001, "vram"},
		{"unparsable memory follows share", one, share("0.5", "lots"), sku("vram", 80), 0.5, 40, "vram"},
		{"cpu job", GryviaAIJobSpec{}, nil, sku("vram", 80), 0, 0, ""},
	} {
		got := c.spec.Bill(c.ann, c.sku)
		if got.GPUs != c.gpus || got.VramGiB != c.vram || got.Basis != c.basis {
			t.Errorf("%s: got %+v, want gpus=%v vram=%v basis=%q", c.name, got, c.gpus, c.vram, c.basis)
		}
	}
}
