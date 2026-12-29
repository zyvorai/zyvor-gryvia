// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	"k8s.io/apimachinery/pkg/types"
	ctrl "sigs.k8s.io/controller-runtime"
	"sigs.k8s.io/controller-runtime/pkg/client"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/jobhook"
)

func notifySecret(url string, created time.Time) *corev1.Secret {
	return &corev1.Secret{ObjectMeta: metav1.ObjectMeta{Name: "hook", Namespace: "gryvia-system",
		CreationTimestamp: metav1.NewTime(created)}, Data: map[string][]byte{"url": []byte(url)}}
}

func notifyEnv(objs ...client.Object) (*NotificationReconciler, *postRecorder, *time.Time) {
	b := fake.NewClientBuilder().WithScheme(mlScheme()).WithObjects(objs...)
	c := b.Build()
	now := hookT0
	p := &postRecorder{}
	return &NotificationReconciler{Client: c, Reader: c, SecretNamespace: "gryvia-system", SecretName: "hook",
		Log: ctrl.Log, Post: p.post, Now: func() time.Time { return now }}, p, &now
}

func notifyJob(t *testing.T, r *NotificationReconciler, name string) ctrl.Result {
	t.Helper()
	res, err := r.reconcileAIJob(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Namespace: "team", Name: name}})
	if err != nil {
		t.Fatal(err)
	}
	return res
}

func TestNotificationsSendNothingWhenNotConfigured(t *testing.T) {
	r, p, _ := notifyEnv(failedJob("a", nil))
	notifyJob(t, r, "a")
	if len(p.reqs) != 0 {
		t.Fatalf("sent %d", len(p.reqs))
	}
}

func TestNotificationsSendOnceAsSlackText(t *testing.T) {
	r, p, _ := notifyEnv(failedJob("a", nil), notifySecret("https://hooks.example.com/T/SECRET", hookT0.Add(-time.Hour)))
	notifyJob(t, r, "a")
	notifyJob(t, r, "a")
	if len(p.reqs) != 1 {
		t.Fatalf("sent %d", len(p.reqs))
	}
	if got := string(p.reqs[0].Body); got != `{"text":"[Gryvia] Job team/a failed"}` {
		t.Fatalf("body %s (the status message must not be included)", got)
	}
	var j gryviav1.GryviaAIJob
	_ = r.Get(context.Background(), types.NamespacedName{Namespace: "team", Name: "a"}, &j)
	if a := j.Annotations[AnnotationNotified]; a == "" || strings.Contains(a, "SECRET") {
		t.Fatalf("annotation %q", a)
	}
}

func TestNotificationsDoNotBackfillOrUseUnsafeURLs(t *testing.T) {
	for name, secret := range map[string]*corev1.Secret{
		"older than the webhook": notifySecret("https://hooks.example.com/x", hookT0),
		"plain http":             notifySecret("http://hooks.example.com/x", hookT0.Add(-time.Hour)),
		"cluster internal":       notifySecret("https://api.kube-system.svc/x", hookT0.Add(-time.Hour)),
	} {
		r, p, _ := notifyEnv(failedJob("a", nil), secret)
		notifyJob(t, r, "a")
		if len(p.reqs) != 0 {
			t.Errorf("%s: sent", name)
		}
	}
}

func TestNotificationsRetryThenGiveUp(t *testing.T) {
	r, p, now := notifyEnv(failedJob("a", nil), notifySecret("https://hooks.example.com/x", hookT0.Add(-time.Hour)))
	p.fail = -1
	if res := notifyJob(t, r, "a"); res.RequeueAfter != notifyBackoff {
		t.Fatalf("requeue %v", res.RequeueAfter)
	}
	notifyJob(t, r, "a") // not due yet
	for i := 0; i < 4; i++ {
		*now = now.Add(time.Hour)
		notifyJob(t, r, "a")
	}
	if len(p.reqs) != notifyAttempts {
		t.Fatalf("posted %d", len(p.reqs))
	}
}

func TestIdleWarningIsNotified(t *testing.T) {
	start := metav1.NewTime(hookT0.Add(-time.Hour))
	j := &gryviav1.GryviaAIJob{ObjectMeta: metav1.ObjectMeta{Name: "a", Namespace: "team"},
		Status: gryviav1.GryviaAIJobStatus{Phase: "Running", StartTime: &start, Conditions: []metav1.Condition{
			{Type: ConditionIdleGPU, Status: metav1.ConditionTrue, Reason: "IdleWarning", LastTransitionTime: metav1.NewTime(hookT0)},
		}}}
	got := jobEvents(aiJobView(j), j.Status.Conditions)
	if len(got) != 2 || got[0].Type != "job.started" || got[1].Type != "job.idle" {
		t.Fatalf("%+v", got)
	}
}

func TestBudgetAlertIsNotified(t *testing.T) {
	b := &unstructured.Unstructured{Object: map[string]interface{}{"status": map[string]interface{}{"alerts": []interface{}{
		map[string]interface{}{"threshold": int64(80), "timestamp": hookT0.Format(time.RFC3339)},
	}}}}
	b.SetGroupVersionKind(budgetGVK)
	b.SetName("research-q4")
	r, p, _ := notifyEnv(b, notifySecret("https://hooks.example.com/x", hookT0.Add(-time.Hour)))
	for i := 0; i < 2; i++ {
		if _, err := r.reconcileBudget(context.Background(), ctrl.Request{NamespacedName: types.NamespacedName{Name: "research-q4"}}); err != nil {
			t.Fatal(err)
		}
	}
	if len(p.reqs) != 1 || !strings.Contains(string(p.reqs[0].Body), "Budget research-q4 crossed 80%") {
		t.Fatalf("%d %v", len(p.reqs), p.reqs)
	}
}

// The real delivery path against a local TLS receiver, including a redirect that must not be followed.
func TestNotificationDeliveryToLocalReceiver(t *testing.T) {
	var bodies, signatures []string
	followed := false
	s := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		switch req.URL.Path {
		case "/redirect":
			http.Redirect(w, req, "/elsewhere", http.StatusTemporaryRedirect)
		case "/elsewhere":
			followed = true
		default:
			b, _ := io.ReadAll(req.Body)
			bodies, signatures = append(bodies, string(b)), append(signatures, req.Header.Get("X-Gryvia-Signature"))
		}
	}))
	defer s.Close()
	pool := x509.NewCertPool()
	pool.AddCert(s.Certificate())
	_, loopback, _ := net.ParseCIDR("127.0.0.0/8")
	test := jobhook.Guard{Allowed: []*net.IPNet{loopback}, TLS: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}}
	for _, c := range []struct {
		path  string
		guard jobhook.Guard
		want  int
	}{{"/ok", jobhook.Guard{TLS: test.TLS}, 0}, {"/redirect", test, 0}, {"/ok", test, 1}} {
		secret := notifySecret(s.URL+c.path, hookT0.Add(-time.Hour))
		secret.Data["signingKey"] = []byte("k")
		r, _, _ := notifyEnv(failedJob("a", nil), secret)
		r.Post, r.Guard = nil, c.guard
		notifyJob(t, r, "a")
		if len(bodies) != c.want {
			t.Fatalf("%s: received %d, want %d", c.path, len(bodies), c.want)
		}
	}
	if followed || !strings.HasPrefix(signatures[0], "sha256=") {
		t.Fatalf("followed=%v signatures=%v", followed, signatures)
	}
}
