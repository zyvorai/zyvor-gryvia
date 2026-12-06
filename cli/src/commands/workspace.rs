// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

//! `gryvia workspace list|get|create|delete|new|pause|resume|open`: GryviaWorkspace objects (namespaced), the
//! Jupyter and VS Code environments the ai-operator runs. `open` asks the api-gateway for a short-lived launch link
//! (POST /api/workspaces/{name}/open, workspaceProxy in the Helm chart) and opens it in the browser.

use anyhow::{bail, Context, Result};
use kube::api::{Patch, PatchParams, PostParams};
use kube::core::DynamicObject;
use serde_json::{json, Value};

use crate::client::GryviaClient;
use crate::commands::crd::{self, api_error, state_marker, Column, KindSpec};
use crate::gateway::{GatewayClient, GatewayConfig};

pub const WORKSPACES: KindSpec = KindSpec {
    kind: "GryviaWorkspace",
    plural: "gryviaworkspaces",
    cluster: false,
    noun: "workspace",
    title: "Workspaces",
    columns: &[
        Column {
            header: "NAME",
            ptr: "/metadata/name",
            marker: false,
        },
        Column {
            header: "TYPE",
            ptr: "/spec/type",
            marker: false,
        },
        Column {
            header: "GPUS",
            ptr: "/spec/gpuCount",
            marker: false,
        },
        Column {
            header: "PHASE",
            ptr: "/status/phase",
            marker: true,
        },
        Column {
            header: "URL",
            ptr: "/status/url",
            marker: false,
        },
    ],
    marker: state_marker,
};

/// Flags of `gryvia workspace new`.
#[derive(Debug, Clone, Default)]
pub struct NewWorkspace {
    pub name: String,
    pub ws_type: String,
    /// `PORT` or `NAME=PORT` entries.
    pub ports: Vec<String>,
    pub gpus: u32,
    pub gpu_type: Option<String>,
    pub image: Option<String>,
    pub storage: Option<String>,
    pub idle_timeout_minutes: Option<u32>,
    pub idle_pause: bool,
}

/// Parse `PORT` or `NAME=PORT` into a CRD `spec.ports` entry.
pub fn parse_port(raw: &str) -> Result<Value> {
    let (name, num) = match raw.split_once('=') {
        Some((n, p)) => (Some(n), p),
        None => (None, raw),
    };
    let port: u32 = num
        .parse()
        .ok()
        .filter(|p| (1..=65535).contains(p))
        .with_context(|| format!("--port {raw:?}: the port must be a number from 1 to 65535"))?;
    match name {
        None => Ok(json!({ "port": port })),
        Some(n) => {
            let ok = !n.is_empty()
                && n.len() <= 15
                && n.chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
                && !n.starts_with('-')
                && !n.ends_with('-');
            if !ok {
                bail!(
                    "--port {raw:?}: the name is at most 15 lowercase letters, digits or hyphens"
                );
            }
            Ok(json!({ "name": n, "port": port }))
        }
    }
}

pub fn build_workspace(w: &NewWorkspace, namespace: &str) -> Result<Value> {
    if !matches!(w.ws_type.as_str(), "jupyter" | "vscode" | "app") {
        bail!("--type is jupyter, vscode or app");
    }
    if w.ws_type == "app" && (w.image.is_none() || w.ports.is_empty()) {
        bail!("--type app needs --image and at least one --port");
    }
    if w.idle_pause && w.idle_timeout_minutes.is_none() {
        bail!("--idle-pause needs --idle-timeout");
    }
    let mut spec = json!({ "type": w.ws_type });
    if w.gpus > 0 {
        spec["gpuCount"] = json!(w.gpus);
    }
    if let Some(t) = &w.gpu_type {
        spec["gpuType"] = json!(t);
    }
    if let Some(i) = &w.image {
        spec["image"] = json!(i);
    }
    if let Some(s) = &w.storage {
        spec["storage"] = json!(s);
    }
    if !w.ports.is_empty() {
        let ports = w
            .ports
            .iter()
            .map(|p| parse_port(p))
            .collect::<Result<Vec<_>>>()?;
        spec["ports"] = Value::Array(ports);
    }
    if let Some(m) = w.idle_timeout_minutes {
        spec["idleTimeoutMinutes"] = json!(m);
    }
    let mut metadata = json!({ "name": w.name, "namespace": namespace });
    if w.idle_pause {
        metadata["annotations"] = json!({ "gryvia.io/idle-action": "pause" });
    }
    Ok(json!({
        "apiVersion": "gryvia.io/v1alpha1",
        "kind": "GryviaWorkspace",
        "metadata": metadata,
        "spec": spec,
    }))
}

