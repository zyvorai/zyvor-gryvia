// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

//! The cost estimate of `gryvia submit --dry-run`: POST /api/estimate on the gateway, printed to stderr so
//! the YAML on stdout can still be piped to kubectl. A missing price or an unreported figure is said in
//! words, never printed as 0.

use serde_json::{json, Value};

use crate::gateway::GatewayClient;

/// Only the fields the estimate needs: env values and commands never leave the machine.
pub fn request_body(job: &Value, namespace: Option<&str>) -> Value {
    let mut spec = serde_json::Map::new();
    for key in [
        "gpus",
        "gpuType",
        "timeout",
        "type",
        "migProfile",
        "distributed",
    ] {
        if let Some(v) = job["spec"].get(key) {
            spec.insert(key.to_string(), v.clone());
        }
    }
    let mut annotations = serde_json::Map::new();
    for key in ["gryvia.io/gpu-share", "gryvia.io/gpu-memory"] {
        if let Some(v) = job["metadata"]["annotations"].get(key) {
            annotations.insert(key.to_string(), v.clone());
        }
    }
    let mut body = json!({ "kind": "job", "spec": spec, "annotations": annotations });
    if let Some(ns) = namespace {
        body["namespace"] = json!(ns);
    }
    body
}

fn amount(v: f64, unit: &str) -> String {
    format!("{v:.2} {unit}")
}

pub fn lines(e: &Value) -> Vec<String> {
    let mut out = Vec::new();
    let price = &e["price"];
    let currency = price["currency"].as_str().unwrap_or("USD");
    match (price["status"].as_str(), e["perHour"].as_f64()) {
        (Some("priced"), Some(rate)) => out.push(format!(
            "cost: {} per hour (SKU {})",
            amount(rate, currency),
            price["sku"].as_str().unwrap_or("?")
        )),
        (status, _) => out.push(format!(
            "cost: {}: {}",
            if status == Some("unavailable") {
                "price unavailable"
            } else {
                "no price"
            },
            price["reason"].as_str().unwrap_or("none is configured")
        )),
    }
    if let Some(total) = e["total"].as_f64() {
        out.push(format!(
            "cost: {} if it runs for the whole timeout",
            amount(total, currency)
        ));
    }
    for b in e["budgets"].as_array().into_iter().flatten() {
        let unit = b["unit"].as_str().unwrap_or("USD");
        let name = b["name"].as_str().unwrap_or("?");
        let limit = b["limit"].as_f64().unwrap_or_default();
        let kind = if b["hard"].as_bool() == Some(true) {
            "hard"
        } else {
            "soft"
        };
        let mut line = match b["remaining"].as_f64() {
            Some(left) => format!(
                "budget: {name} ({kind}): {} left of {}",
                amount(left, unit),
                amount(limit, unit)
            ),
            None => format!(
                "budget: {name} ({kind}): {} limit, spend not reported yet",
                amount(limit, unit)
            ),
        };
        if b["exceeds"].as_bool() == Some(true) {
            line.push_str("; this would exceed it");
        }
        out.push(line);
    }
    if e["budgetsAvailable"].as_bool() == Some(false) {
        out.push("budget: could not be read".to_string());
    }
    for q in e["quotas"].as_array().into_iter().flatten() {
        let name = q["name"].as_str().unwrap_or("?");
        let limit = q["limitGpus"].as_i64().unwrap_or_default();
        let mut line = match q["headroomGpus"].as_i64() {
            Some(free) => format!("quota: {name}: {free} of {limit} GPUs free"),
            None => format!("quota: {name}: limit {limit} GPUs, current use unknown"),
        };
        if q["exceeds"].as_bool() == Some(true) {
            line.push_str("; this request does not fit");
        }
        out.push(line);
    }
    if e["quotasAvailable"].as_bool() == Some(false) {
        out.push("quota: could not be read".to_string());
    }
    for n in e["notes"].as_array().into_iter().flatten() {
        if let Some(n) = n.as_str() {
            out.push(format!("note: {n}"));
        }
    }
    out
}

/// Prints the estimate of one job to stderr. Never fails the dry run.
pub async fn print(gateway: Option<&GatewayClient>, job: &Value, namespace: Option<&str>) {
    let Some(gw) = gateway else {
        eprintln!(
            "cost: not estimated (prices and budgets come from the gateway: set --gateway or \
             GRYVIA_GATEWAY_URL)"
        );
        return;
    };
    match gw
        .post_json("/api/estimate", &request_body(job, namespace))
        .await
    {
        Ok(e) => lines(&e).iter().for_each(|l| eprintln!("{l}")),
        Err(err) => eprintln!("cost: estimate unavailable: {err}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sends_no_env_or_command() {
        let job = json!({"spec": {"gpus": 2, "env": [{"name": "TOKEN", "value": "s"}], "command": ["x"]}});
        let body = request_body(&job, Some("tenant-a"));
        assert_eq!(body["spec"], json!({"gpus": 2}));
        assert_eq!(body["namespace"], "tenant-a");
    }

    #[test]
    fn no_price_and_unknown_spend_are_words() {
        let out = lines(&json!({
            "price": {"status": "no-price", "reason": "no price is configured for GPU type H100"},
            "perHour": null, "total": null,
            "budgets": [{"name": "team", "unit": "USD", "limit": 10.0, "remaining": null, "hard": true}],
            "budgetsAvailable": true, "quotas": [], "quotasAvailable": true, "notes": []
        }));
        assert_eq!(
            out,
            vec![
                "cost: no price: no price is configured for GPU type H100",
                "budget: team (hard): 10.00 USD limit, spend not reported yet",
            ]
        );
    }
}
