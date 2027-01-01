// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"testing"
	"time"

	gryviav1 "github.com/zyvorai/gryvia/operators/gpu-operator/api/v1"
	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
)

func maintenanceFixture(t *testing.T) (*gryviav1.GryviaHealthCheck, *corev1.Node, maintenancePolicy, time.Time) {
	t.Helper()
	now := time.Unix(1700000000, 0).UTC()
	p := maintenancePolicy{
		Mode: "scheduled", Start: now.Add(-time.Minute), End: now.Add(time.Hour),
		Nodes: []maintenanceNode{{Name: "gpu", UID: "node-uid"}}, CheckpointMaxAgeSeconds: 300,
	}
	hc := &gryviav1.GryviaHealthCheck{
		ObjectMeta: metav1.ObjectMeta{Name: "maintenance", UID: "hc-uid", Generation: 1},
		Spec: gryviav1.GryviaHealthCheckSpec{
			Target:    gryviav1.HealthCheckTarget{Type: "node", Selector: map[string]string{"pool": "test"}},
			OnFailure: &gryviav1.FailureActions{Drain: true},
		},
	}
	setMaintenancePolicy(t, hc, p)
	node := &corev1.Node{ObjectMeta: metav1.ObjectMeta{Name: "gpu", UID: "node-uid", Labels: map[string]string{"pool": "test"}}}
	return hc, node, p, now
}

func setMaintenancePolicy(t *testing.T, hc *gryviav1.GryviaHealthCheck, p maintenancePolicy) {
	t.Helper()
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	hc.Annotations = map[string]string{maintenanceAnnotation: string(raw)}
}

type maintenanceReadFake struct {
	client.Reader
	reservations []string
	listErr      error
	aiJob        *unstructured.Unstructured
}

func (f maintenanceReadFake) List(ctx context.Context, list client.ObjectList, opts ...client.ListOption) error {
	if l, ok := list.(*unstructured.UnstructuredList); ok {
		if f.listErr != nil {
			return f.listErr
		}
		l.Items = []unstructured.Unstructured{{Object: map[string]any{
			"status": map[string]any{"allocatedNodes": f.reservations},
		}}}
		// NestedStringSlice expects the unstructured JSON []any representation.
		names := make([]any, 0, len(f.reservations))
		for _, name := range f.reservations {
			names = append(names, name)
		}
		l.Items[0].Object["status"] = map[string]any{"allocatedNodes": names}
		return nil
	}
	return f.Reader.List(ctx, list, opts...)
}

func (f maintenanceReadFake) Get(ctx context.Context, key client.ObjectKey, obj client.Object, opts ...client.GetOption) error {
	if u, ok := obj.(*unstructured.Unstructured); ok && f.aiJob != nil {
		*u = *f.aiJob.DeepCopy()
		return nil
	}
	return f.Reader.Get(ctx, key, obj, opts...)
}

func TestMaintenancePolicyValidation(t *testing.T) {
	hc, _, p, _ := maintenanceFixture(t)
	if _, err := parseMaintenancePolicy(hc); err != nil {
		t.Fatal(err)
	}
	p.Nodes = append(p.Nodes, p.Nodes[0])
	setMaintenancePolicy(t, hc, p)
	if _, err := parseMaintenancePolicy(hc); err == nil {
		t.Fatal("duplicate node accepted")
	}
	hc.Annotations[maintenanceAnnotation] = `{"mode":"scheduled","unknown":true}`
	if _, err := parseMaintenancePolicy(hc); err == nil {
		t.Fatal("unknown policy fields accepted")
	}
}

func TestMaintenanceReservationAndWindowBlock(t *testing.T) {
	hc, node, _, now := maintenanceFixture(t)
	ctx := context.Background()
	base := fake.NewClientBuilder().WithScheme(newGpuNodeTestScheme()).WithObjects(hc, node).Build()
	r := &GryviaHealthCheckReconciler{Client: base, APIReader: maintenanceReadFake{Reader: base, reservations: []string{"gpu"}},
		EnableRemediation: true, Now: func() time.Time { return now }}
	if err := r.reconcileMaintenance(ctx, hc, []corev1.Node{*node}, nil, now); err == nil {
		t.Fatal("reservation claim did not block maintenance")
	}
	if err := base.Get(ctx, client.ObjectKeyFromObject(node), node); err != nil || node.Spec.Unschedulable {
		t.Fatal("reservation-protected node was cordoned")
	}
	r.APIReader = maintenanceReadFake{Reader: base, listErr: errors.New("unavailable")}
	if err := r.reconcileMaintenance(ctx, hc, []corev1.Node{*node}, nil, now); err == nil {
		t.Fatal("missing reservation inventory did not fail closed")
	}
	if err := r.reconcileMaintenance(ctx, hc, []corev1.Node{*node}, nil, now.Add(2*time.Hour)); err != nil {
		t.Fatal(err)
	}
	if node.Spec.Unschedulable {
		t.Fatal("closed window caused mutation")
	}
}

