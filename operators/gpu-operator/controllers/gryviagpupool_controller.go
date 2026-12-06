// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"fmt"
	"math"
	"time"

	"github.com/go-logr/logr"
	corev1 "k8s.io/api/core/v1"
	"k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"

	gryviav1 "github.com/zyvorai/gryvia/operators/gpu-operator/api/v1"
)

const defaultPoolReconcileInterval = 30 * time.Second

// GryviaGpuPoolReconciler reconciles a GryviaGpuPool object
type GryviaGpuPoolReconciler struct {
	client.Client
	Scheme *runtime.Scheme
	Log    logr.Logger
}

//+kubebuilder:rbac:groups=gryvia.io,resources=gryviagpupools,verbs=get;list;watch;create;update;patch;delete
//+kubebuilder:rbac:groups=gryvia.io,resources=gryviagpupools/status,verbs=get;update;patch
//+kubebuilder:rbac:groups=gryvia.io,resources=gryviagpupools/finalizers,verbs=update
//+kubebuilder:rbac:groups=gryvia.io,resources=gryviagpunodes,verbs=get;list;watch
//+kubebuilder:rbac:groups="",resources=nodes,verbs=get;list;watch;update;patch

func (r *GryviaGpuPoolReconciler) Reconcile(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	log := r.Log.WithValues("gryviagpupool", req.NamespacedName)

	pool := &gryviav1.GryviaGpuPool{}
	err := r.Get(ctx, req.NamespacedName, pool)
	if err != nil {
		if errors.IsNotFound(err) {
			return ctrl.Result{}, nil
		}
		return ctrl.Result{}, err
	}

	if !pool.ObjectMeta.DeletionTimestamp.IsZero() {
		return ctrl.Result{}, nil
	}

	log.Info("Reconciling GryviaGpuPool", "isolation", pool.Spec.Isolation, "sharingRatio", pool.Spec.SharingRatio)

	matching, err := r.findMatchingNodes(ctx, pool)
	if err != nil {
		return ctrl.Result{}, err
	}

	physical := 0
	var nodeNames []string
	for _, n := range matching {
		physical += n.Spec.GpuCount
		nodeNames = append(nodeNames, n.Name)
		// Label the Kubernetes Node so the AI operator can select it with gryvia.io/pool
		if n.Spec.NodeName != "" {
			k8sNode := &corev1.Node{}
			if err := r.Get(ctx, client.ObjectKey{Name: n.Spec.NodeName}, k8sNode); err == nil {
				if k8sNode.Labels == nil {
					k8sNode.Labels = map[string]string{}
				}
				if k8sNode.Labels["gryvia.io/pool"] != pool.Name {
					k8sNode.Labels["gryvia.io/pool"] = pool.Name
					_ = r.Update(ctx, k8sNode)
				}
			}
		}
	}

	ratio := pool.Spec.SharingRatio
	if ratio < 1 {
		ratio = 1
	}
	effective := int(math.Ceil(float64(physical) * ratio))

	pool.Status.PhysicalGPUs = physical
	pool.Status.EffectiveCapacity = effective
	pool.Status.AllocatedVGpus = 0
	pool.Status.Nodes = nodeNames
	if effective > 0 {
		pool.Status.Utilization = float64(pool.Status.AllocatedVGpus) / float64(effective)
	}

	r.updateCondition(pool, "Ready", metav1.ConditionTrue, "NodesMatched",
		fmt.Sprintf("matched %d nodes, %d physical GPUs, effective capacity %d (ratio %.1f)", len(matching), physical, effective, ratio))

	if err := r.Status().Update(ctx, pool); err != nil {
		return ctrl.Result{}, err
	}

	return ctrl.Result{RequeueAfter: defaultPoolReconcileInterval}, nil
}

func (r *GryviaGpuPoolReconciler) findMatchingNodes(ctx context.Context, pool *gryviav1.GryviaGpuPool) ([]gryviav1.GryviaGpuNode, error) {
	list := &gryviav1.GryviaGpuNodeList{}
	if err := r.List(ctx, list); err != nil {
		return nil, err
	}
	var out []gryviav1.GryviaGpuNode
	for _, n := range list.Items {
		if r.nodeMatches(n, pool.Spec.NodeSelector) {
			out = append(out, n)
		}
	}
	return out, nil
}

func (r *GryviaGpuPoolReconciler) nodeMatches(node gryviav1.GryviaGpuNode, selector map[string]string) bool {
	if len(selector) == 0 {
		return true
	}
	labels := map[string]string{}
	for k, v := range node.Labels {
		labels[k] = v
	}
	labels["gryvia.io/gpu-type"] = node.Spec.GpuType
	for k, want := range selector {
		if labels[k] != want {
			return false
		}
	}
	return true
}

func (r *GryviaGpuPoolReconciler) updateCondition(pool *gryviav1.GryviaGpuPool, typ string, status metav1.ConditionStatus, reason, msg string) {
	now := metav1.Now()
	cond := metav1.Condition{
		Type:               typ,
		Status:             status,
		Reason:             reason,
		Message:            msg,
		LastTransitionTime: now,
	}
	for i, c := range pool.Status.Conditions {
		if c.Type == typ {
			if c.Status == status && c.Reason == reason && c.Message == msg {
				return
			}
			pool.Status.Conditions[i] = cond
			return
		}
	}
	pool.Status.Conditions = append(pool.Status.Conditions, cond)
}

func (r *GryviaGpuPoolReconciler) SetupWithManager(mgr ctrl.Manager) error {
	return ctrl.NewControllerManagedBy(mgr).
		For(&gryviav1.GryviaGpuPool{}).
		Complete(r)
}
