// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func recoveryFixture(t *testing.T) (*gryviav1.GryviaFederation, *unstructured.Unstructured, verifiedRecovery, metav1.Time) {
	t.Helper()
	now := metav1.NewTime(time.Date(2027, 1, 1, 12, 0, 0, 0, time.UTC))
	incident := metav1.NewTime(now.Add(-time.Minute))
	f := federation(1, "30s")
	f.UID = "fed-uid"
	f.Status.ClusterStatus = []gryviav1.FederationClusterStatus{
		{Name: "w1", State: "unreachable", ConsecutiveFailures: 3, UnhealthySince: &incident},
		{Name: "w2", State: "healthy"},
	}
	w := kueueWl("train", "worker1", "QuotaReserved", "Admitted")
	w.SetUID("workload-uid")
	w.SetAnnotations(map[string]string{verifiedRecoveryOwner: string(f.UID)})
	_ = unstructured.SetNestedField(w.Object, "local", "spec", "queueName")
	p := verifiedRecovery{RPOSeconds: 60, RTOSeconds: 600, EvidenceMaxAgeSeconds: 300,
		Approvals: []recoveryApproval{{
			Namespace: w.GetNamespace(), Workload: w.GetName(), WorkloadUID: string(w.GetUID()),
			Source: "w1", Destination: "w2", IncidentAt: incident.Time, CheckpointAt: incident.Add(-20 * time.Second),
			FencedAt: incident.Add(10 * time.Second), ReplicaVerifiedAt: incident.Add(20 * time.Second), ApprovedAt: now.Add(-time.Second),
			ManifestSHA256: strings.Repeat("a", 64), FenceReference: "external-fence-incident-1", SourcePermanentlyFenced: true,
		}}}
	setRecoveryPolicy(t, f, p)
	return f, w, p, now
}

func setRecoveryPolicy(t *testing.T, f *gryviav1.GryviaFederation, p verifiedRecovery) {
	t.Helper()
	raw, err := json.Marshal(p)
	if err != nil {
		t.Fatal(err)
	}
	f.Annotations = map[string]string{verifiedRecoveryPolicy: string(raw)}
}

func TestVerifiedRecoveryPolicyAndRPO(t *testing.T) {
	f, _, p, now := recoveryFixture(t)
	if _, err := parseVerifiedRecovery(f); err != nil {
		t.Fatal(err)
	}
	if err := recoveryEvidence(p, p.Approvals[0], now.Time); err != nil {
		t.Fatal(err)
	}
	p.RPOSeconds = 10
	if err := recoveryEvidence(p, p.Approvals[0], now.Time); err == nil {
		t.Fatal("RPO violation accepted")
	}
	p.RPOSeconds = 60
	if err := recoveryEvidence(p, p.Approvals[0], now.Add(time.Hour)); err == nil {
		t.Fatal("expired approval accepted")
	}
	p.Approvals[0].SourcePermanentlyFenced = false
	setRecoveryPolicy(t, f, p)
	if _, err := parseVerifiedRecovery(f); err == nil {
		t.Fatal("unfenced source accepted")
	}
}

func recoveryObjectFixture(kind, ns, name string, spec map[string]interface{}) *unstructured.Unstructured {
	u := &unstructured.Unstructured{}
	u.SetGroupVersionKind(schema.GroupVersionKind{Group: "kueue.x-k8s.io", Version: "v1beta1", Kind: kind})
	u.SetNamespace(ns)
	u.SetName(name)
	u.Object["spec"] = spec
	return u
}

