// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// applyNextFeatureHints records lightweight recommendations for the optional
// next-feature configs. Full scheduling logic is follow-on work; this only
// surfaces intent in logs so operators can see it.
func (r *GryviaAIJobReconciler) applyNextFeatureHints(ctx context.Context, job *gryviav1.GryviaAIJob) {
	if job.Spec.Hybrid != nil && job.Spec.Hybrid.AllowAppleSilicon {
		r.Log.Info("hybrid placement requested", "job", job.Name, "runtime", job.Spec.Hybrid.PreferredRuntime)
	}
	if job.Spec.Inference != nil && job.Spec.Inference.ContinuousBatching {
		r.Log.Info("continuous batching requested", "job", job.Name, "engine", job.Spec.Inference.Engine)
	}
	if job.Spec.Carbon != nil && job.Spec.Carbon.PreferLowCarbon {
		r.Log.Info("carbon-aware preference requested", "job", job.Name)
	}
	if job.Spec.Isolation != nil && job.Spec.Isolation.Level != "" {
		r.Log.Info("isolation level requested", "job", job.Name, "level", job.Spec.Isolation.Level)
	}
	if job.Spec.RightSize != nil && job.Spec.RightSize.EnableIdleReclaim {
		r.Log.Info("idle reclaim enabled", "job", job.Name)
	}
}
