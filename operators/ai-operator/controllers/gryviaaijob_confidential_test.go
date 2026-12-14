// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"testing"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestCheckConfidentialRequirement_NoRequirement(t *testing.T) {
	scheme := gryviav1.SchemeBuilder.Build()
	cl := fake.NewClientBuilder().WithScheme(scheme).Build()
	r := &GryviaAIJobReconciler{Client: cl}

	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "job", Namespace: "ns"},
		Spec:       gryviav1.GryviaAIJobSpec{},
	}

	allowed, msg := r.checkConfidentialRequirement(context.Background(), job)
	if !allowed || msg != "" {
		t.Fatalf("expected allow with empty msg, got allowed=%v msg=%q", allowed, msg)
	}
}

func TestCheckConfidentialRequirement_NoCCNode(t *testing.T) {
	scheme := gryviav1.SchemeBuilder.Build()
	cl := fake.NewClientBuilder().WithScheme(scheme).Build()
	r := &GryviaAIJobReconciler{Client: cl}

	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "job", Namespace: "ns"},
		Spec: gryviav1.GryviaAIJobSpec{
			Security: &gryviav1.SecurityConfig{RequireConfidential: true},
		},
	}

	allowed, msg := r.checkConfidentialRequirement(context.Background(), job)
	if allowed {
		t.Fatal("expected reject when no CC node exists")
	}
	if msg == "" {
		t.Fatal("expected a rejection message")
	}
}

func TestCheckConfidentialRequirement_WithCCNode(t *testing.T) {
	scheme := gryviav1.SchemeBuilder.Build()
	node := &gryviav1.GryviaGpuNode{
		ObjectMeta: metav1.ObjectMeta{Name: "node1"},
		Spec: gryviav1.GryviaGpuNodeSpec{
			NodeName:              "node1",
			GpuType:               "H100",
			GpuCount:              8,
			ConfidentialComputing: true,
		},
	}
	cl := fake.NewClientBuilder().WithScheme(scheme).WithObjects(node).Build()
	r := &GryviaAIJobReconciler{Client: cl}

	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "job", Namespace: "ns"},
		Spec: gryviav1.GryviaAIJobSpec{
			Security: &gryviav1.SecurityConfig{RequireConfidential: true},
		},
	}

	allowed, msg := r.checkConfidentialRequirement(context.Background(), job)
	if !allowed {
		t.Fatalf("expected allow when CC node exists, got msg=%q", msg)
	}
}

// Note: these tests use a simplified scheme. In the real operator test suite
// use the same scheme as the controller-runtime envtest / manager.
var _ client.Client
