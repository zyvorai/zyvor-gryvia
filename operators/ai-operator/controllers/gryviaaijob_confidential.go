// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"time"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// checkConfidentialRequirement verifies that a job requesting confidential GPUs
// has at least one GryviaGpuNode reporting ConfidentialComputing.
// This is a first control-plane hook; full quote verification is future work.
// Returns (allowed, message).
func (r *GryviaAIJobReconciler) checkConfidentialRequirement(ctx context.Context, job *gryviav1.GryviaAIJob) (bool, string) {
	if job.Spec.Security == nil || !job.Spec.Security.RequireConfidential {
		return true, ""
	}

	var nodes gryviav1.GryviaGpuNodeList
	if err := r.Client.List(ctx, &nodes); err != nil {
		return true, fmt.Sprintf("could not list GPU nodes to verify confidential computing: %v (failing open)", err)
	}

	for i := range nodes.Items {
		n := &nodes.Items[i]
		if n.Spec.ConfidentialComputing || n.Status.ConfidentialComputing {
			return true, "confidential computing capable node found"
		}
	}

	return false, "no GryviaGpuNode reports confidential computing support; job requires it"
}

// recordAttestation sets the attestation status on the job when a confidential check was performed.
func (r *GryviaAIJobReconciler) recordAttestation(ctx context.Context, job *gryviav1.GryviaAIJob, verified bool, msg string) error {
	base := job.DeepCopy()
	now := metav1.NewTime(time.Now())
	job.Status.Attestation = &gryviav1.AttestationStatus{
		Verified:  verified,
		Message:   msg,
		CheckedAt: &now,
	}
	return r.Status().Patch(ctx, job, client.MergeFrom(base))
}
