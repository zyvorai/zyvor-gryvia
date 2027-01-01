// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"strings"
	"testing"
	"time"

	batchv1 "k8s.io/api/batch/v1"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/types"
	"k8s.io/client-go/tools/record"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

// fakeActivity is a GPU activity source the test drives.
type fakeActivity struct {
	percent float64
	ok      bool
}

func (f *fakeActivity) JobActivity(context.Context, *gryviav1.GryviaAIJob, time.Time) (float64, bool, string) {
	return f.percent, f.ok, "no samples"
}

type idleEnv struct {
	t      *testing.T
	r      *GryviaIdleReclaimReconciler
	c      client.Client
	rec    *record.FakeRecorder
	gpu    *fakeActivity
	now    time.Time
	lastAt time.Time
}

func idleFixture(t *testing.T, suspend bool, batchLabels map[string]string) *idleEnv {
	t.Helper()
	job := &gryviav1.GryviaAIJob{
		ObjectMeta: metav1.ObjectMeta{Name: "train", Namespace: "ns", UID: types.UID("u1")},
		Spec:       gryviav1.GryviaAIJobSpec{GPUs: 8},
		Status:     gryviav1.GryviaAIJobStatus{Phase: PhaseRunning},
	}
	yes := true
	bj := &batchv1.Job{ObjectMeta: metav1.ObjectMeta{Name: "train", Namespace: "ns", Labels: batchLabels,
		OwnerReferences: []metav1.OwnerReference{{APIVersion: "gryvia.io/v1alpha1", Kind: "GryviaAIJob", Name: "train", UID: "u1", Controller: &yes}}}}
	s := newProfilerTestScheme()
	_ = batchv1.AddToScheme(s)
	c := fake.NewClientBuilder().WithScheme(s).WithObjects(job, bj).WithStatusSubresource(&gryviav1.GryviaAIJob{}).Build()
	e := &idleEnv{t: t, c: c, rec: record.NewFakeRecorder(20), gpu: &fakeActivity{percent: 2, ok: true},
		now: time.Date(2026, 10, 14, 12, 0, 0, 0, time.UTC)}
	e.r = &GryviaIdleReclaimReconciler{Client: c, Recorder: e.rec, Activity: e.gpu, Threshold: 10,
		Window: 30 * time.Minute, Grace: 15 * time.Minute, Suspend: suspend, Now: func() time.Time { return e.now }}
	return e
}

func (e *idleEnv) job() *gryviav1.GryviaAIJob {
	e.t.Helper()
	out := &gryviav1.GryviaAIJob{}
	if err := e.c.Get(context.Background(), client.ObjectKey{Namespace: "ns", Name: "train"}, out); err != nil {
		e.t.Fatal(err)
	}
	return out
}

func (e *idleEnv) reconcile() *gryviav1.GryviaAIJob {
	e.t.Helper()
	if _, err := e.r.Reconcile(context.Background(), ctrl.Request{NamespacedName: client.ObjectKey{Namespace: "ns", Name: "train"}}); err != nil {
		e.t.Fatal(err)
	}
	return e.job()
}

// run advances the clock in one-minute steps, reconciling at each, as the requeue does.
func (e *idleEnv) run(d time.Duration) *gryviav1.GryviaAIJob {
	e.t.Helper()
	j := e.reconcile()
	for end := e.now.Add(d); e.now.Before(end); {
		e.now = e.now.Add(time.Minute)
		j = e.reconcile()
	}
	return j
}

func actions(j *gryviav1.GryviaAIJob) string {
	var a []string
	for _, ev := range j.Status.IdleHistory {
		a = append(a, ev.Action)
	}
	return strings.Join(a, ",")
}

func (e *idleEnv) annotate(set map[string]string) {
	e.t.Helper()
	if err := patchAnnotations(context.Background(), e.c, e.job(), set); err != nil {
		e.t.Fatal(err)
	}
}

func TestIdleReclaimWarnsThenSuspendsAfterGrace(t *testing.T) {
	e := idleFixture(t, true, nil)
	if j := e.run(29 * time.Minute); apimeta.FindStatusCondition(j.Status.Conditions, ConditionIdleGPU) != nil {
		t.Fatal("warned before the window elapsed")
	}
	j := e.run(2 * time.Minute)
	c := apimeta.FindStatusCondition(j.Status.Conditions, ConditionIdleGPU)
	if c == nil || c.Reason != "IdleWarning" || !strings.Contains(c.Message, "keep running") || j.Spec.Suspend {
		t.Fatalf("want a warning and no action yet, got %+v suspend=%v", c, j.Spec.Suspend)
	}
	if j = e.run(13 * time.Minute); j.Spec.Suspend {
		t.Fatal("suspended inside the grace period")
	}
	j = e.run(3 * time.Minute)
	if !j.Spec.Suspend || actions(j) != "Warned,Suspended" || len(e.rec.Events) != 2 {
		t.Fatalf("suspend=%v history=%s events=%d", j.Spec.Suspend, actions(j), len(e.rec.Events))
	}
	// Staying suspended repeats nothing, even though nothing can be measured any more.
	e.gpu.ok = false
	if j = e.run(10 * time.Minute); actions(j) != "Warned,Suspended" || !apimeta.IsStatusConditionTrue(j.Status.Conditions, ConditionIdleGPU) {
		t.Fatalf("history=%s conditions=%+v", actions(j), j.Status.Conditions)
	}

	// Resuming gives a fresh window and grace period instead of suspending again at once.
	j.Spec.Suspend = false
	if err := e.c.Update(context.Background(), j); err != nil {
		t.Fatal(err)
	}
	e.gpu.ok = true
	if j = e.run(25 * time.Minute); j.Spec.Suspend || actions(j) != "Warned,Suspended,Resumed" {
		t.Fatalf("suspend=%v history=%s", j.Spec.Suspend, actions(j))
	}
}

