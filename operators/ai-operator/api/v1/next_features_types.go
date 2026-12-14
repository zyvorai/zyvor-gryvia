// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

// Next-features type extensions (skeleton).
// These fields are additive and optional. Controllers that consume them
// are implemented in follow-on work.

// HybridFleetConfig is used by Priority 1 (NVIDIA + Apple Silicon).
// +optional
type HybridFleetConfig struct {
	// PreferredRuntime is one of: vllm, mlx, llama.cpp, any.
	// +optional
	PreferredRuntime string `json:"preferredRuntime,omitempty"`

	// AllowAppleSilicon permits placement on unified-memory nodes.
	// +optional
	AllowAppleSilicon bool `json:"allowAppleSilicon,omitempty"`
}

// InferenceServingConfig is used by Priority 3 (production inference).
// +optional
type InferenceServingConfig struct {
	// Engine is the serving runtime (vllm, tensorrt-llm, triton).
	// +optional
	Engine string `json:"engine,omitempty"`

	// ContinuousBatching enables continuous batching when the engine supports it.
	// +optional
	ContinuousBatching bool `json:"continuousBatching,omitempty"`
}

// DynamicDAGConfig is used by Priority 4.
// +optional
type DynamicDAGConfig struct {
	// FanOutParallelism is the max concurrent children for a forEach step.
	// +optional
	FanOutParallelism int32 `json:"fanOutParallelism,omitempty"`
}

// CarbonAwareConfig is used by Priority 5.
// +optional
type CarbonAwareConfig struct {
	// PreferLowCarbon asks the scheduler to bias toward lower-carbon nodes (recommend-only first).
	// +optional
	PreferLowCarbon bool `json:"preferLowCarbon,omitempty"`
}

// IsolationConfig is used by Priority 6.
// +optional
type IsolationConfig struct {
	// Level is one of: none, kata, gvisor, nvidia-cc.
	// +optional
	Level string `json:"level,omitempty"`
}

// RightSizeConfig is used by Priority 7.
// +optional
type RightSizeConfig struct {
	// EnableIdleReclaim allows opt-in idle detection and recommendation.
	// +optional
	EnableIdleReclaim bool `json:"enableIdleReclaim,omitempty"`
}
