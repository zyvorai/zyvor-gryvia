// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"net/http"
	"net/url"
	"os"
	"slices"
	"strings"
	"time"
)

// Reasons a request may leave for an overflow provider.
const (
	// OverflowCold: the local model is scaled to zero or still deploying.
	OverflowCold = "cold"
	// OverflowUnavailable: the local model cannot be reached or answered 502, 503 or 504.
	OverflowUnavailable = "unavailable"
	// OverflowSaturated: the local model answered 429.
	OverflowSaturated = "saturated"
	// OverflowLatency: the local model is up but its recent latency misses a latency target.
	OverflowLatency = "latency"
)

var overflowReasons = []string{OverflowCold, OverflowUnavailable, OverflowSaturated, OverflowLatency}

// OverflowProvider is an external OpenAI-compatible endpoint that can serve some of the local models.
type OverflowProvider struct {
	Name string `json:"name"`
	// URL is the base URL without /v1, for example https://inference.partner.example.
	URL string `json:"url"`
	// APIKeyFile holds the bearer token sent to the provider; read on every request so a rotated Secret applies.
	APIKeyFile string `json:"apiKeyFile,omitempty"`
	// Region is the provider's location label that residency rules refer to.
	Region string `json:"region"`
	// Models maps a local model name to the provider's name for it.
	Models map[string]string `json:"models"`
	// CostInputPer1M and CostOutputPer1M are what the provider charges you per million tokens.
	CostInputPer1M  float64 `json:"costInputPer1M,omitempty"`
	CostOutputPer1M float64 `json:"costOutputPer1M,omitempty"`
	// AllowHTTP permits an http URL (a provider inside your own network).
	AllowHTTP bool `json:"allowHTTP,omitempty"`
}

// ResidencyRule lets the requests of some namespaces leave for providers in some regions. Without a matching rule
// nothing leaves.
type ResidencyRule struct {
	Namespaces []string `json:"namespaces"`
	// Models limits the rule to these local models; empty means every model.
	Models  []string `json:"models,omitempty"`
	Regions []string `json:"regions"`
}

// OverflowPolicy routes requests to external providers when a local model cannot serve them.
type OverflowPolicy struct {
	// Providers are tried in the order listed.
	Providers []OverflowProvider `json:"providers"`
	Allow     []ResidencyRule    `json:"allow"`
	// On lists the reasons that trigger overflow; empty means all of them.
	On []string `json:"on,omitempty"`
	// LatencyTargets steer requests away from a model (or replica) whose recent latency is over its target.
	LatencyTargets []LatencyTarget `json:"latencyTargets,omitempty"`
}

// ParseOverflowPolicy decodes and checks a policy. Unknown fields are errors: a misspelt restriction must not
// silently widen where data may go.
func ParseOverflowPolicy(raw []byte) (*OverflowPolicy, error) {
	var p OverflowPolicy
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&p); err != nil {
		return nil, fmt.Errorf("overflow policy: %w", err)
	}
	seen := map[string]bool{}
	for i, pr := range p.Providers {
		if !modelNameRE.MatchString(pr.Name) || seen[pr.Name] {
			return nil, fmt.Errorf("overflow provider %d: name %q is missing, invalid or repeated", i, pr.Name)
		}
		seen[pr.Name] = true
		u, err := url.Parse(pr.URL)
		if err != nil || u.Host == "" || u.User != nil || u.RawQuery != "" ||
			(u.Scheme != "https" && (u.Scheme != "http" || !pr.AllowHTTP)) {
			return nil, fmt.Errorf("overflow provider %s: url %q must be https (or http with allowHTTP) without credentials or query", pr.Name, pr.URL)
		}
		if pr.Region == "" || len(pr.Models) == 0 || pr.CostInputPer1M < 0 || pr.CostOutputPer1M < 0 {
			return nil, fmt.Errorf("overflow provider %s: needs a region, at least one model and non-negative costs", pr.Name)
		}
	}
	for i, r := range p.Allow {
		if len(r.Namespaces) == 0 || len(r.Regions) == 0 {
			return nil, fmt.Errorf("overflow allow rule %d: needs namespaces and regions (\"*\" for any)", i)
		}
	}
	for i, lt := range p.LatencyTargets {
		if err := lt.validate(i); err != nil {
			return nil, err
		}
	}
	for _, on := range p.On {
		if !slices.Contains(overflowReasons, on) {
			return nil, fmt.Errorf("overflow policy: unknown reason %q (cold, unavailable, saturated)", on)
		}
	}
	return &p, nil
}