func TestVerifiedRecoveryTwoPhaseAndRouting(t *testing.T) {
	ctx := context.Background()
	f, wl, _, now := recoveryFixture(t)
	lq := recoveryObjectFixture("LocalQueue", wl.GetNamespace(), "local", map[string]interface{}{"clusterQueue": "cq"})
	cq := recoveryObjectFixture("ClusterQueue", "", "cq", map[string]interface{}{"admissionChecks": []interface{}{"check"}})
	check := recoveryObjectFixture("AdmissionCheck", "", "check", map[string]interface{}{
		"controllerName": "kueue.x-k8s.io/multikueue",
		"parameters":     map[string]interface{}{"apiGroup": "kueue.x-k8s.io", "kind": "MultiKueueConfig", "name": "cfg"},
	})
	cfg := recoveryObjectFixture("MultiKueueConfig", "", "cfg", map[string]interface{}{"clusters": []interface{}{"worker1", "w2"}})
	scheme := failoverScheme()
	for _, u := range []*unstructured.Unstructured{lq, cq, check, cfg} {
		scheme.AddKnownTypeWithName(u.GroupVersionKind(), &unstructured.Unstructured{})
	}
	c := fake.NewClientBuilder().WithScheme(scheme).WithObjects(f, wl, lq, cq, check, cfg).Build()
	r := &GryviaFederationReconciler{Client: c, APIReader: c, Failover: true, Now: func() time.Time { return now.Time }}
	if _, err := r.reconcileVerifiedRecovery(ctx, f, now); err == nil {
		t.Fatal("source still eligible in dispatch config")
	}
	get := func() *unstructured.Unstructured {
		t.Helper()
		u := &unstructured.Unstructured{}
		u.SetGroupVersionKind(kueueWorkloadGVK)
		if err := c.Get(ctx, client.ObjectKeyFromObject(wl), u); err != nil {
			t.Fatal(err)
		}
		return u
	}
	if !workloadActive(get()) {
		t.Fatal("unsafe config deactivated workload")
	}
	_ = unstructured.SetNestedStringSlice(cfg.Object, []string{"w2"}, "spec", "clusters")
	if err := c.Update(ctx, cfg); err != nil {
		t.Fatal(err)
	}
	if _, err := r.reconcileVerifiedRecovery(ctx, f, now); err != nil {
		t.Fatal(err)
	}
	inactive := get()
	if workloadActive(inactive) || inactive.GetAnnotations()[verifiedRecoveryProof] == "" {
		t.Fatal("missing durable proof")
	}
	if _, err := r.reconcileVerifiedRecovery(ctx, f, now); err != nil {
		t.Fatal(err)
	}
	if workloadActive(get()) {
		t.Fatal("reactivated before quota released")
	}
	inactive = get()
	_ = unstructured.SetNestedSlice(inactive.Object, []interface{}{map[string]interface{}{"type": "Evicted", "status": "True"}}, "status", "conditions")
	unstructured.RemoveNestedField(inactive.Object, "status", "clusterName")
	if err := c.Update(ctx, inactive); err != nil {
		t.Fatal(err)
	}
	if _, err := r.reconcileVerifiedRecovery(ctx, f, now); err != nil {
		t.Fatal(err)
	}
	active := get()
	if !workloadActive(active) || active.GetAnnotations()[AnnotationFailedOverFrom] != "w1" ||
		active.GetAnnotations()[verifiedRecoveryManifest] == "" {
		t.Fatal("approved workload not requeued")
	}
}

func TestVerifiedWorkloadNeverFallsBackToLegacyLease(t *testing.T) {
	f, w, _, now := recoveryFixture(t)
	delete(f.Annotations, verifiedRecoveryPolicy)
	c := fake.NewClientBuilder().WithScheme(failoverScheme()).WithObjects(f, w).Build()
	r := &GryviaFederationReconciler{Client: c, Failover: true}
	if _, err := r.reconcileFailover(context.Background(), f, now); err != nil {
		t.Fatal(err)
	}
	got := &unstructured.Unstructured{}
	got.SetGroupVersionKind(kueueWorkloadGVK)
	if err := c.Get(context.Background(), client.ObjectKeyFromObject(w), got); err != nil {
		t.Fatal(err)
	}
	if !workloadActive(got) {
		t.Fatal("guarded workload fell back to assumed lease fence")
	}
}
