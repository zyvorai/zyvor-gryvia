// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"testing"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestFilterConfidential(t *testing.T) {
	nodes := []corev1.Node{
		{ObjectMeta: metav1.ObjectMeta{Name: "cc-1", Labels: map[string]string{LabelConfidential: "true"}}},
		{ObjectMeta: metav1.ObjectMeta{Name: "plain"}},
	}
	job := &gryviav1.GryviaAIJob{ObjectMeta: metav1.ObjectMeta{Annotations: map[string]string{}}}

	if got := filterConfidential(nodes, job); len(got) != 2 {
		t.Fatalf("no annotation should return all, got %d", len(got))
	}
	job.Annotations[AnnotationRequireConfidential] = "true"
	got := filterConfidential(nodes, job)
	if len(got) != 1 || got[0].Name != "cc-1" {
		t.Fatalf("expected only cc-1, got %v", got)
	}
}
