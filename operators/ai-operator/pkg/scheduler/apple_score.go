// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	corev1 "k8s.io/api/core/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// AnnotationMemoryType is an opt-in job annotation that requests a memory class.
// Values: "nvidia" (default, discrete GPU) or "unified" (Apple Silicon).
const AnnotationMemoryType = "gryvia.io/memory-type"

// filterByMemoryType returns only the nodes that match the requested memory type
// when the annotation is set. Empty annotation means no filtering (current behaviour).
func filterByMemoryType(nodes []corev1.Node, job *gryviav1.GryviaAIJob) []corev1.Node {
	want := job.Annotations[AnnotationMemoryType]
	if want == "" {
		return nodes
	}
	var out []corev1.Node
	for _, n := range nodes {
		got := n.Labels["gryvia.io/memory-type"]
		if got == "" {
			got = "nvidia" // default
		}
		if got == want {
			out = append(out, n)
		}
	}
	return out
}
