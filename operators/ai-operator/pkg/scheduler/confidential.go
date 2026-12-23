// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	corev1 "k8s.io/api/core/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// AnnotationRequireConfidential opts a job into requiring attested confidential GPUs.
const AnnotationRequireConfidential = "gryvia.io/require-confidential"

// LabelConfidential marks a node as having confidential computing enabled.
const LabelConfidential = "gryvia.io/confidential"

// filterConfidential returns only nodes that advertise confidential computing
// when the job requests it. Otherwise returns the original list.
func filterConfidential(nodes []corev1.Node, job *gryviav1.GryviaAIJob) []corev1.Node {
	if job.Annotations[AnnotationRequireConfidential] != "true" {
		return nodes
	}
	var out []corev1.Node
	for _, n := range nodes {
		if n.Labels[LabelConfidential] == "true" {
			out = append(out, n)
		}
	}
	return out
}
