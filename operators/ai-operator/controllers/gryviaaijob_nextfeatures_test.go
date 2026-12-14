// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"testing"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func TestApplyNextFeatureHints_NoPanic(t *testing.T) {
	r := &GryviaAIJobReconciler{}
	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "job"},
		Spec: gryviav1.GryviaAIJobSpec{
			Hybrid:    &gryviav1.HybridFleetConfig{AllowAppleSilicon: true, PreferredRuntime: "mlx"},
			Inference: &gryviav1.InferenceServingConfig{Engine: "vllm", ContinuousBatching: true},
			Carbon:    &gryviav1.CarbonAwareConfig{PreferLowCarbon: true},
			Isolation: &gryviav1.IsolationConfig{Level: "kata"},
			RightSize: &gryviav1.RightSizeConfig{EnableIdleReclaim: true},
		},
	}
	// Must not panic even if Log is nil (in real reconcile Log is set).
	defer func() {
		if rec := recover(); rec != nil {
			t.Fatalf("applyNextFeatureHints panicked: %v", rec)
		}
	}()
	r.applyNextFeatureHints(context.Background(), job)
}
