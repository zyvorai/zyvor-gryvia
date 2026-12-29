// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/go-logr/logr"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/apimachinery/pkg/types"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/controller"
	"sigs.k8s.io/controller-runtime/pkg/reconcile"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/jobhook"
)

// AnnotationNotified records, on a job or budget, which notifications were sent to the platform webhook.
const AnnotationNotified = "gryvia.io/notified"

const (
	notifyAttempts = 3
	notifyBackoff  = 30 * time.Second
	// notifyRecheck is how soon an unusable webhook configuration is looked at again.
	notifyRecheck = 5 * time.Minute
)

var budgetGVK = schema.GroupVersionKind{Group: "gryvia.io", Version: "v1alpha1", Kind: "GryviaBudget"}

// NotificationReconciler POSTs job and budget events to the one webhook the administrator configured in a Secret
// (keys: url, and optionally format = slack|gryvia and signingKey). Without the Secret nothing is sent. The URL is a
// secret: it is never logged, stored on objects or reported.
type NotificationReconciler struct {
	client.Client
	// Reader reads the Secret without an informer cache.
	Reader          client.Reader
	SecretNamespace string
	SecretName      string
	Log             logr.Logger
	// Guard dials the receiver. Production leaves Allowed empty: no private receivers.
	Guard jobhook.Guard
	// Post overrides delivery (tests); nil = Guard.Post.
	Post func(ctx context.Context, r jobhook.Request) (int, error)
	// Now is the clock (tests); nil = time.Now.
	Now func() time.Time
}

// notification is one event worth telling somebody about.
type notification struct {
	Key       string    `json:"-"`
	Type      string    `json:"type"`
	Severity  string    `json:"severity"`
	Kind      string    `json:"kind"`
	Namespace string    `json:"namespace,omitempty"`
	Name      string    `json:"name"`
	Message   string    `json:"message"`
	At        time.Time `json:"time"`
}

type notifyRecord struct {
	Attempts int   `json:"n,omitempty"`
	Next     int64 `json:"next,omitempty"`
	Done     bool  `json:"done,omitempty"`
}

var phaseEvents = map[string]struct{ typ, severity, verb string }{
	"Running":   {"job.started", "info", "started"},
	"Succeeded": {"job.finished", "success", "finished"},
	"Failed":    {"job.failed", "error", "failed"},
}

// jobEvents returns the notification of the job's current phase and, for a running AI job, of an idle warning.
// The text carries names only: status messages may quote a job's own output.
func jobEvents(v jobView, conditions []metav1.Condition) []notification {
	noun := "Job"
	if v.kind == "GryviaWorkflow" {
		noun = "Workflow"
	}
	base := notification{Kind: v.kind, Namespace: v.obj.GetNamespace(), Name: v.obj.GetName()}
	ref := fmt.Sprintf("%s %s/%s", noun, base.Namespace, base.Name)
	var out []notification
	if e, ok := phaseEvents[v.phase]; ok {
		n := base
		n.Key, n.Type, n.Severity, n.Message = v.key, e.typ, e.severity, ref+" "+e.verb
		n.At = v.obj.GetCreationTimestamp().Time
		if v.changedAt != nil {
			n.At = *v.changedAt
		}
		out = append(out, n)
	}
	if v.phase != "Running" {
		return out
	}
	for _, c := range []struct{ typ, reason, text string }{
		{ConditionIdleGPU, "IdleWarning", " is holding idle GPUs and may be reclaimed"},
		{ConditionIdleTimeoutActive, "GPUIdle", " is idle and will be cancelled at its idle timeout"},
	} {
		cond := apimeta.FindStatusCondition(conditions, c.typ)
		if cond == nil || cond.Status != metav1.ConditionTrue || cond.Reason != c.reason {
			continue
		}
		n := base
		n.Key = fmt.Sprintf("%s@%d", c.typ, cond.LastTransitionTime.Unix())
		n.Type, n.Severity, n.Message, n.At = "job.idle", "warning", ref+c.text, cond.LastTransitionTime.Time
		out = append(out, n)
	}
	return out
}

// budgetEvents returns one notification per threshold alert the quota operator recorded on the budget.
func budgetEvents(b *unstructured.Unstructured) []notification {
	alerts, _, _ := unstructured.NestedSlice(b.Object, "status", "alerts")
	var out []notification
	for _, a := range alerts {
		m, ok := a.(map[string]interface{})
		if !ok {
			continue
		}
		var th float64
		switch t := m["threshold"].(type) {
		case float64:
			th = t
		case int64:
			th = float64(t)
		}
		stamp, _ := m["timestamp"].(string)
		at, err := time.Parse(time.RFC3339, stamp)
		if err != nil {
			continue
		}
		severity := "warning"
		if th >= 100 {
			severity = "error"
		}
		out = append(out, notification{Key: fmt.Sprintf("budget@%g@%d", th, at.Unix()), Type: "budget.threshold",
			Severity: severity, Kind: "GryviaBudget", Name: b.GetName(), At: at,
			Message: fmt.Sprintf("Budget %s crossed %.0f%% of its limit", b.GetName(), th)})
	}
	return out
}

func (r *NotificationReconciler) now() time.Time {
	if r.Now != nil {
		return r.Now()
	}
	return time.Now()
}

