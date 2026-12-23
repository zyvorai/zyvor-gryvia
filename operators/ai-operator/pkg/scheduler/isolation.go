// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	corev1 "k8s.io/api/core/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// AnnotationIsolation requests a stronger isolation class for the job.
// Values: "kata", "gvisor", "nvidia-cc", or empty (no preference).
const AnnotationIsolation = "gryvia.io/isolation"

// LabelIsolation advertises the isolation technology available on a node.
const LabelIsolation = "gryvia.io/isolation"

// filterIsolation keeps only nodes that advertise the requested isolation
// class when the job annotation is set. Empty annotation returns the original list.
func filterIsolation(nodes []corev1.Node, job *gryviav1.GryviaAIJob) []corev1.Node {
	want := job.Annotations[AnnotationIsolation]
	if want == "" {
		return nodes
	}
	var out []corev1.Node
	for _, n := range nodes {
		if n.Labels[LabelIsolation] == want {
			out = append(out, n)
		}
	}
	return out
}
