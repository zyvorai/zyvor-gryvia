// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"context"
	"fmt"

	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/types"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

const (
	LabelIBBlock = "gryvia.io/ib-block"
	LabelRack    = "gryvia.io/rack"
	// AnnotationTopologyPlacement set to "false" on a job opts it out of group placement.
	AnnotationTopologyPlacement = "gryvia.io/topology-placement"
	// AnnotationRequiredTopology selects a mandatory domain for a fixed-shape GPU gang.
	AnnotationRequiredTopology = "gryvia.io/required-topology"
)

// TopologyLevels are tried in order: the tightest interconnect domain first.
var TopologyLevels = []string{LabelIBBlock, LabelRack}

type topologyKey struct{}

// WithTopologyPlacement turns group placement on for a placement: a multi-node job is kept inside one
// InfiniBand block, else one rack, when such a group has enough eligible nodes.
func WithTopologyPlacement(ctx context.Context) context.Context {
	return context.WithValue(ctx, topologyKey{}, true)
}

func topologyPlacement(ctx context.Context) bool {
	on, _ := ctx.Value(topologyKey{}).(bool)
	return on
}

// groupPlacement picks n nodes from one topology group. Per level it takes the smallest group with at least n
// eligible nodes (keeping larger groups free for larger jobs); ties go to the higher sum of the n best scores,
// then to the group name. Within the group the existing ranking order is kept. ok is false when no group at
// any level fits, and the caller keeps the plain ranking.
func groupPlacement(scored []NodeScore, nodes []corev1.Node, n int) (picked []NodeScore, key, value string, ok bool) {
	return groupPlacementAtLevels(scored, nodes, n, TopologyLevels)
}

func groupPlacementAtLevels(scored []NodeScore, nodes []corev1.Node, n int, levels []string) (picked []NodeScore, key, value string, ok bool) {
	return groupPlacementAtLevelsRanked(scored, nodes, n, levels, false)
}

// Fragmentation uses the final ranking as the group tie-break rather than
// reverting to the original spread score. Domain size and level precedence
// are unchanged.
func groupPlacementAtLevelsRanked(scored []NodeScore, nodes []corev1.Node, n int, levels []string, preferRank bool) (picked []NodeScore, key, value string, ok bool) {
	if n < 2 {
		return nil, "", "", false
	}
	rank := map[string]int{}
	if preferRank {
		for i, s := range scored {
			rank[s.NodeName] = len(scored) - i
		}
	}
	labels := map[string]map[string]string{}
	for _, node := range nodes {
		labels[node.Name] = node.Labels
	}
	for _, key := range levels {
		groups := map[string][]NodeScore{}
		for _, s := range scored {
			if v := labels[s.NodeName][key]; v != "" {
				groups[v] = append(groups[v], s)
			}
		}
		best, bestSum := "", 0
		for v, g := range groups {
			if len(g) < n {
				continue
			}
			sum := 0
			for _, s := range g[:n] {
				if preferRank {
					sum += rank[s.NodeName]
				} else {
					sum += s.Score
				}
			}
			if best == "" || len(g) < len(groups[best]) ||
				(len(g) == len(groups[best]) && (sum > bestSum || (sum == bestSum && v < best))) {
				best, bestSum = v, sum
			}
		}
		if best != "" {
			return groups[best][:n], key, best, true
		}
	}
	return nil, "", "", false
}

// SharedTopology returns the tightest topology level all the named nodes share ("gryvia.io/ib-block=b1"), or ""
// when they share none or a node cannot be read.
func SharedTopology(ctx context.Context, c client.Client, names []string) string {
	if len(names) < 2 {
		return ""
	}
	var nodes []corev1.Node
	for _, name := range names {
		n := corev1.Node{}
		if err := c.Get(ctx, types.NamespacedName{Name: name}, &n); err != nil {
			return ""
		}
		nodes = append(nodes, n)
	}
	for _, key := range TopologyLevels {
		v := nodes[0].Labels[key]
		same := v != ""
		for _, n := range nodes[1:] {
			if n.Labels[key] != v {
				same = false
				break
			}
		}
		if same {
			return fmt.Sprintf("%s=%s", key, v)
		}
	}
	return ""
}

// RequiredTopologyKey validates the per-job hard topology request. Only fixed
// multi-node GPU jobs are supported; elastic jobs and delegated schedulers must
// use their own topology controls.
func RequiredTopologyKey(job *gryviav1.GryviaAIJob) (string, error) {
	raw := job.Annotations[AnnotationRequiredTopology]
	if raw == "" {
		return "", nil
	}
	var key string
	switch raw {
	case "ib-block":
		key = LabelIBBlock
	case "rack":
		key = LabelRack
	default:
		return "", fmt.Errorf("unsupported required topology %q", raw)
	}
	d := job.Spec.Distributed
	if d == nil || !d.Enabled || d.Nodes < 2 || d.Elastic != nil || GPUsPerPlacedNode(job) <= 0 {
		return "", fmt.Errorf("required topology needs a fixed multi-node GPU job")
	}
	if job.Annotations[AnnotationTopologyPlacement] == "false" {
		return "", fmt.Errorf("required topology conflicts with topology-placement=false")
	}
	return key, nil
}

// SharedTopologyAt checks the exact requested level again before workload creation.
func SharedTopologyAt(ctx context.Context, c client.Client, names []string, key string) (string, error) {
	if len(names) < 2 || (key != LabelRack && key != LabelIBBlock) {
		return "", fmt.Errorf("invalid required topology selection")
	}
	value := ""
	for _, name := range names {
		var node corev1.Node
		if err := c.Get(ctx, types.NamespacedName{Name: name}, &node); err != nil {
			return "", err
		}
		v := node.Labels[key]
		if v == "" || (value != "" && v != value) {
			return "", fmt.Errorf("selected nodes no longer share %s", key)
		}
		value = v
	}
	return fmt.Sprintf("%s=%s", key, value), nil
}

// RequireTopology adds an AND condition to each existing OR-ed required node
// selector term. Missing/invalid placement produces an unsatisfiable selector;
// existing empty terms remain unsatisfiable.
func RequireTopology(aff *corev1.Affinity, key, value string) *corev1.Affinity {
	aff = aff.DeepCopy()
	if aff == nil {
		aff = &corev1.Affinity{}
	}
	if aff.NodeAffinity == nil {
		aff.NodeAffinity = &corev1.NodeAffinity{}
	}
	if value == "" || (key != LabelRack && key != LabelIBBlock) {
		aff.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution = &corev1.NodeSelector{}
		return aff
	}
	req := corev1.NodeSelectorRequirement{Key: key, Operator: corev1.NodeSelectorOpIn, Values: []string{value}}
	required := aff.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution
	if required == nil {
		aff.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution = &corev1.NodeSelector{
			NodeSelectorTerms: []corev1.NodeSelectorTerm{{MatchExpressions: []corev1.NodeSelectorRequirement{req}}},
		}
		return aff
	}
	for i := range required.NodeSelectorTerms {
		term := &required.NodeSelectorTerms[i]
		if len(term.MatchExpressions) == 0 && len(term.MatchFields) == 0 {
			continue
		}
		term.MatchExpressions = append(term.MatchExpressions, req)
	}
	return aff
}
