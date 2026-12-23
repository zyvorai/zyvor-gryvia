// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	corev1 "k8s.io/api/core/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// AnnotationCarbonAware opts a job into carbon-aware scoring.
const AnnotationCarbonAware = "gryvia.io/carbon-aware"

// LabelCarbonIntensity is the node label holding gCO2eq/kWh (integer).
const LabelCarbonIntensity = "gryvia.io/carbon-intensity"

// carbonBonus returns a small positive score for lower carbon intensity.
// Nodes without the label get 0. Lower intensity → higher bonus (capped).
func carbonBonus(node corev1.Node) int {
	s, ok := node.Labels[LabelCarbonIntensity]
	if !ok || s == "" {
		return 0
	}
	var v int
	for _, c := range s {
		if c < '0' || c > '9' {
			return 0
		}
		v = v*10 + int(c-'0')
	}
	// 400 gCO2eq/kWh → 0, 0 → 40. Cap at 40.
	bonus := 40 - v/10
	if bonus < 0 {
		return 0
	}
	if bonus > 40 {
		return 40
	}
	return bonus
}

// applyCarbonAware adds the carbon bonus when the job requests it.
func applyCarbonAware(score int, node corev1.Node, job *gryviav1.GryviaAIJob) int {
	if job.Annotations[AnnotationCarbonAware] != "true" {
		return score
	}
	return score + carbonBonus(node)
}