func TestIdleReclaimKeepRunning(t *testing.T) {
	e := idleFixture(t, true, nil)
	e.run(32 * time.Minute)
	e.annotate(map[string]string{AnnotationIdleKeepUntil: e.now.Add(2 * time.Hour).Format(time.RFC3339), AnnotationIdleKeptBy: "ana"})
	j := e.run(119 * time.Minute)
	if j.Spec.Suspend || apimeta.FindStatusCondition(j.Status.Conditions, ConditionIdleGPU) != nil {
		t.Fatal("a kept job must be left alone")
	}
	if actions(j) != "Warned,Kept" || j.Status.IdleHistory[1].By != "ana" {
		t.Fatalf("history = %+v", j.Status.IdleHistory)
	}
	// After the request expires the whole warn-then-grace sequence starts over.
	if j = e.run(20 * time.Minute); j.Spec.Suspend {
		t.Fatal("suspended without a new warning")
	}
	if j = e.run(40 * time.Minute); !j.Spec.Suspend {
		t.Fatalf("history = %s", actions(j))
	}
}

func TestIdleReclaimNeedsTelemetry(t *testing.T) {
	e := idleFixture(t, true, nil)
	e.run(32 * time.Minute)
	e.gpu.ok = false
	j := e.run(2 * time.Hour)
	c := apimeta.FindStatusCondition(j.Status.Conditions, ConditionIdleGPU)
	if j.Spec.Suspend || c == nil || c.Status != metav1.ConditionUnknown || c.Reason != "NoGPUTelemetry" {
		t.Fatalf("suspend=%v condition=%+v", j.Spec.Suspend, c)
	}
	e.gpu.ok = true
	if j = e.run(20 * time.Minute); j.Spec.Suspend || j.Annotations[AnnotationIdleWarnedAt] != "" {
		t.Fatal("the gap counted as idle time")
	}
}

func TestIdleReclaimObservationGapRestarts(t *testing.T) {
	e := idleFixture(t, true, nil)
	e.run(32 * time.Minute)
	e.now = e.now.Add(3 * time.Hour) // operator was down
	if j := e.reconcile(); j.Spec.Suspend || j.Annotations[AnnotationIdleWarnedAt] != "" {
		t.Fatal("acted on a stale warning after a gap in observation")
	}
}

func TestIdleReclaimBusyOptOutAdvisoryAndKueue(t *testing.T) {
	e := idleFixture(t, true, nil)
	e.run(32 * time.Minute)
	e.gpu.percent = 80
	j := e.run(time.Hour)
	if j.Spec.Suspend || j.Annotations[AnnotationIdleSince] != "" || actions(j) != "Warned,Recovered" {
		t.Fatalf("suspend=%v history=%s", j.Spec.Suspend, actions(j))
	}

	e = idleFixture(t, true, nil)
	e.annotate(map[string]string{AnnotationIdleReclaim: "false"})
	if j = e.run(2 * time.Hour); j.Spec.Suspend || len(j.Status.IdleHistory) != 0 {
		t.Fatal("opted-out job was judged")
	}

	e = idleFixture(t, false, nil)
	if j = e.run(2 * time.Hour); j.Spec.Suspend || actions(j) != "Warned" || len(e.rec.Events) != 1 {
		t.Fatalf("advisory mode: suspend=%v history=%s", j.Spec.Suspend, actions(j))
	}

	// spec.suspend does nothing for a Kueue-managed Job, so it must not be claimed.
	e = idleFixture(t, true, map[string]string{LabelKueueQueue: "q"})
	j = e.run(2 * time.Hour)
	c := apimeta.FindStatusCondition(j.Status.Conditions, ConditionIdleGPU)
	if j.Spec.Suspend || c == nil || !strings.Contains(c.Message, "cannot be suspended") {
		t.Fatalf("suspend=%v condition=%+v", j.Spec.Suspend, c)
	}
}

func TestIdleTimeoutHonoursKeepRunningAndRecordsCancel(t *testing.T) {
	r := idleTimeoutReconciler(idleTimeoutJob(nil, time.Time{}))
	now := time.Now()
	gpuTimeoutStep(t, r, now, 0)
	job := checkTimeout(t, r)
	if err := patchAnnotations(context.Background(), r.Client, job, map[string]string{
		AnnotationIdleKeepUntil: now.Add(time.Hour).UTC().Format(time.RFC3339)}); err != nil {
		t.Fatal(err)
	}
	var j *gryviav1.GryviaAIJob
	for m := 5; m <= 55; m += 5 {
		if j = gpuTimeoutStep(t, r, now.Add(time.Duration(m)*time.Minute), 0); j.Status.Phase != PhaseRunning {
			t.Fatalf("cancelled at minute %d of a kept job", m)
		}
	}
	for m := 65; m <= 105; m += 5 {
		if j = gpuTimeoutStep(t, r, now.Add(time.Duration(m)*time.Minute), 0); j.Status.Phase == PhaseCancelled {
			break
		}
	}
	if j.Status.Phase != PhaseCancelled || actions(j) != "Kept,Cancelled" {
		t.Fatalf("phase=%s history=%s", j.Status.Phase, actions(j))
	}
}