// deliver sends the events of obj that were not sent yet and returns when to look again.
func (r *NotificationReconciler) deliver(ctx context.Context, obj client.Object, events []notification) (time.Duration, error) {
	old := map[string]notifyRecord{}
	if raw := obj.GetAnnotations()[AnnotationNotified]; raw != "" {
		_ = json.Unmarshal([]byte(raw), &old)
	}
	now := r.now()
	records := map[string]notifyRecord{} // only current events are kept
	var due []notification
	var requeue time.Duration
	soon := func(d time.Duration) {
		if requeue == 0 || d < requeue {
			requeue = d
		}
	}
	for _, n := range events {
		rec, seen := old[n.Key]
		if seen {
			records[n.Key] = rec
		}
		switch {
		case rec.Done:
		case rec.Next > now.Unix():
			soon(time.Unix(rec.Next, 0).Sub(now))
		default:
			due = append(due, n)
		}
	}
	if len(due) == 0 {
		return requeue, nil
	}
	var s corev1.Secret
	if err := r.Reader.Get(ctx, types.NamespacedName{Namespace: r.SecretNamespace, Name: r.SecretName}, &s); err != nil {
		if apierrors.IsNotFound(err) {
			return requeue, nil // not configured: send nothing
		}
		return 0, err
	}
	url := strings.TrimSpace(string(s.Data["url"]))
	if err := jobhook.CheckPublicURL(url); err != nil {
		r.Log.Info("notification webhook not used", "secret", r.SecretName, "reason", err.Error())
		return notifyRecheck, nil
	}
	changed := false
	for _, n := range due {
		if n.At.Before(s.CreationTimestamp.Time.Truncate(time.Second)) {
			continue // no backfill of what happened before the webhook was configured
		}
		rec := records[n.Key]
		rec.Attempts++
		rec.Next, rec.Done = 0, true
		status, err := r.post(ctx, url, &s, obj, n)
		if err != nil {
			// The error may describe the receiver, so only the HTTP status is logged.
			r.Log.Info("notification delivery failed", "type", n.Type, "name", n.Name, "attempt", rec.Attempts, "httpStatus", status)
			if rec.Attempts < notifyAttempts {
				wait := notifyBackoff << (rec.Attempts - 1)
				rec.Done, rec.Next = false, now.Add(wait).Unix()
				soon(wait)
			}
		}
		records[n.Key] = rec
		changed = true
	}
	if !changed {
		return requeue, nil
	}
	data, err := json.Marshal(records)
	if err != nil {
		return 0, err
	}
	patch := client.MergeFrom(obj.DeepCopyObject().(client.Object))
	ann := obj.GetAnnotations()
	if ann == nil {
		ann = map[string]string{}
	}
	ann[AnnotationNotified] = string(data)
	obj.SetAnnotations(ann)
	return requeue, client.IgnoreNotFound(r.Patch(ctx, obj, patch))
}

func (r *NotificationReconciler) post(ctx context.Context, url string, s *corev1.Secret, obj client.Object, n notification) (int, error) {
	var body []byte
	var err error
	if string(s.Data["format"]) == "gryvia" {
		body, err = json.Marshal(n)
	} else {
		body, err = json.Marshal(map[string]string{"text": "[Gryvia] " + n.Message})
	}
	if err != nil {
		return 0, err
	}
	post := r.Post
	if post == nil {
		post = r.Guard.Post
	}
	return post(ctx, jobhook.Request{URL: url, Body: body, Secret: string(s.Data["signingKey"]), Event: n.Type,
		Delivery: string(obj.GetUID()) + "/" + n.Key})
}

func result(wait time.Duration, err error) (ctrl.Result, error) {
	return ctrl.Result{RequeueAfter: wait}, err
}

func (r *NotificationReconciler) reconcileAIJob(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	var j gryviav1.GryviaAIJob
	if err := r.Get(ctx, req.NamespacedName, &j); err != nil {
		return ctrl.Result{}, client.IgnoreNotFound(err)
	}
	return result(r.deliver(ctx, &j, jobEvents(aiJobView(&j), j.Status.Conditions)))
}

func (r *NotificationReconciler) reconcileWorkflow(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	var w gryviav1.GryviaWorkflow
	if err := r.Get(ctx, req.NamespacedName, &w); err != nil {
		return ctrl.Result{}, client.IgnoreNotFound(err)
	}
	return result(r.deliver(ctx, &w, jobEvents(workflowView(&w), nil)))
}

func (r *NotificationReconciler) reconcileBudget(ctx context.Context, req ctrl.Request) (ctrl.Result, error) {
	b := &unstructured.Unstructured{}
	b.SetGroupVersionKind(budgetGVK)
	if err := r.Get(ctx, req.NamespacedName, b); err != nil {
		return ctrl.Result{}, client.IgnoreNotFound(err)
	}
	return result(r.deliver(ctx, b, budgetEvents(b)))
}

// SetupWithManager registers one controller per watched kind. Each delivers one notification at a time per object.
func (r *NotificationReconciler) SetupWithManager(mgr ctrl.Manager) error {
	opts := controller.Options{MaxConcurrentReconciles: 2}
	if err := ctrl.NewControllerManagedBy(mgr).Named("notify-aijob").For(&gryviav1.GryviaAIJob{}).WithOptions(opts).
		Complete(reconcile.Func(r.reconcileAIJob)); err != nil {
		return err
	}
	if err := ctrl.NewControllerManagedBy(mgr).Named("notify-workflow").For(&gryviav1.GryviaWorkflow{}).WithOptions(opts).
		Complete(reconcile.Func(r.reconcileWorkflow)); err != nil {
		return err
	}
	b := &unstructured.Unstructured{}
	b.SetGroupVersionKind(budgetGVK)
	return ctrl.NewControllerManagedBy(mgr).Named("notify-budget").For(b).WithOptions(opts).
		Complete(reconcile.Func(r.reconcileBudget))
}
