// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package scheduler

import (
	"context"
	"fmt"

	batchv1 "k8s.io/api/batch/v1"
	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/klog/v2"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// EstimateElasticWorkers counts distinct eligible nodes for the existing Job's
// trainer shape. Only the exact owning Job's bound pods can be credited back.
// This is a conservative placement estimate, not a Kubernetes reservation or
// a replacement for kube-scheduler's full scheduling predicates.
func EstimateElasticWorkers(ctx context.Context, c client.Client, job *gryviav1.GryviaAIJob, bj *batchv1.Job, held map[string]int64) (int32, error) {
	_, max, ok := job.Spec.Distributed.ElasticBounds()
	if !ok || max < 1 || bj.UID == "" || !metav1.IsControlledBy(bj, job) || GPUsPerPlacedNode(job) <= 0 {
		return 0, fmt.Errorf("elastic worker estimate requires a live owned GPU Job")
	}
	tpl := bj.Spec.Template.Spec
	if len(tpl.Containers) == 0 || tpl.NodeName != "" || tpl.Affinity != nil && tpl.Affinity.NodeAffinity != nil &&
		tpl.Affinity.NodeAffinity.RequiredDuringSchedulingIgnoredDuringExecution != nil {
		return 0, fmt.Errorf("elastic capacity estimate does not support hard node affinity")
	}
	if job.Annotations[AnnotationGPUShare] != "" {
		return 0, fmt.Errorf("elastic capacity estimate does not support fractional GPU requests")
	}
	device := jobGPUResource(job)
	q, exists := tpl.Containers[0].Resources.Requests[device]
	if !exists {
		q = tpl.Containers[0].Resources.Limits[device]
	}
	if q.Value() != int64(GPUsPerPlacedNode(job)) {
		return 0, fmt.Errorf("elastic GPU request differs from immutable Job template")
	}

	for _, containers := range [][]corev1.Container{tpl.Containers[1:], tpl.InitContainers} {
		for _, container := range containers {
			req := container.Resources.Requests[device]
			limit := container.Resources.Limits[device]
			if req.Sign() > 0 || limit.Sign() > 0 {
				return 0, fmt.Errorf("elastic capacity estimate does not support additional GPU-consuming containers")
			}
		}
	}
	var nodes corev1.NodeList
	if err := c.List(ctx, &nodes); err != nil {
		return 0, err
	}
	var pods corev1.PodList
	if err := c.List(ctx, &pods); err != nil {
		return 0, err
	}
	other := make([]corev1.Pod, 0, len(pods.Items))
	for _, pod := range pods.Items {
		if pod.Namespace == bj.Namespace && metav1.IsControlledBy(&pod, bj) {
			continue
		}
		other = append(other, pod)
	}
	usage := calculateResourceUsagePerNode(other, device)
	for node, count := range held {
		usage[node] += count
	}
	// The immutable workload template is authoritative for selectors/tolerations.
	copy := job.DeepCopy()
	copy.Spec.NodeSelector = tpl.NodeSelector
	eligible := filterNodes(nodes.Items, copy, usage, GPUsPerPlacedNode(job))
	eligible = filterByMemoryType(eligible, copy)
	eligible = filterConfidential(eligible, copy)
	eligible = filterIsolation(eligible, copy)
	count := int32(0)
	for _, node := range eligible {
		if !elasticTolerates(node.Spec.Taints, tpl.Tolerations) {
			continue
		}
		count++
		if count == max {
			break
		}
	}
	return count, nil
}

func elasticTolerates(taints []corev1.Taint, tolerations []corev1.Toleration) bool {
	for _, taint := range taints {
		if taint.Effect != corev1.TaintEffectNoSchedule && taint.Effect != corev1.TaintEffectNoExecute {
			continue
		}
		tolerated := false
		for _, tol := range tolerations {
			if tol.ToleratesTaint(klog.Background(), &taint, false) {
				tolerated = true
				break
			}
		}
		if !tolerated {
			return false
		}
	}
	return true
}
