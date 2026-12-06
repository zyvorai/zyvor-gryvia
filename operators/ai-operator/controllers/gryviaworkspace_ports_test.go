// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"strings"
	"testing"

	corev1 "k8s.io/api/core/v1"
	networkingv1 "k8s.io/api/networking/v1"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

func appWS(name string, ports ...gryviav1.WorkspacePort) *gryviav1.GryviaWorkspace {
	return newWS(name, func(w *gryviav1.GryviaWorkspace) {
		w.Spec.Type = gryviav1.WorkspaceTypeApp
		w.Spec.Image = "example/app:1"
		w.Spec.Ports = ports
		w.Spec.Command = []string{"serve"}
		w.Spec.Args = []string{"--listen", "0.0.0.0"}
		w.Spec.ReadinessPath = "/health"
		w.Spec.MountPath = "/data"
	})
}

func TestWorkspacePorts_AppPodServiceAndStatus(t *testing.T) {
	ws := appWS("app", gryviav1.WorkspacePort{Name: "web", Port: 3000}, gryviav1.WorkspacePort{Port: 9090})
	c := mlClient(ws)
	r := proxied(newWSReconciler(c, newClock()))
	reconcileOnce(t, r, "ns", "app")

	pod := &corev1.Pod{}
	mustGet(t, c, "ns", "app-workspace", pod)
	c0 := pod.Spec.Containers[0]
	if c0.Image != "example/app:1" || strings.Join(c0.Command, " ") != "serve" || len(c0.Args) != 2 {
		t.Errorf("container %+v", c0)
	}
	if c0.Ports[0].ContainerPort != 3000 || c0.Ports[1].ContainerPort != 9090 || c0.Ports[1].Name != "p9090" {
		t.Errorf("container ports %+v", c0.Ports)
	}
	if c0.ReadinessProbe.HTTPGet.Path != "/health" || c0.ReadinessProbe.HTTPGet.Port.IntValue() != 3000 {
		t.Errorf("probe %+v", c0.ReadinessProbe.HTTPGet)
	}
	if c0.VolumeMounts[0].MountPath != "/data" {
		t.Errorf("mount %+v", c0.VolumeMounts)
	}
	for _, e := range c0.Env {
		if e.Name == "JUPYTER_TOKEN" {
			t.Error("an app must not get a Jupyter token")
		}
	}

	svc := &corev1.Service{}
	mustGet(t, c, "ns", "app-workspace", svc)
	if len(svc.Spec.Ports) != 2 || svc.Spec.Ports[0].Port != 3000 || svc.Spec.Ports[1].Port != 9090 || svc.Spec.Ports[1].TargetPort.IntValue() != 9090 {
		t.Errorf("service ports %+v", svc.Spec.Ports)
	}

	got := getWS(t, c, "app")
	if got.Status.URL != "https://gryvia.example.com/ws/ns/app/" {
		t.Errorf("url %q", got.Status.URL)
	}
	if len(got.Status.Ports) != 2 || !got.Status.Ports[0].Primary || got.Status.Ports[0].Name != "web" ||
		got.Status.Ports[1].URL != "https://gryvia.example.com/wsp/ns/app/9090/" {
		t.Errorf("status ports %+v", got.Status.Ports)
	}

	np := &networkingv1.NetworkPolicy{}
	mustGet(t, c, "ns", "app-workspace", np)
	if len(np.Spec.Ingress[0].Ports) != 2 || np.Spec.Ingress[0].Ports[1].Port.IntValue() != 9090 {
		t.Errorf("policy ports %+v", np.Spec.Ingress[0].Ports)
	}
}

func TestWorkspacePorts_UnproxiedStatusIsInCluster(t *testing.T) {
	c := mlClient(appWS("app", gryviav1.WorkspacePort{Port: 3000}, gryviav1.WorkspacePort{Name: "api", Port: 11434}))
	reconcileOnce(t, newWSReconciler(c, newClock()), "ns", "app")
	got := getWS(t, c, "app")
	if got.Status.Ports[1].URL != "http://app-workspace.ns.svc.cluster.local:11434" {
		t.Errorf("ports %+v", got.Status.Ports)
	}
}

