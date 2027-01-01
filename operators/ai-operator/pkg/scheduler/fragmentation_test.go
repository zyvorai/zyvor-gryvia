// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/resource"
)

func TestFragmentationProfileValidation(t *testing.T) {
	if got, err := ParseFragmentationProfile("8:4,2:1"); err != nil || len(got) != 2 || got[0].Width != 2 {
		t.Fatalf("valid profile rejected: %v %v", got, err)
	}
	for _, raw := range []string{"2:1,2:2", "0:1", "2:-1", "2:0", "1025:1", "2:1001", "broken", "2:1,"} {
		if _, err := ParseFragmentationProfile(raw); err == nil {
			t.Fatalf("invalid profile accepted: %q", raw)
		}
	}
}

func TestFragmentationPrefersPreservingWeightedFutureSlot(t *testing.T) {
	profile, _ := ParseFragmentationProfile("2:10")
	// Compact chooses free=2, destroying its last two-device slot.
	// Fragmentation chooses free=3, leaving a two-device slot intact.
	if a, b := FragmentationCost(2, 1, profile), FragmentationCost(3, 1, profile); a != 10 || b != 0 {
		t.Fatalf("unexpected opportunity cost %d %d", a, b)
	}
	job := scoreJob(1, "", "")
	a, b := scoreNode("a", nil), scoreNode("b", nil)
	a.Status.Allocatable = corev1.ResourceList{NVIDIADevice: resource.MustParse("2")}
	b.Status.Allocatable = corev1.ResourceList{NVIDIADevice: resource.MustParse("3")}
	out := fragmentationRank([]NodeScore{{NodeName: "a", Score: 100}, {NodeName: "b", Score: 1}},
		[]corev1.Node{a, b}, job, nil, profile, time.Now())
	if out[0].NodeName != "b" {
		t.Fatalf("future slot not preserved: %v", out)
	}
}

func TestFragmentationTelemetryResourceAndFreshness(t *testing.T) {
	now := time.Unix(1000, 0)
	node := scoreNode("mixed", map[string]string{LabelGPUUtilization: "0", LabelGPUMemoryUsed: "0"})
	node.Status.Allocatable = corev1.ResourceList{NVIDIADevice: resource.MustParse("4"), AMDDevice: resource.MustParse("4")}
	node.Annotations = map[string]string{AnnotationTelemetryObservedAt: now.Format(time.RFC3339)}
	if got := resourceTelemetry(node, AMDDevice, now, false, false); got != 50 {
		t.Fatalf("ambiguous telemetry should be neutral: %d", got)
	}
	node.Annotations[AnnotationTelemetryResource] = string(AMDDevice)
	if got := resourceTelemetry(node, AMDDevice, now, false, false); got != 100 {
		t.Fatalf("fresh matching telemetry should score 100: %d", got)
	}
	if got := resourceTelemetry(node, NVIDIADevice, now, false, false); got != 50 {
		t.Fatalf("cross-vendor telemetry should be neutral: %d", got)
	}
	if got := resourceTelemetry(node, AMDDevice, now.Add(2*time.Minute), false, false); got != 50 {
		t.Fatalf("stale telemetry should be neutral: %d", got)
	}
}

func TestFragmentationTelemetryTieBreakOnly(t *testing.T) {
	now := time.Unix(1000, 0)
	profile, _ := ParseFragmentationProfile("2:10")
	job := scoreJob(1, "", "")
	job.Annotations = map[string]string{AnnotationLiveTelemetry: "true"}
	a := scoreNode("a", map[string]string{LabelGPUUtilization: "0", LabelGPUMemoryUsed: "0"})
	b := scoreNode("b", map[string]string{LabelGPUUtilization: "100", LabelGPUMemoryUsed: "100"})
	for _, n := range []*corev1.Node{&a, &b} {
		n.Annotations = map[string]string{AnnotationTelemetryObservedAt: now.Format(time.RFC3339)}
		n.Status.Allocatable = corev1.ResourceList{NVIDIADevice: resource.MustParse("3")}
	}
	out := fragmentationRank([]NodeScore{{NodeName: "b", Score: 100}, {NodeName: "a", Score: 1}}, []corev1.Node{a, b}, job, nil, profile, now)
	if out[0].NodeName != "a" {
		t.Fatalf("fresh telemetry did not break equal fragmentation cost: %v", out)
	}
	a.Status.Allocatable[NVIDIADevice] = resource.MustParse("2")
	out = fragmentationRank(out, []corev1.Node{a, b}, job, nil, profile, now)
	if out[0].NodeName != "b" {
		t.Fatalf("telemetry should not override the primary fragmentation objective: %v", out)
	}
}

func TestFragmentationTopologyGroupTieUsesFinalRanking(t *testing.T) {
	nodes := []corev1.Node{
		scoreNode("a", map[string]string{LabelRack: "one"}),
		scoreNode("b", map[string]string{LabelRack: "one"}),
		scoreNode("c", map[string]string{LabelRack: "two"}),
		scoreNode("d", map[string]string{LabelRack: "two"}),
	}
	scored := []NodeScore{{NodeName: "a", Score: 1}, {NodeName: "b", Score: 1}, {NodeName: "c", Score: 100}, {NodeName: "d", Score: 100}}
	picked, _, group, ok := groupPlacementAtLevelsRanked(scored, nodes, 2, []string{LabelRack}, true)
	if !ok || group != "one" || len(picked) != 2 {
		t.Fatalf("topology tie ignored fragmentation ranking: %v %q", picked, group)
	}
}
