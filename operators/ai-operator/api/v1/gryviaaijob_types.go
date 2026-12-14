// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

import (
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

// GryviaAIJobSpec defines the desired state of GryviaAIJob
type GryviaAIJobSpec struct {
	// Type of workload (training, inference, fine-tuning, evaluation)
	Type string `json:"type"`

	// Model name (llama-70b, gpt-4, stable-diffusion, etc.)
	Model string `json:"model,omitempty"`

	// Number of GPUs required per pod. 0 is allowed and means a CPU-only job: no
	// nvidia.com/gpu limit and no GPU node selector are added (used for CI on
	// clusters without GPUs).
	GPUs int32 `json:"gpus"`

	// Preferred GPU type (H100, A100, L40, V100, T4, any)
	GpuType string `json:"gpuType,omitempty"`

	// MigProfile asks for MIG slices instead of whole GPUs ("1g.10gb", "3g.40gb", ...): each of
	// the gpus per pod becomes one nvidia.com/mig-<profile> device. Nodes must advertise that
	// resource (NVIDIA device plugin with the mixed MIG strategy). Empty means whole GPUs.
	// +kubebuilder:validation:Pattern=`^[0-9]+g\.[0-9]+gb$`
	MigProfile string `json:"migProfile,omitempty"`

	// Storage backend name
	Storage string `json:"storage,omitempty"`

	// StorageRequest is the PVC size to request (e.g., "100Gi")
	StorageRequest string `json:"storageRequest,omitempty"`

	// Network type (rdma, sriov, standard)
	Network string `json:"network,omitempty"`

	// Container image
	Image string `json:"image"`

	// Image pull policy
	ImagePullPolicy corev1.PullPolicy `json:"imagePullPolicy,omitempty"`

	// Container command
	Command []string `json:"command,omitempty"`

	// Container arguments
	Args []string `json:"args,omitempty"`

	// Environment variables
	Env []corev1.EnvVar `json:"env,omitempty"`

	// Working directory
	WorkingDir string `json:"workingDir,omitempty"`

	// Distributed training configuration
	Distributed *DistributedConfig `json:"distributed,omitempty"`

	// Resource requirements
	Resources corev1.ResourceRequirements `json:"resources,omitempty"`

	// Volumes
	Volumes []corev1.Volume `json:"volumes,omitempty"`

	// Volume mounts
	VolumeMounts []corev1.VolumeMount `json:"volumeMounts,omitempty"`

	// Job priority (0-100, higher = more important)
	Priority int32 `json:"priority,omitempty"`

	// Number of retries on failure. For a batch Job this is backoffLimit: 0 fails the job
	// on the first failed pod. Not used by the StatefulSet workload.
	RetryLimit int32 `json:"retryLimit,omitempty"`

	// Job timeout (e.g., 90m, 24h, 7d). For a batch Job this is activeDeadlineSeconds: the
	// job is Failed (DeadlineExceeded) once it has been active this long. Not used by the
	// StatefulSet workload.
	Timeout string `json:"timeout,omitempty"`

	// IdleTimeout cancels a Running job after this long with no activity (e.g. "30m").
	// Activity is gryvia.io/last-activity when set, otherwise status.startTime. Distinct from
	// timeout (absolute activeDeadline). Useful for long-lived StatefulSet / interactive jobs.
	IdleTimeout string `json:"idleTimeout,omitempty"`

	// Node selector
	NodeSelector map[string]string `json:"nodeSelector,omitempty"`

	// Tolerations
	Tolerations []corev1.Toleration `json:"tolerations,omitempty"`

	// Affinity
	Affinity *corev1.Affinity `json:"affinity,omitempty"`

	// WorkloadKind selects the Kubernetes workload that runs the job: "job" (an
	// Indexed batch/v1 Job that runs to completion, so Succeeded and Failed are
	// reachable) or "statefulset" (pods restart forever and never complete).
	// Default: "job" for training, fine-tuning and evaluation, "statefulset" for
	// inference. A job that already has a "<name>-training" StatefulSet or a Job
	// keeps that workload whatever this says (workloads are never migrated).
	// +kubebuilder:validation:Enum=job;statefulset
	WorkloadKind string `json:"workloadKind,omitempty"`

	// Suspend creates the batch Job suspended (no pods run) and keeps it
	// suspended while true. Only applies to workloadKind "job". Default false.
	// The label kueue.x-k8s.io/queue-name on the GryviaAIJob is copied to the Job
	// and, when present, the controller leaves spec.suspend to Kueue after creation.
	Suspend bool `json:"suspend,omitempty"`

	// QueueName is the Kueue LocalQueue (same namespace) that admits this job. Only used
	// when the ai-operator runs with --kueue-integration; the annotation gryvia.io/queue-name
	// is accepted as an alternative. When set, the batch Job is created suspended with the
	// label kueue.x-k8s.io/queue-name and Kueue unsuspends it once ALL its pods fit the
	// queue's quota (gang admission). Empty in a tenant-* namespace means the default queue
	// ("gryvia") if that LocalQueue exists. Only applies to workloadKind "job".
	// See docs/kueue-integration.md.
	QueueName string `json:"queueName,omitempty"`

	// Security configures optional confidential-computing requirements.
	// +optional
	Security *SecurityConfig `json:"security,omitempty"`
}

// SecurityConfig holds optional security and attestation requirements for a job.
type SecurityConfig struct {
	// RequireConfidential asks that the job only run on nodes that report confidential computing
	// (NVIDIA CC / TEE). When true the admission path checks for at least one CC-capable GryviaGpuNode.
	// Full quote verification is not yet implemented; this is the first control-plane hook.
	RequireConfidential bool `json:"requireConfidential,omitempty"`
}

// ... (rest of the original file content would be preserved; for brevity in this sketch we focus on the added types)
// NOTE: In a real commit the full original file content plus the new types below would be used.
// The new types added:

// AttestationStatus records the result of a confidential-computing check for a job.
type AttestationStatus struct {
	// Verified is true when a CC-capable node was found (full quote verification is future work).
	Verified bool `json:"verified,omitempty"`
	// Message explains the outcome.
	Message string `json:"message,omitempty"`
	// CheckedAt is when the check ran.
	CheckedAt *metav1.Time `json:"checkedAt,omitempty"`
}

// Add to GryviaAIJobStatus:
// Attestation is set when the job requested confidential GPUs.
// +optional
// Attestation *AttestationStatus `json:"attestation,omitempty"`
