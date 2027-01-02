// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

// GPUsPerPod is the number of GPUs each pod of the job asks for: distributed.gpusPerNode when a
// distributed job sets it, otherwise 1 for a distributed job with spec.gpus set, and spec.gpus for
// any other job (0 is CPU-only, negative counts as 1). The workload, placement, capacity estimates
// and quota all take the per-pod count from here, so they cannot disagree.
func (s GryviaAIJobSpec) GPUsPerPod() int32 {
	if s.Distributed != nil && s.Distributed.Enabled {
		if s.Distributed.GpusPerNode > 0 {
			return s.Distributed.GpusPerNode
		}
		if s.GPUs == 0 {
			return 0
		}
		return 1
	}
	if s.GPUs < 0 {
		return 1
	}
	return s.GPUs
}

// TotalGPUs is the number of GPUs the job holds in total: distributed.nodes pods with
// GPUsPerPod GPUs each for a distributed job, one such pod otherwise. It mirrors the
// controller's replica and per-pod counts and is what quota and budget checks must use.
func (s GryviaAIJobSpec) TotalGPUs() int32 {
	if s.Distributed != nil && s.Distributed.Enabled {
		nodes := s.Distributed.Nodes
		if nodes < 1 {
			nodes = 1
		}
		return nodes * s.GPUsPerPod()
	}
	return s.GPUsPerPod()
}