pub async fn new(client: &GryviaClient, w: &NewWorkspace) -> Result<()> {
    let obj: DynamicObject = serde_json::from_value(build_workspace(w, client.namespace())?)
        .context("Invalid GryviaWorkspace")?;
    crd::api(client, &WORKSPACES)
        .create(&PostParams::default(), &obj)
        .await
        .map_err(|e| api_error(&format!("Failed to create workspace {}", w.name), e))?;
    println!(
        "Workspace {} created. When it is Running: gryvia workspace open {}",
        w.name, w.name
    );
    Ok(())
}

/// Resolve the workspace pod name from status (or the conventional name).
fn pod_name_of(ws: &Value, name: &str) -> String {
    ws.pointer("/status/podName")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| format!("{name}-workspace"))
}

async fn get_workspace(client: &GryviaClient, name: &str) -> Result<Value> {
    let obj = crd::api(client, &WORKSPACES)
        .get(name)
        .await
        .map_err(|e| api_error(&format!("Failed to get workspace {name}"), e))?;
    serde_json::to_value(obj).context("serialize workspace")
}

/// `kubectl exec -it` into the workspace container (requires kubectl on PATH).
pub async fn ssh(client: &GryviaClient, name: &str, command: Option<Vec<String>>) -> Result<()> {
    let ws = get_workspace(client, name).await?;
    let ns = client.namespace();
    let pod = pod_name_of(&ws, name);
    let patch = json!({
        "metadata": {
            "annotations": {
                "gryvia.io/last-activity": chrono::Utc::now().to_rfc3339()
            }
        }
    });
    let _ = crd::api(client, &WORKSPACES)
        .patch(name, &PatchParams::default(), &Patch::Merge(&patch))
        .await;

    let mut args = vec![
        "exec".into(),
        "-it".into(),
        "-n".into(),
        ns.to_string(),
        pod.clone(),
        "-c".into(),
        "workspace".into(),
        "--".into(),
    ];
    if let Some(cmd) = command {
        if cmd.is_empty() {
            args.push("bash".into());
            args.push("-l".into());
        } else {
            args.extend(cmd);
        }
    } else {
        args.push("bash".into());
        args.push("-l".into());
    }
    let status = std::process::Command::new("kubectl")
        .args(&args)
        .status()
        .context("kubectl exec failed (is kubectl on PATH?)")?;
    if !status.success() {
        bail!("kubectl exec exited with {status}");
    }
    Ok(())
}

/// Copy a local path into the workspace `/workspace` directory via `kubectl cp`.
pub async fn sync(
    client: &GryviaClient,
    name: &str,
    local_path: &str,
    remote_subdir: Option<&str>,
) -> Result<()> {
    let ws = get_workspace(client, name).await?;
    let ns = client.namespace();
    let pod = pod_name_of(&ws, name);
    let dest = match remote_subdir {
        Some(s) if !s.is_empty() => format!("{ns}/{pod}:/workspace/{s}"),
        _ => format!("{ns}/{pod}:/workspace/"),
    };
    let patch = json!({
        "metadata": {
            "annotations": {
                "gryvia.io/last-activity": chrono::Utc::now().to_rfc3339()
            }
        }
    });
    let _ = crd::api(client, &WORKSPACES)
        .patch(name, &PatchParams::default(), &Patch::Merge(&patch))
        .await;

    let status = std::process::Command::new("kubectl")
        .args(["cp", local_path, &dest, "-c", "workspace"])
        .status()
        .context("kubectl cp failed (is kubectl on PATH?)")?;
    if !status.success() {
        bail!("kubectl cp exited with {status}");
    }
    println!("Synced {local_path} → {dest}");
    Ok(())
}

pub async fn set_paused(client: &GryviaClient, name: &str, paused: bool) -> Result<()> {
    let patch = json!({ "spec": { "paused": paused } });
    crd::api(client, &WORKSPACES)
        .patch(name, &PatchParams::default(), &Patch::Merge(&patch))
        .await
        .map_err(|e| api_error(&format!("Failed to update workspace {name}"), e))?;
    if paused {
        println!("Pausing workspace {name}; its storage is kept. Resume it with: gryvia workspace resume {name}");
    } else {
        println!("Resuming workspace {name}; open it when Running: gryvia workspace open {name}");
    }
    Ok(())
}

/// The launch URL from the gateway's reply, made absolute against the gateway when it is a path.
pub fn launch_url(base_url: &str, reply: &Value) -> Result<String> {
    let url = reply
        .get("url")
        .and_then(Value::as_str)
        .context("the gateway did not return a launch URL")?;
    if url.starts_with("https://") || url.starts_with("http://") {
        Ok(url.to_string())
    } else if url.starts_with('/') {
        Ok(format!("{}{}", base_url.trim_end_matches('/'), url))
    } else {
        bail!("unexpected launch URL from the gateway")
    }
}

