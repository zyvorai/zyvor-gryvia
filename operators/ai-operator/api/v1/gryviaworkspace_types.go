// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

import (
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
)

// WorkspaceType defines the type of development environment
type WorkspaceType string

const (
	WorkspaceTypeJupyter WorkspaceType = "jupyter"
	WorkspaceTypeVSCode  WorkspaceType = "vscode"
	// WorkspaceTypeApp runs any HTTP application image (spec.image and spec.ports are required). The first port is
	// the one opened at /ws/<namespace>/<name>/; the others are reachable at /wsp/<namespace>/<name>/<port>/.
	WorkspaceTypeApp WorkspaceType = "app"
)

// WorkspacePort is a TCP port of the workload that is exposed through the gateway.
type WorkspacePort struct {
	// Name is a DNS label of at most 15 characters. Defaults to "p<port>".
	// +kubebuilder:validation:MaxLength=15
	// +kubebuilder:validation:Pattern=`^[a-z0-9]([-a-z0-9]*[a-z0-9])?$`
	// +optional
	Name string `json:"name,omitempty"`

	// Port is the container port the workload listens on (HTTP).
	// +kubebuilder:validation:Minimum=1
	// +kubebuilder:validation:Maximum=65535
	Port int32 `json:"port"`
}

// WorkspacePortStatus reports where one exposed port can be reached.
type WorkspacePortStatus struct {
	// Name of the port.
	Name string `json:"name"`
	// Port is the container port.
	Port int32 `json:"port"`
	// Primary is true for the port served at the workspace's main URL.
	Primary bool `json:"primary,omitempty"`
	// URL is the gateway path (authenticated) when the workspace proxy is on, else the in-cluster address.
	URL string `json:"url,omitempty"`
}

// GryviaWorkspaceSpec defines the desired state of GryviaWorkspace
type GryviaWorkspaceSpec struct {
	// Type is the workspace environment type (jupyter, vscode)
	Type WorkspaceType `json:"type"`

	// GPUCount is the number of GPUs to attach to the workspace
	GPUCount int32 `json:"gpuCount,omitempty"`

	// GPUType is the preferred GPU type
	GPUType string `json:"gpuType,omitempty"`

	// Image is the container image (defaults to a standard JupyterLab or VS Code image)
	Image string `json:"image,omitempty"`

	// Storage is the PVC size for persistent workspace data (e.g., "50Gi")
	Storage string `json:"storage,omitempty"`

	// StorageClassName is the storage class for the workspace PVC
	StorageClassName string `json:"storageClassName,omitempty"`

	// IdleTimeoutMinutes is the number of minutes of inactivity before scaling down
	IdleTimeoutMinutes int32 `json:"idleTimeoutMinutes,omitempty"`

	// MaxLifetimeHours is the maximum workspace lifetime in hours before auto-shutdown
	MaxLifetimeHours int32 `json:"maxLifetimeHours,omitempty"`

	// Env is a list of additional environment variables for the workspace
	Env map[string]string `json:"env,omitempty"`

	// Resources defines CPU/memory requests and limits
	CPURequest string `json:"cpuRequest,omitempty"`
	MemRequest string `json:"memRequest,omitempty"`
	CPULimit   string `json:"cpuLimit,omitempty"`
	MemLimit   string `json:"memLimit,omitempty"`

	// Paused indicates whether the workspace should be scaled down
	Paused bool `json:"paused,omitempty"`

	// Ports are HTTP ports of the workload exposed through the gateway's authenticated proxy, each at
	// /wsp/<namespace>/<name>/<port>/. For type app the first entry is the main port (served at the workspace URL);
	// for jupyter and vscode they are extra ports besides 8888 / 8080. At most 16, unique port numbers.
	// +kubebuilder:validation:MaxItems=16
	// +optional
	Ports []WorkspacePort `json:"ports,omitempty"`

	// Command overrides the image entrypoint (type app).
	// +optional
	Command []string `json:"command,omitempty"`

	// Args are the container arguments (type app).
	// +optional
	Args []string `json:"args,omitempty"`

	// ReadinessPath is the HTTP path probed on the main port of an app (default "/").
	// +optional
	ReadinessPath string `json:"readinessPath,omitempty"`

	// MountPath is where the workspace volume is mounted (default /workspace).
	// +optional
	MountPath string `json:"mountPath,omitempty"`
}

// WorkspacePhase represents the current state of a workspace
type WorkspacePhase string

const (
	WorkspacePhasePending     WorkspacePhase = "Pending"
	WorkspacePhaseRunning     WorkspacePhase = "Running"
	WorkspacePhaseIdle        WorkspacePhase = "Idle"
	WorkspacePhasePaused      WorkspacePhase = "Paused"
	WorkspacePhaseTerminating WorkspacePhase = "Terminating"
	WorkspacePhaseFailed      WorkspacePhase = "Failed"
)

// GryviaWorkspaceStatus defines the observed state of GryviaWorkspace
type GryviaWorkspaceStatus struct {
	// Phase is the current workspace phase
	Phase string `json:"phase,omitempty"`

	// Conditions represent the latest available observations
	Conditions []metav1.Condition `json:"conditions,omitempty"`

	// PodName is the name of the workspace pod
	PodName string `json:"podName,omitempty"`

	// URL is the access URL for the workspace
	URL string `json:"url,omitempty"`

	// LastActivity is the timestamp of the last detected user activity
	LastActivity *metav1.Time `json:"lastActivity,omitempty"`

	// StartTime is when the workspace pod started
	StartTime *metav1.Time `json:"startTime,omitempty"`

	// PVCName is the name of the persistent volume claim for the workspace
	PVCName string `json:"pvcName,omitempty"`

	// ServiceName is the name of the Kubernetes Service exposing the workspace
	ServiceName string `json:"serviceName,omitempty"`

	// Message provides additional status information
	Message string `json:"message,omitempty"`

	// Ports lists every exposed port with its URL.
	Ports []WorkspacePortStatus `json:"ports,omitempty"`
}

//+kubebuilder:object:root=true
//+kubebuilder:subresource:status
//+kubebuilder:resource:scope=Namespaced
//+kubebuilder:printcolumn:name="Type",type=string,JSONPath=`.spec.type`
//+kubebuilder:printcolumn:name="GPUs",type=integer,JSONPath=`.spec.gpuCount`
//+kubebuilder:printcolumn:name="Phase",type=string,JSONPath=`.status.phase`
//+kubebuilder:printcolumn:name="URL",type=string,JSONPath=`.status.url`
//+kubebuilder:printcolumn:name="Age",type=date,JSONPath=`.metadata.creationTimestamp`

// GryviaWorkspace is the Schema for the gryviaworkspaces API
type GryviaWorkspace struct {
	metav1.TypeMeta   `json:",inline"`
	metav1.ObjectMeta `json:"metadata,omitempty"`

	Spec   GryviaWorkspaceSpec   `json:"spec,omitempty"`
	Status GryviaWorkspaceStatus `json:"status,omitempty"`
}

//+kubebuilder:object:root=true

// GryviaWorkspaceList contains a list of GryviaWorkspace
type GryviaWorkspaceList struct {
	metav1.TypeMeta `json:",inline"`
	metav1.ListMeta `json:"metadata,omitempty"`
	Items           []GryviaWorkspace `json:"items"`
}

func init() {
	SchemeBuilder.Register(&GryviaWorkspace{}, &GryviaWorkspaceList{})
}
