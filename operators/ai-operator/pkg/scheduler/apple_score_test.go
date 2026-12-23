// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"testing"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestFilterByMemoryType(t *testing.T) {
	nodes := []corev1.Node{
		{ObjectMeta: metav1.ObjectMeta{Name: "gpu-1", Labels: map[string]string{"gryvia.io/memory-type": "nvidia"}}},
		{ObjectMeta: metav1.ObjectMeta{Name: "mac-1", Labels: map[string]string{"gryvia.io/memory-type": "unified"}}},
		{ObjectMeta: metav1.ObjectMeta{Name: "gpu-2"}}, // defaults to nvidia
	}
	job := &gryviav1.GryviaAIJob{ObjectMeta: metav1.ObjectMeta{Annotations: map[string]string{}}}

	// no annotation → all nodes
	got := filterByMemoryType(nodes, job)
	if len(got) != 3 {
		t.Fatalf("expected 3, got %d", len(got))
	}

	// request unified
	job.Annotations[AnnotationMemoryType] = "unified"
	got = filterByMemoryType(nodes, job)
	if len(got) != 1 || got[0].Name != "mac-1" {
		t.Fatalf("expected only mac-1, got %v", got)
	}

	// request nvidia
	job.Annotations[AnnotationMemoryType] = "nvidia"
	got = filterByMemoryType(nodes, job)
	if len(got) != 2 {
		t.Fatalf("expected 2 nvidia nodes, got %d", len(got))
	}
}