/// Print the exposed ports of a workspace from its status.
pub async fn ports(client: &GryviaClient, name: &str) -> Result<()> {
    let ws = get_workspace(client, name).await?;
    print!("{}", format_ports(&ws));
    Ok(())
}

/// A table of `status.ports`: name, port, whether it is the main one and the URL.
pub fn format_ports(ws: &Value) -> String {
    let list = ws
        .pointer("/status/ports")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    if list.is_empty() {
        return "No ports reported yet (the operator fills status.ports once the workspace is reconciled).\n".into();
    }
    let mut out = format!("{:<16} {:<6} {:<8} URL\n", "NAME", "PORT", "MAIN");
    for p in &list {
        out.push_str(&format!(
            "{:<16} {:<6} {:<8} {}\n",
            p.get("name").and_then(Value::as_str).unwrap_or("-"),
            p.get("port").and_then(Value::as_u64).unwrap_or(0),
            if p.get("primary").and_then(Value::as_bool).unwrap_or(false) {
                "yes"
            } else {
                ""
            },
            p.get("url").and_then(Value::as_str).unwrap_or("-"),
        ));
    }
    out
}

/// Recent log lines through the gateway (`GET /api/workspaces/{name}/logs`).
pub async fn logs(gateway: Option<GatewayConfig>, name: &str, tail: u32) -> Result<()> {
    let Some(cfg) = gateway else {
        bail!("gryvia workspace logs goes through the api-gateway: set --gateway or GRYVIA_GATEWAY_URL (and GRYVIA_API_KEY)");
    };
    let reply = GatewayClient::new(cfg)
        .get_json(&format!("/api/workspaces/{name}/logs?tail={tail}"))
        .await?;
    print!("{}", format_logs(&reply));
    Ok(())
}

pub fn format_logs(reply: &Value) -> String {
    let mut out = String::new();
    if let Some(lines) = reply.get("lines").and_then(Value::as_array) {
        for l in lines.iter().filter_map(Value::as_str) {
            out.push_str(l);
            out.push('\n');
        }
    }
    if let Some(m) = reply.get("message").and_then(Value::as_str) {
        out.push_str(&format!("({m})\n"));
    }
    out
}

pub async fn open(
    gateway: Option<GatewayConfig>,
    name: &str,
    port: Option<u16>,
    print_only: bool,
) -> Result<()> {
    let Some(cfg) = gateway else {
        bail!("gryvia workspace open goes through the api-gateway: set --gateway or GRYVIA_GATEWAY_URL (and GRYVIA_API_KEY)");
    };
    let base = cfg.base_url.clone();
    let reply = GatewayClient::new(cfg)
        .post_json(&open_path(name, port), &json!({}))
        .await?;
    let url = launch_url(&base, &reply)?;
    if print_only || open_browser(&url).is_err() {
        println!("{url}");
        eprintln!("The link signs in whoever opens it within two minutes; do not share it.");
        return Ok(());
    }
    println!("Opened workspace {name} in your browser.");
    Ok(())
}

fn open_path(name: &str, port: Option<u16>) -> String {
    match port {
        Some(p) => format!("/api/workspaces/{name}/ports/{p}/open"),
        None => format!("/api/workspaces/{name}/open"),
    }
}

