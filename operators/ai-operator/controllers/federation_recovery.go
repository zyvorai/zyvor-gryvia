// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"regexp"
	"strings"
	"time"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

const (
	verifiedRecoveryPolicy   = "gryvia.io/verified-recovery-policy"
	verifiedRecoveryOwner    = "gryvia.io/verified-recovery-federation"
	verifiedRecoveryProof    = "gryvia.io/verified-recovery-proof"
	verifiedRecoveryManifest = "gryvia.io/verified-recovery-manifest"
)

type recoveryApproval struct {
	Namespace               string    `json:"namespace"`
	Workload                string    `json:"workload"`
	WorkloadUID             string    `json:"workloadUID"`
	Source                  string    `json:"source"`
	Destination             string    `json:"destination"`
	IncidentAt              time.Time `json:"incidentAt"`
	CheckpointAt            time.Time `json:"checkpointAt"`
	FencedAt                time.Time `json:"fencedAt"`
	ReplicaVerifiedAt       time.Time `json:"replicaVerifiedAt"`
	ApprovedAt              time.Time `json:"approvedAt"`
	ManifestSHA256          string    `json:"manifestSHA256"`
	FenceReference          string    `json:"fenceReference"`
	SourcePermanentlyFenced bool      `json:"sourcePermanentlyFenced"`
}

type verifiedRecovery struct {
	RPOSeconds            int64              `json:"rpoSeconds"`
	RTOSeconds            int64              `json:"rtoSeconds"`
	EvidenceMaxAgeSeconds int64              `json:"evidenceMaxAgeSeconds"`
	Approvals             []recoveryApproval `json:"approvals"`
}

var recoverySHA = regexp.MustCompile("^[0-9a-f]{64}$")

func parseVerifiedRecovery(fed *gryviav1.GryviaFederation) (verifiedRecovery, error) {
	var p verifiedRecovery
	raw := fed.Annotations[verifiedRecoveryPolicy]
	if len(raw) == 0 || len(raw) > 32768 || fed.UID == "" {
		return p, fmt.Errorf("verified recovery requires a persisted federation and bounded policy")
	}
	d := json.NewDecoder(strings.NewReader(raw))
	d.DisallowUnknownFields()
	if err := d.Decode(&p); err != nil {
		return p, err
	}
	if err := d.Decode(new(any)); err != io.EOF {
		return p, fmt.Errorf("trailing recovery policy data")
	}
	if p.RPOSeconds < 0 || p.RPOSeconds > 86400*30 || p.RTOSeconds < 1 || p.RTOSeconds > 86400*30 ||
		p.EvidenceMaxAgeSeconds < 30 || p.EvidenceMaxAgeSeconds > 3600 || len(p.Approvals) > 16 {
		return p, fmt.Errorf("invalid recovery objectives or approval count")
	}
	seen := map[string]bool{}
	for _, a := range p.Approvals {
		if a.Namespace == "" || a.Workload == "" || a.WorkloadUID == "" || seen[a.WorkloadUID] ||
			a.Source == "" || a.Destination == "" || a.Source == a.Destination ||
			!recoverySHA.MatchString(a.ManifestSHA256) || a.FenceReference == "" || len(a.FenceReference) > 256 ||
			!a.SourcePermanentlyFenced || a.IncidentAt.IsZero() || a.CheckpointAt.IsZero() ||
			a.FencedAt.IsZero() || a.ReplicaVerifiedAt.IsZero() || a.ApprovedAt.IsZero() {
			return p, fmt.Errorf("invalid or duplicate recovery approval")
		}
		seen[a.WorkloadUID] = true
	}
	return p, nil
}