func TestWorkspacePorts_ExtraPortsOnJupyter(t *testing.T) {
	c := mlClient(newWS("nb", func(w *gryviav1.GryviaWorkspace) {
		w.Spec.Type = gryviav1.WorkspaceTypeJupyter
		w.Spec.Ports = []gryviav1.WorkspacePort{{Name: "tb", Port: 6006}}
	}))
	reconcileOnce(t, proxied(newWSReconciler(c, newClock())), "ns", "nb")
	svc := &corev1.Service{}
	mustGet(t, c, "ns", "nb-workspace", svc)
	if len(svc.Spec.Ports) != 2 || svc.Spec.Ports[0].Port != 8888 || svc.Spec.Ports[1].Name != "tb" {
		t.Errorf("service ports %+v", svc.Spec.Ports)
	}
}

func TestWorkspacePorts_ServiceFollowsSpecChanges(t *testing.T) {
	c := mlClient(appWS("app", gryviav1.WorkspacePort{Port: 3000}))
	r := newWSReconciler(c, newClock())
	reconcileOnce(t, r, "ns", "app")

	ws := getWS(t, c, "app")
	ws.Spec.Ports = append(ws.Spec.Ports, gryviav1.WorkspacePort{Port: 8000})
	if err := c.Update(t.Context(), ws); err != nil {
		t.Fatal(err)
	}
	reconcileOnce(t, r, "ns", "app")
	svc := &corev1.Service{}
	mustGet(t, c, "ns", "app-workspace", svc)
	if len(svc.Spec.Ports) != 2 || svc.Spec.Ports[1].Port != 8000 {
		t.Errorf("service ports %+v", svc.Spec.Ports)
	}
}

func TestWorkspacePorts_Validation(t *testing.T) {
	cases := map[string]*gryviav1.GryviaWorkspace{
		"app without image": newWS("a", func(w *gryviav1.GryviaWorkspace) {
			w.Spec.Type = gryviav1.WorkspaceTypeApp
			w.Spec.Ports = []gryviav1.WorkspacePort{{Port: 80}}
		}),
		"app without ports":     appWS("b"),
		"duplicate port number": appWS("c", gryviav1.WorkspacePort{Port: 80}, gryviav1.WorkspacePort{Name: "x", Port: 80}),
		"duplicate name":        appWS("d", gryviav1.WorkspacePort{Name: "x", Port: 80}, gryviav1.WorkspacePort{Name: "x", Port: 81}),
		"reserved name":         appWS("e", gryviav1.WorkspacePort{Port: 80}, gryviav1.WorkspacePort{Name: "http", Port: 81}),
		"bad name":              appWS("f", gryviav1.WorkspacePort{Name: "Bad_Name", Port: 80}),
		"out of range":          appWS("g", gryviav1.WorkspacePort{Port: 70000}),
		"relative mount":        appWS("h", gryviav1.WorkspacePort{Port: 80}),
		"jupyter own port": newWS("i", func(w *gryviav1.GryviaWorkspace) {
			w.Spec.Type = gryviav1.WorkspaceTypeJupyter
			w.Spec.Ports = []gryviav1.WorkspacePort{{Port: 8888}}
		}),
		"unknown type": newWS("j", func(w *gryviav1.GryviaWorkspace) { w.Spec.Type = "emacs" }),
	}
	cases["relative mount"].Spec.MountPath = "data"
	for name, ws := range cases {
		t.Run(name, func(t *testing.T) {
			c := mlClient(ws)
			reconcileOnce(t, newWSReconciler(c, newClock()), "ns", ws.Name)
			got := getWS(t, c, ws.Name)
			if got.Status.Phase != "Failed" {
				t.Errorf("phase %q message %q", got.Status.Phase, got.Status.Message)
			}
			if mlObjectExists(c, "ns", ws.Name+"-workspace", &corev1.Pod{}) {
				t.Error("an invalid workspace must not create a pod")
			}
		})
	}
}