fn open_browser(url: &str) -> std::io::Result<()> {
    #[cfg(target_os = "macos")]
    let mut cmd = std::process::Command::new("open");
    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = std::process::Command::new("cmd");
        c.args(["/C", "start", ""]);
        c
    };
    #[cfg(all(not(target_os = "macos"), not(target_os = "windows")))]
    let mut cmd = std::process::Command::new("xdg-open");
    let status = cmd
        .arg(url)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()?;
    if status.success() {
        Ok(())
    } else {
        Err(std::io::Error::other("browser opener failed"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ws(name: &str) -> NewWorkspace {
        NewWorkspace {
            name: name.into(),
            ws_type: "jupyter".into(),
            ..Default::default()
        }
    }

    #[test]
    fn workspace_matches_the_crd() {
        let crd: serde_yaml::Value = serde_yaml::from_str(include_str!(
            "../../../crds/gryvia.io_gryviaworkspaces.yaml"
        ))
        .unwrap();
        let props = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"]
            ["properties"]
            .as_mapping()
            .unwrap();
        let mut w = ws("nb");
        w.gpus = 1;
        w.gpu_type = Some("A100".into());
        w.image = Some("my/nb:1".into());
        w.storage = Some("50Gi".into());
        w.idle_timeout_minutes = Some(60);
        w.idle_pause = true;
        let out = build_workspace(&w, "ml").unwrap();
        for key in out["spec"].as_object().unwrap().keys() {
            assert!(
                props.contains_key(key.as_str()),
                "spec.{key} is not in the CRD"
            );
        }
        assert_eq!(out["spec"]["gpuCount"], 1);
        assert_eq!(out["metadata"]["namespace"], "ml");
        assert_eq!(
            out["metadata"]["annotations"]["gryvia.io/idle-action"],
            "pause"
        );
    }

    #[test]
    fn cpu_workspace_is_minimal() {
        let out = build_workspace(&ws("nb"), "ml").unwrap();
        assert_eq!(out["spec"], json!({"type": "jupyter"}));
        assert!(out["metadata"].get("annotations").is_none());
    }

    #[test]
    fn rejects_bad_flags() {
        let mut w = ws("nb");
        w.ws_type = "emacs".into();
        assert!(build_workspace(&w, "ml").is_err());
        let mut w = ws("nb");
        w.idle_pause = true;
        assert!(build_workspace(&w, "ml").is_err());
    }

    #[test]
    fn app_workspace_with_ports_matches_the_crd() {
        let crd: serde_yaml::Value = serde_yaml::from_str(include_str!(
            "../../../crds/gryvia.io_gryviaworkspaces.yaml"
        ))
        .unwrap();
        let props = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"]
            ["properties"]
            .as_mapping()
            .unwrap();
        let mut w = ws("chat");
        w.ws_type = "app".into();
        w.image = Some("example/app:1".into());
        w.ports = vec!["web=3000".into(), "9090".into()];
        let out = build_workspace(&w, "ml").unwrap();
        for key in out["spec"].as_object().unwrap().keys() {
            assert!(
                props.contains_key(key.as_str()),
                "spec.{key} is not in the CRD"
            );
        }
        assert_eq!(
            out["spec"]["ports"],
            json!([{"name": "web", "port": 3000}, {"port": 9090}])
        );
    }

    #[test]
    fn app_needs_image_and_port_and_ports_are_validated() {
        let mut w = ws("chat");
        w.ws_type = "app".into();
        assert!(build_workspace(&w, "ml").is_err());
        w.image = Some("x".into());
        assert!(build_workspace(&w, "ml").is_err());
        for bad in [
            "0",
            "70000",
            "abc",
            "=80",
            "Web=80",
            "-a=80",
            "averyveryverylongname=80",
            "a=b",
        ] {
            assert!(parse_port(bad).is_err(), "{bad}");
        }
        assert_eq!(
            parse_port("tb=6006").unwrap(),
            json!({"name": "tb", "port": 6006})
        );
    }

    #[test]
    fn open_paths_and_output_formats() {
        assert_eq!(open_path("nb", None), "/api/workspaces/nb/open");
        assert_eq!(
            open_path("nb", Some(9090)),
            "/api/workspaces/nb/ports/9090/open"
        );
        let ws = json!({"status": {"ports": [
            {"name": "web", "port": 3000, "primary": true, "url": "https://g/ws/ml/chat/"},
            {"name": "api", "port": 11434, "url": "https://g/wsp/ml/chat/11434/"}]}});
        let t = format_ports(&ws);
        assert!(
            t.contains("web") && t.contains("yes") && t.contains("https://g/wsp/ml/chat/11434/"),
            "{t}"
        );
        assert!(format_ports(&json!({})).contains("No ports reported"));
        let l =
            format_logs(&json!({"lines": ["a", "b"], "message": "container is not running yet"}));
        assert_eq!(l, "a\nb\n(container is not running yet)\n");
    }

    #[test]
    fn launch_urls() {
        let abs = json!({"url": "https://g.example.com/ws/ml/nb/?gryvia_launch=t"});
        assert_eq!(
            launch_url("https://api.example.com", &abs).unwrap(),
            "https://g.example.com/ws/ml/nb/?gryvia_launch=t"
        );
        let rel = json!({"url": "/ws/ml/nb/?gryvia_launch=t"});
        assert_eq!(
            launch_url("https://localhost:8443/", &rel).unwrap(),
            "https://localhost:8443/ws/ml/nb/?gryvia_launch=t"
        );
        assert!(launch_url("https://x", &json!({"url": "javascript:alert(1)"})).is_err());
        assert!(launch_url("https://x", &json!({})).is_err());
    }

    #[tokio::test]
    async fn open_needs_a_gateway() {
        let err = open(None, "nb", None, true).await.unwrap_err();
        assert!(err.to_string().contains("GRYVIA_GATEWAY_URL"), "{err}");
    }
}
