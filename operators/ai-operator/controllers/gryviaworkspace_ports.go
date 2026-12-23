// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package controllers

import (
	"fmt"
	"regexp"
	"strings"

	corev1 "k8s.io/api/core/v1"
	networkingv1 "k8s.io/api/networking/v1"
	"k8s.io/apimachinery/pkg/util/intstr"

	gryviav1 "github.com/zyvorai/gryvia/operators/ai-operator/api/v1"
)

var portNameRE = regexp.MustCompile(`^[a-z0-9]([-a-z0-9]*[a-z0-9])?$`)

// maxWorkspacePorts bounds spec.ports (also enforced by the CRD schema).
const maxWorkspacePorts = 16

// WorkspacePortPathPrefix is the gateway path of an extra port, with the trailing slash.
func WorkspacePortPathPrefix(namespace, name string, port int32) string {
	return fmt.Sprintf("/wsp/%s/%s/%d/", namespace, name, port)
}

// resolvedPorts returns spec.ports with default names filled in.
func resolvedPorts(ws *gryviav1.GryviaWorkspace) []gryviav1.WorkspacePort {
	out := make([]gryviav1.WorkspacePort, 0, len(ws.Spec.Ports))
	for _, p := range ws.Spec.Ports {
		if p.Name == "" {
			p.Name = fmt.Sprintf("p%d", p.Port)
		}
		out = append(out, p)
	}
	return out
}

// extraPorts are the exposed ports besides the main one: all of spec.ports for jupyter and vscode (whose main
// port is fixed), and everything after the first entry for an app.
func extraPorts(ws *gryviav1.GryviaWorkspace) []gryviav1.WorkspacePort {
	all := resolvedPorts(ws)
	if ws.Spec.Type == gryviav1.WorkspaceTypeApp && len(all) > 0 {
		return all[1:]
	}
	return all
}

// validateWorkspace reports a spec the user has to fix.
func validateWorkspace(ws *gryviav1.GryviaWorkspace) error {
	switch ws.Spec.Type {
	case gryviav1.WorkspaceTypeJupyter, gryviav1.WorkspaceTypeVSCode, gryviav1.WorkspaceTypeApp:
	default:
		return fmt.Errorf("unknown workspace type %q (jupyter, vscode or app)", ws.Spec.Type)
	}
	if ws.Spec.Type == gryviav1.WorkspaceTypeApp {
		if ws.Spec.Image == "" {
			return fmt.Errorf("type app needs spec.image")
		}
		if len(ws.Spec.Ports) == 0 {
			return fmt.Errorf("type app needs at least one entry in spec.ports (the first is the main port)")
		}
	}
	if len(ws.Spec.Ports) > maxWorkspacePorts {
		return fmt.Errorf("at most %d ports can be exposed", maxWorkspacePorts)
	}
	if mp := ws.Spec.MountPath; mp != "" && (!strings.HasPrefix(mp, "/") || strings.Contains(mp, "..")) {
		return fmt.Errorf("mountPath %q must be an absolute path", mp)
	}
	if rp := ws.Spec.ReadinessPath; rp != "" && !strings.HasPrefix(rp, "/") {
		return fmt.Errorf("readinessPath %q must start with /", rp)
	}
	numbers := map[int32]bool{}
	names := map[string]bool{"http": true}
	if ws.Spec.Type != gryviav1.WorkspaceTypeApp {
		numbers[workspacePort(ws)] = true
	}
	for _, p := range resolvedPorts(ws) {
		if p.Port < 1 || p.Port > 65535 {
			return fmt.Errorf("port %d is out of range", p.Port)
		}
		if len(p.Name) > 15 || !portNameRE.MatchString(p.Name) {
			return fmt.Errorf("port name %q must be a DNS label of at most 15 characters", p.Name)
		}
		if numbers[p.Port] {
			return fmt.Errorf("port %d is listed twice or is the workspace's own port", p.Port)
		}
		if names[p.Name] {
			return fmt.Errorf("port name %q is used twice (\"http\" is reserved)", p.Name)
		}
		numbers[p.Port] = true
		names[p.Name] = true
	}
	return nil
}

// servicePorts is the Service port list: "http" for the main port, then one entry per extra port.
func servicePorts(ws *gryviav1.GryviaWorkspace) []corev1.ServicePort {
	ports := []corev1.ServicePort{{
		Name: "http", Port: workspacePort(ws), TargetPort: intstr.FromString("http"), Protocol: corev1.ProtocolTCP,
	}}
	for _, p := range extraPorts(ws) {
		ports = append(ports, corev1.ServicePort{
			Name: p.Name, Port: p.Port, TargetPort: intstr.FromInt32(p.Port), Protocol: corev1.ProtocolTCP,
		})
	}
	return ports
}

// containerPorts declares the extra ports on the container (informational; the Service targets numbers).
func containerPorts(ws *gryviav1.GryviaWorkspace) []corev1.ContainerPort {
	var out []corev1.ContainerPort
	for _, p := range extraPorts(ws) {
		out = append(out, corev1.ContainerPort{Name: p.Name, ContainerPort: p.Port, Protocol: corev1.ProtocolTCP})
	}
	return out
}

func samePorts(a, b []corev1.ServicePort) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i].Name != b[i].Name || a[i].Port != b[i].Port || a[i].TargetPort != b[i].TargetPort || a[i].Protocol != b[i].Protocol {
			return false
		}
	}
	return true
}

// networkPolicyPorts admits the main port and every extra port.
func networkPolicyPorts(ws *gryviav1.GryviaWorkspace) []networkingv1.NetworkPolicyPort {
	out := tcpPort(int(workspacePort(ws)))
	for _, p := range extraPorts(ws) {
		out = append(out, tcpPort(int(p.Port))...)
	}
	return out
}

// portStatuses lists every exposed port with the address it is reached at.
func (r *GryviaWorkspaceReconciler) portStatuses(ws *gryviav1.GryviaWorkspace) []gryviav1.WorkspacePortStatus {
	out := []gryviav1.WorkspacePortStatus{{
		Name: "http", Port: workspacePort(ws), Primary: true, URL: r.browserURL(ws),
	}}
	if ws.Spec.Type == gryviav1.WorkspaceTypeApp && len(ws.Spec.Ports) > 0 && ws.Spec.Ports[0].Name != "" {
		out[0].Name = ws.Spec.Ports[0].Name
	}
	for _, p := range extraPorts(ws) {
		url := fmt.Sprintf("http://%s.%s.svc.cluster.local:%d", workspaceChildName(ws), ws.Namespace, p.Port)
		if r.proxied() {
			url = strings.TrimRight(r.Proxy.PublicURL, "/") + WorkspacePortPathPrefix(ws.Namespace, ws.Name, p.Port)
		}
		out = append(out, gryviav1.WorkspacePortStatus{Name: p.Name, Port: p.Port, URL: url})
	}
	return out
}