func TestMaintenanceAllPodsPreflightAndPDB(t *testing.T) {
	ctx := context.Background()
	hc, node, _, now := maintenanceFixture(t)
	owner := true
	pod := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: "worker", Namespace: "ns", UID: "pod-uid",
		Annotations:     map[string]string{maintenanceOptIn: "true"},
		OwnerReferences: []metav1.OwnerReference{{Kind: "ReplicaSet", Controller: &owner}}},
		Spec: corev1.PodSpec{NodeName: node.Name}}
	blocked := pod.DeepCopy()
	blocked.Name, blocked.UID = "blocked", "blocked-uid"
	blocked.Annotations = nil
	base := fake.NewClientBuilder().WithScheme(newGpuNodeTestScheme()).WithObjects(hc, node, pod, blocked).Build()
	pdb := &pdbClient{Client: base}
	r := &GryviaHealthCheckReconciler{Client: pdb, APIReader: maintenanceReadFake{Reader: base},
		EnableRemediation: true, Now: func() time.Time { return now }}
	if err := r.reconcileMaintenance(ctx, hc, []corev1.Node{*node}, nil, now); err == nil || pdb.attempts != 0 {
		t.Fatal("partial eviction or missing opt-in gate")
	}
	if err := base.Delete(ctx, blocked); err != nil {
		t.Fatal(err)
	}
	if err := r.reconcileMaintenance(ctx, hc, []corev1.Node{*node}, nil, now); err != nil {
		t.Fatal(err)
	}
	if pdb.attempts != 0 {
		t.Fatal("evicted on the cordon reconciliation")
	}
	if err := base.Get(ctx, client.ObjectKeyFromObject(node), node); err != nil || !node.Spec.Unschedulable ||
		node.Annotations[maintenanceOwner] != string(hc.UID) {
		t.Fatal("maintenance cordon not owned")
	}
	if err := r.reconcileMaintenance(ctx, hc, []corev1.Node{*node}, nil, now); err == nil || pdb.attempts != 1 {
		t.Fatal("PDB denial not respected")
	}
	if err := base.Get(ctx, types.NamespacedName{Namespace: pod.Namespace, Name: pod.Name}, pod); err != nil {
		t.Fatal("pod was force-deleted")
	}
	if err := r.quarantine(ctx, hc, node.Name); err == nil {
		t.Fatal("legacy remediation adopted maintenance-owned node")
	}
}

func TestMaintenanceGPUCheckpointApproval(t *testing.T) {
	hc, _, p, now := maintenanceFixture(t)
	_ = hc
	p.Checkpoints = []maintenanceCheckpoint{{JobUID: "ai-uid", Step: 8, SHA256: strings.Repeat("a", 64),
		VerifiedAt: now.Add(-time.Second), Destination: maintenanceNode{Name: "target", UID: "target-uid"}}}
	p.MaxLostSteps = 2
	controller := true
	batchJob := &batchv1.Job{ObjectMeta: metav1.ObjectMeta{Name: "job", Namespace: "ns", UID: "batch-uid",
		OwnerReferences: []metav1.OwnerReference{{APIVersion: "gryvia.io/v1alpha1", Kind: "GryviaAIJob", Name: "ai", UID: "ai-uid", Controller: &controller}}}}
	pod := &corev1.Pod{ObjectMeta: metav1.ObjectMeta{Name: "pod", Namespace: "ns", UID: "pod",
		OwnerReferences: []metav1.OwnerReference{{APIVersion: "batch/v1", Kind: "Job", Name: "job", UID: "batch-uid", Controller: &controller}}}}
	ai := &unstructured.Unstructured{Object: map[string]any{
		"apiVersion": "gryvia.io/v1alpha1", "kind": "GryviaAIJob",
		"metadata": map[string]any{"name": "ai", "namespace": "ns", "uid": "ai-uid", "annotations": map[string]any{maintenanceOptIn: "true"}},
		"spec":     map[string]any{"storage": "shared"},
		"status": map[string]any{"checkpoint": map[string]any{"guard": "guard", "lastCommittedStep": int64(8),
			"currentStep": int64(10), "lastCommittedAt": now.Add(-time.Minute).Format(time.RFC3339)}},
	}}
	scheme := newGpuNodeTestScheme()
	if err := batchv1.AddToScheme(scheme); err != nil {
		t.Fatal(err)
	}
	base := fake.NewClientBuilder().WithScheme(scheme).WithObjects(batchJob).Build()
	r := &GryviaHealthCheckReconciler{Client: base, APIReader: maintenanceReadFake{Reader: base, aiJob: ai}}
	if _, err := r.checkpointApproval(context.Background(), pod, p, now); err != nil {
		t.Fatal(err)
	}
	p.Checkpoints[0].Step = 7
	if _, err := r.checkpointApproval(context.Background(), pod, p, now); err == nil {
		t.Fatal("mismatched checkpoint accepted")
	}
	p.Checkpoints[0].Step = 8
	if _, err := r.checkpointApproval(context.Background(), pod, p, now.Add(time.Hour)); err == nil {
		t.Fatal("stale checkpoint accepted")
	}
}

func TestMaintenanceGPUAccounting(t *testing.T) {
	pod := &corev1.Pod{Spec: corev1.PodSpec{Containers: []corev1.Container{{Resources: corev1.ResourceRequirements{
		Limits: corev1.ResourceList{"nvidia.com/gpu": resource.MustParse("2")},
	}}}, InitContainers: []corev1.Container{{Resources: corev1.ResourceRequirements{
		Requests: corev1.ResourceList{"nvidia.com/gpu": resource.MustParse("1")},
	}}}}}
	if got := maintenanceGPU(pod)["nvidia.com/gpu"]; got != 3 {
		t.Fatalf("conservative GPU usage=%d", got)
	}
}
