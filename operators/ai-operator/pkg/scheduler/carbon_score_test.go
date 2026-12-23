// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"testing"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestCarbonBonus(t *testing.T) {
	n := corev1.Node{ObjectMeta: metav1.ObjectMeta{Labels: map[string]string{LabelCarbonIntensity: "100"}}}
	if got := carbonBonus(n); got != 30 {
		t.Fatalf("expected 30, got %d", got)
	}
	n.Labels[LabelCarbonIntensity] = "500"
	if got := carbonBonus(n); got != 0 {
		t.Fatalf("expected 0 for high intensity, got %d", got)
	}
	n.Labels = nil
	if got := carbonBonus(n); got != 0 {
		t.Fatalf("expected 0 for missing label, got %d", got)
	}
}

func TestApplyCarbonAware(t *testing.T) {
	node := corev1.Node{ObjectMeta: metav1.ObjectMeta{Labels: map[string]string{LabelCarbonIntensity: "50"}}}
	job := &gryviav1.GryviaAIJob{ObjectMeta: metav1.ObjectMeta{Annotations: map[string]string{}}}
	if got := applyCarbonAware(10, node, job); got != 10 {
		t.Fatalf("no annotation should leave score unchanged, got %d", got)
	}
	job.Annotations[AnnotationCarbonAware] = "true"
	if got := applyCarbonAware(10, node, job); got <= 10 {
		t.Fatalf("expected bonus, got %d", got)
	}
}
