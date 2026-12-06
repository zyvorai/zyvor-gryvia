// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"strings"
	"testing"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	gryviav1 "github.com/zyvorai/gryvia/operators/gpu-operator/api/v1"
)

func spatialPolicy(replicas int) *gryviav1.GryviaGPUSharingPolicy {
	p := &gryviav1.GryviaGPUSharingPolicy{ObjectMeta: metav1.ObjectMeta{Name: "mps"}}
	p.Spec.Strategy = "spatial"
	p.Spec.Spatial = &gryviav1.GPUSpatialConfig{Enabled: true, ReplicasPerGPU: replicas}
	return p
}

func runSpatial(t *testing.T, configured bool, policy *gryviav1.GryviaGPUSharingPolicy, objs ...client.Object) (client.Client, *gryviav1.GryviaGPUSharingPolicy) {
	t.Helper()
	scheme := newGpuNodeTestScheme()
	c := fake.NewClientBuilder().WithScheme(scheme).WithObjects(append(objs, policy)...).
		WithStatusSubresource(&gryviav1.GryviaGPUSharingPolicy{}).Build()
	r := &GryviaGPUSharingPolicyReconciler{Client: c, Scheme: scheme, Log: ctrl.Log.WithName("test")}
	if configured {
		r.DevicePluginConfigName, r.DevicePluginConfigNamespace = "plugin-cfg", "gpu"
	}
	return c, reconcileWith(t, r, c, policy.Name)
}

func TestSpatialSharingWritesMPSConfigAndSkipsMIGNodes(t *testing.T) {
	c, got := runSpatial(t, true, spatialPolicy(6),
		sharingGpuNode("gpu-1", "node-1", "A100", 2), sharingGpuNode("gpu-2", "node-2", "A100", 2),
		&corev1.Node{ObjectMeta: metav1.ObjectMeta{Name: "node-1", Labels: map[string]string{"nvidia.com/mig.config": "all-disabled"}}},
		&corev1.Node{ObjectMeta: metav1.ObjectMeta{Name: "node-2", Labels: map[string]string{"nvidia.com/mig.config": "all-1g.10gb"}}})

	cm := &corev1.ConfigMap{}
	if err := c.Get(context.Background(), types.NamespacedName{Namespace: "gpu", Name: "plugin-cfg"}, cm); err != nil {
		t.Fatal(err)
	}
	want := "version: v1\nflags:\n  migStrategy: none\nsharing:\n  mps:\n    renameByDefault: false\n    resources:\n" +
		"      - name: nvidia.com/gpu\n        replicas: 6\n"
	if cm.Data["gryvia-mps-6"] != want {
		t.Errorf("config = %q", cm.Data["gryvia-mps-6"])
	}
	l := nodeLabels(t, c, "node-1")
	wantLabel(t, l, "nvidia.com/device-plugin.config", "gryvia-mps-6")
	wantLabel(t, l, "gryvia.io/gpu-sharing", "spatial")
	wantLabel(t, l, "gryvia.io/max-pods-per-gpu", "6")
	if _, ok := nodeLabels(t, c, "node-2")["nvidia.com/device-plugin.config"]; ok {
		t.Error("the MIG node was labelled")
	}
	cond := readyCondition(t, got)
	if cond.Status != metav1.ConditionFalse || cond.Reason != "MIGEnabled" || !strings.Contains(cond.Message, "node-2") {
		t.Errorf("Ready = %s/%s (%s)", cond.Status, cond.Reason, cond.Message)
	}
	if got.Status.EffectiveGPUs != 24 {
		t.Errorf("effective GPUs = %d", got.Status.EffectiveGPUs)
	}
}

func TestSpatialSharingReadyAndRequiresTheConfigMap(t *testing.T) {
	node := func() []client.Object {
		return []client.Object{sharingGpuNode("gpu-1", "node-1", "A100", 1), &corev1.Node{ObjectMeta: metav1.ObjectMeta{Name: "node-1"}}}
	}
	_, got := runSpatial(t, true, spatialPolicy(0), node()...)
	if cond := readyCondition(t, got); cond.Status != metav1.ConditionTrue || got.Status.EffectiveGPUs != 4 {
		t.Errorf("default ratio: %s/%s effective=%d", cond.Status, cond.Reason, got.Status.EffectiveGPUs)
	}
	c, got := runSpatial(t, false, spatialPolicy(4), node()...)
	if cond := readyCondition(t, got); cond.Status != metav1.ConditionFalse || cond.Reason != "ConfigWriteFailed" {
		t.Errorf("without a ConfigMap: %s/%s", cond.Status, cond.Reason)
	}
	if _, ok := nodeLabels(t, c, "node-1")["gryvia.io/gpu-sharing"]; ok {
		t.Error("the node was labelled although the plugin could not be configured")
	}
}