func matchesAny(list []string, v string) bool {
	return slices.Contains(list, "*") || slices.Contains(list, v)
}

// eligible lists the providers that may serve model for namespace ns on the given reason, in order.
func (p *OverflowPolicy) eligible(ns, model, reason string) []OverflowProvider {
	if p == nil || (len(p.On) > 0 && !slices.Contains(p.On, reason)) {
		return nil
	}
	var out []OverflowProvider
	for _, pr := range p.Providers {
		if pr.Models[model] == "" {
			continue
		}
		if slices.ContainsFunc(p.Allow, func(r ResidencyRule) bool {
			return matchesAny(r.Namespaces, ns) && (len(r.Models) == 0 || matchesAny(r.Models, model)) &&
				matchesAny(r.Regions, pr.Region)
		}) {
			out = append(out, pr)
		}
	}
	return out
}

// overflowReason is why a local result may be retried elsewhere, or "".
func overflowReason(resp *http.Response, err error) string {
	switch {
	case err != nil:
		return OverflowUnavailable
	case resp.StatusCode == http.StatusTooManyRequests:
		return OverflowSaturated
	case resp.StatusCode == http.StatusBadGateway, resp.StatusCode == http.StatusServiceUnavailable,
		resp.StatusCode == http.StatusGatewayTimeout:
		return OverflowUnavailable
	}
	return ""
}

// overflow sends the request to the eligible providers in turn and returns the first successful reply. Any other
// reply is discarded, so the caller never sees a provider's error.
func (g *Gateway) overflow(ctx context.Context, path, accept string, body map[string]interface{}, model string,
	providers []OverflowProvider) (*http.Response, OverflowProvider, bool) {
	hc := *g.client()
	// A provider that redirects would be sending the prompt somewhere the policy does not name.
	hc.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	for _, pr := range providers {
		if ctx.Err() != nil {
			break
		}
		out := maps.Clone(body)
		out["model"] = pr.Models[model]
		raw, err := json.Marshal(out)
		if err != nil {
			break
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, strings.TrimRight(pr.URL, "/")+path, bytes.NewReader(raw))
		if err != nil {
			g.Meter.OverflowFailed(pr.Name)
			continue
		}
		req.Header.Set("Content-Type", "application/json")
		if accept != "" {
			req.Header.Set("Accept", accept)
		}
		if pr.APIKeyFile != "" {
			key, err := os.ReadFile(pr.APIKeyFile)
			if err != nil {
				g.Meter.OverflowFailed(pr.Name)
				continue
			}
			req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(key)))
		}
		resp, err := hc.Do(req)
		if err != nil {
			g.Meter.OverflowFailed(pr.Name)
			continue
		}
		if resp.StatusCode < 200 || resp.StatusCode > 299 {
			_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 64<<10))
			resp.Body.Close()
			g.Meter.OverflowFailed(pr.Name)
			continue
		}
		return resp, pr, true
	}
	return nil, OverflowProvider{}, false
}

// wake asks a scaled-to-zero service to start without holding the request, so that traffic returns to the local
// model while an overflow provider serves this one.
func (g *Gateway) wake(route Route) {
	if route.Phase != PhaseScaledToZero || g.Activator == nil {
		return
	}
	now := g.now()
	if !g.wakes.due(route.Namespace+"/"+route.Service, now, wakeEvery) {
		return
	}
	go func() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_ = g.Activator.Wake(ctx, route.Namespace, route.Service, now)
	}()
}