func recoveryProof(a recoveryApproval) string {
	raw, _ := json.Marshal(a)
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

func recoveryEvidence(p verifiedRecovery, a recoveryApproval, now time.Time) error {
	if a.CheckpointAt.After(a.IncidentAt) || a.IncidentAt.After(a.FencedAt) ||
		a.FencedAt.After(a.ReplicaVerifiedAt) || a.ReplicaVerifiedAt.After(a.ApprovedAt) ||
		a.ApprovedAt.After(now) || now.Sub(a.ApprovedAt) > time.Duration(p.EvidenceMaxAgeSeconds)*time.Second {
		return fmt.Errorf("recovery evidence expired or timestamps inconsistent")
	}
	if a.IncidentAt.Sub(a.CheckpointAt) > time.Duration(p.RPOSeconds)*time.Second {
		return fmt.Errorf("checkpoint exceeds recovery point objective")
	}
	return nil
}

func (r *GryviaFederationReconciler) recoveryReader() client.Reader {
	if r.APIReader != nil {
		return r.APIReader
	}
	return r.Client
}

func (r *GryviaFederationReconciler) recoveryObject(ctx context.Context, kind, namespace, name string) (*unstructured.Unstructured, error) {
	u := &unstructured.Unstructured{}
	u.SetGroupVersionKind(schema.GroupVersionKind{Group: "kueue.x-k8s.io", Version: "v1beta1", Kind: kind})
	if err := r.recoveryReader().Get(ctx, types.NamespacedName{Namespace: namespace, Name: name}, u); err != nil {
		return nil, err
	}
	return u, nil
}

// Verify the actual LocalQueue -> ClusterQueue -> AdmissionCheck -> MultiKueueConfig
// chain, rather than assuming a healthy member is an allowed destination.
// Only simple dedicated queues with one MultiKueue check and one target are
// supported; other check strategies fail closed.
func (r *GryviaFederationReconciler) recoveryDispatch(ctx context.Context, wl *unstructured.Unstructured, target string) (string, error) {
	queueName, _, _ := unstructured.NestedString(wl.Object, "spec", "queueName")
	if queueName == "" {
		return "", fmt.Errorf("workload lacks LocalQueue")
	}
	lq, err := r.recoveryObject(ctx, "LocalQueue", wl.GetNamespace(), queueName)
	if err != nil {
		return "", err
	}
	cqName, _, _ := unstructured.NestedString(lq.Object, "spec", "clusterQueue")
	if cqName == "" {
		return "", fmt.Errorf("LocalQueue has no ClusterQueue")
	}
	cq, err := r.recoveryObject(ctx, "ClusterQueue", "", cqName)
	if err != nil {
		return "", err
	}
	checks, _, err := unstructured.NestedStringSlice(cq.Object, "spec", "admissionChecks")
	_, strategy, strategyErr := unstructured.NestedFieldNoCopy(cq.Object, "spec", "admissionChecksStrategy")
	if err != nil || strategyErr != nil || strategy || len(checks) != 1 {
		return "", fmt.Errorf("recovery requires one dedicated MultiKueue admission check")
	}
	check, err := r.recoveryObject(ctx, "AdmissionCheck", "", checks[0])
	if err != nil {
		return "", err
	}
	controller, _, _ := unstructured.NestedString(check.Object, "spec", "controllerName")
	group, _, _ := unstructured.NestedString(check.Object, "spec", "parameters", "apiGroup")
	kind, _, _ := unstructured.NestedString(check.Object, "spec", "parameters", "kind")
	config, _, _ := unstructured.NestedString(check.Object, "spec", "parameters", "name")
	if controller != "kueue.x-k8s.io/multikueue" || group != "kueue.x-k8s.io" || kind != "MultiKueueConfig" || config == "" {
		return "", fmt.Errorf("admission check does not reference MultiKueueConfig")
	}
	cfg, err := r.recoveryObject(ctx, "MultiKueueConfig", "", config)
	if err != nil {
		return "", err
	}
	clusters, _, err := unstructured.NestedStringSlice(cfg.Object, "spec", "clusters")
	if err != nil || len(clusters) != 1 || clusters[0] != target {
		return "", fmt.Errorf("dedicated MultiKueueConfig must contain only approved destination")
	}
	return checks[0], nil
}

func recoveryAssigned(wl *unstructured.Unstructured, check, source string) bool {
	if name, _, _ := unstructured.NestedString(wl.Object, "status", "clusterName"); name != "" {
		return name == source
	}
	checks, _, _ := unstructured.NestedSlice(wl.Object, "status", "admissionChecks")
	for _, entry := range checks {
		if m, ok := entry.(map[string]interface{}); ok && m["name"] == check {
			if msg, ok := m["message"].(string); ok && strings.Contains(msg, `reservation on "`+source+`"`) {
				return true
			}
		}
	}
	return false
}

func (r *GryviaFederationReconciler) recoveryPatch(ctx context.Context, fed *gryviav1.GryviaFederation,
	wl *unstructured.Unstructured, a recoveryApproval, p verifiedRecovery, target string, active bool) error {
	// Direct reads prevent stale cached authorization and workload mutations.
	freshFed := &gryviav1.GryviaFederation{}
	if err := r.recoveryReader().Get(ctx, client.ObjectKeyFromObject(fed), freshFed); err != nil {
		return err
	}
	if freshFed.UID != fed.UID || freshFed.Generation != fed.Generation ||
		freshFed.Annotations[verifiedRecoveryPolicy] != fed.Annotations[verifiedRecoveryPolicy] ||
		freshFed.DeletionTimestamp != nil {
		return fmt.Errorf("recovery authorization changed")
	}
	if err := recoveryEvidence(p, a, r.now()); err != nil {
		return err
	}
	fresh, err := r.recoveryObject(ctx, "Workload", wl.GetNamespace(), wl.GetName())
	if err != nil {
		return err
	}
	if fresh.GetUID() != wl.GetUID() || fresh.GetResourceVersion() != wl.GetResourceVersion() ||
		fresh.GetAnnotations()[verifiedRecoveryOwner] != string(fed.UID) || workloadActive(fresh) == active {
		return fmt.Errorf("workload changed during recovery preflight")
	}
	if _, err := r.recoveryDispatch(ctx, fresh, target); err != nil {
		return err
	}
	base := fresh.DeepCopy()
	_ = unstructured.SetNestedField(fresh.Object, active, "spec", "active")
	ann := fresh.GetAnnotations()
	if active {
		delete(ann, AnnotationFailoverFrom)
		ann[AnnotationFailedOverFrom] = a.Source
		// Retain proof and owner to prevent a later legacy replay.
	} else {
		ann[AnnotationFailoverFrom] = a.Source
		ann[verifiedRecoveryProof] = recoveryProof(a)
		ann[verifiedRecoveryManifest] = a.ManifestSHA256
	}
	fresh.SetAnnotations(ann)
	return r.Patch(ctx, fresh, client.MergeFromWithOptions(base, client.MergeFromWithOptimisticLock{}))
}

// Explicitly verified failover never uses lease timeout or remote deletion as
// fencing evidence. It requires an independent operator attestation of source
// fencing and a verified replica, then delegates actual dispatch to Kueue.
func (r *GryviaFederationReconciler) reconcileVerifiedRecovery(ctx context.Context, fed *gryviav1.GryviaFederation,
	now metav1.Time) (time.Duration, error) {
	p, err := parseVerifiedRecovery(fed)
	if err != nil {
		return 0, err
	}
	clusters := map[string]gryviav1.FederationCluster{}
	statuses := map[string]gryviav1.FederationClusterStatus{}
	seen := map[string]bool{}
	for _, c := range fed.Spec.Clusters {
		if _, ok := clusters[c.Name]; ok || seen[multiKueueName(c)] {
			return 0, fmt.Errorf("ambiguous federation cluster membership")
		}
		clusters[c.Name] = c
		seen[multiKueueName(c)] = true
	}
	for _, s := range fed.Status.ClusterStatus {
		statuses[s.Name] = s
	}
	completed := false
	for _, a := range p.Approvals {
		source, sourceOK := clusters[a.Source]
		dest, destOK := clusters[a.Destination]
		ss, ds := statuses[a.Source], statuses[a.Destination]
		if !sourceOK || !destOK || !source.Enabled || !dest.Enabled || ss.State == "healthy" ||
			ss.ConsecutiveFailures < failureThreshold(fed.Spec.Failover) || ss.UnhealthySince == nil ||
			!ss.UnhealthySince.Time.Equal(a.IncidentAt) || ds.State != "healthy" {
			continue
		}
		wl, err := r.recoveryObject(ctx, "Workload", a.Namespace, a.Workload)
		if err != nil {
			return 0, err
		}
		ann := wl.GetAnnotations()
		if string(wl.GetUID()) != a.WorkloadUID || ann[verifiedRecoveryOwner] != string(fed.UID) ||
			wl.GetDeletionTimestamp() != nil || workloadCondition(wl, "Finished") {
			return 0, fmt.Errorf("workload UID, ownership or state incompatible with approval")
		}
		// Completed approval remains inert. A new incident needs a separate
		// approval and new workload identity; automatic failback is absent.
		if workloadActive(wl) && ann[verifiedRecoveryProof] != "" {
			completed = true
			continue
		}
		if err := recoveryEvidence(p, a, now.Time); err != nil {
			return 0, err
		}
		check, err := r.recoveryDispatch(ctx, wl, multiKueueName(dest))
		if err != nil {
			return 0, err
		}
		if workloadActive(wl) {
			if ann[AnnotationFailoverFrom] != "" || !recoveryAssigned(wl, check, multiKueueName(source)) {
				return 0, fmt.Errorf("workload no longer assigned to approved failed member")
			}
			if err := r.recoveryPatch(ctx, fed, wl, a, p, multiKueueName(dest), false); err != nil {
				return 0, err
			}
			fed.Status.Failovers = append(fed.Status.Failovers, gryviav1.FederationFailoverRecord{
				Cluster: a.Source, Namespace: a.Namespace, Workload: a.Workload, FenceMethod: "VerifiedApproval", EvictedAt: now,
			})
			if n := len(fed.Status.Failovers); n > maxFailoverRecords {
				fed.Status.Failovers = fed.Status.Failovers[n-maxFailoverRecords:]
			}
			r.event(fed, "Warning", "VerifiedFailoverEvicted", fmt.Sprintf("%s/%s: approved checkpoint recovery", a.Namespace, a.Workload))
			r.updateFederationCondition(fed, "VerifiedRecovery", metav1.ConditionFalse, "EvictionRequested", "Waiting for Kueue quota release")
			return 5 * time.Second, nil
		}
		if ann[AnnotationFailoverFrom] != a.Source || ann[verifiedRecoveryProof] != recoveryProof(a) ||
			ann[verifiedRecoveryManifest] != a.ManifestSHA256 {
			return 0, fmt.Errorf("inactive workload lacks matching durable recovery proof")
		}
		// Require explicit Evicted AND quota released; old admission on the
		// source must not be present before redispatch.
		admission, _, admissionErr := unstructured.NestedFieldNoCopy(wl.Object, "status", "admission")
		clusterName, _, clusterErr := unstructured.NestedString(wl.Object, "status", "clusterName")
		if admissionErr != nil || clusterErr != nil || admission != nil || clusterName != "" ||
			!workloadCondition(wl, "Evicted") || workloadCondition(wl, "QuotaReserved") ||
			recoveryAssigned(wl, check, multiKueueName(source)) {
			r.updateFederationCondition(fed, "VerifiedRecovery", metav1.ConditionFalse, "AwaitingQuotaRelease", "Waiting for Kueue to release old admission")
			return 5 * time.Second, nil
		}
		if err := r.recoveryPatch(ctx, fed, wl, a, p, multiKueueName(dest), true); err != nil {
			return 0, err
		}
		markRequeued(fed, wl, now)
		reason := "Requeued"
		if now.Sub(a.IncidentAt) > time.Duration(p.RTOSeconds)*time.Second {
			reason = "RequeuedAfterRTO"
		}
		r.updateFederationCondition(fed, "VerifiedRecovery", metav1.ConditionTrue, reason,
			fmt.Sprintf("Workload requeued after %s; actual restoration is not yet verified", now.Sub(a.IncidentAt).Round(time.Second)))
		r.event(fed, "Normal", "VerifiedFailoverRequeued", fmt.Sprintf("%s/%s", a.Namespace, a.Workload))
		return 5 * time.Second, nil
	}
	if !completed {
		r.updateFederationCondition(fed, "VerifiedRecovery", metav1.ConditionFalse, "AwaitingEvidence", "No applicable fresh recovery approval")
	}
	return 0, nil
}
