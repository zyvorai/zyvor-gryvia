// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package disaggregate

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/url"
	"regexp"
	"strings"
)

const (
	maxPools          = 32
	maxWorkers        = 128
	maxWorkersPerPool = 32
	maxLinksPerPool   = 512
	maxTokens         = 1 << 24
	maxKVBytes        = 1 << 50
)

var identifier = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$`)

// Scope identifies one private published model and immutable worker revision.
type Scope struct {
	Namespace string `json:"namespace"`
	Pool      string `json:"pool"`
	Model     string `json:"model"`
	Revision  string `json:"revision"`
}

type WorkerConfig struct {
	ID              string `json:"id"`
	Role            string `json:"role"`
	URL             string `json:"url"`
	AllowHTTP       bool   `json:"allowHTTP,omitempty"`
	TokenCapacity   int64  `json:"tokenCapacity"`
	KVCapacityBytes int64  `json:"kvCapacityBytes"`
	MaxInflight     int64  `json:"maxInflight"`
}

type LinkConfig struct {
	From           string  `json:"from"`
	To             string  `json:"to"`
	Transport      string  `json:"transport"`
	BytesPerSecond float64 `json:"bytesPerSecond"`
	LatencyMillis  float64 `json:"latencyMillis"`
}

type PoolConfig struct {
	Scope
	ServedModel            string         `json:"servedModel"`
	KVBytesPerToken        int64          `json:"kvBytesPerToken"`
	TemplateOverheadTokens int64          `json:"templateOverheadTokens,omitempty"`
	MaxQueueTransferMillis float64        `json:"maxQueueTransferMillis"`
	RequireRDMA            bool           `json:"requireRDMA,omitempty"`
	LeaseSeconds           int64          `json:"leaseSeconds,omitempty"`
	Workers                []WorkerConfig `json:"workers"`
	Links                  []LinkConfig   `json:"links"`
}

type Config struct {
	Pools []PoolConfig `json:"pools"`
}

func ParseConfig(raw []byte) (Config, error) {
	var cfg Config
	if len(raw) > 1<<20 {
		return cfg, fmt.Errorf("disaggregation configuration exceeds 1 MiB")
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&cfg); err != nil {
		return cfg, fmt.Errorf("invalid disaggregation configuration: %w", err)
	}
	if err := dec.Decode(new(interface{})); err != io.EOF {
		return cfg, fmt.Errorf("unexpected trailing disaggregation configuration")
	}
	return cfg, validateConfig(cfg)
}

func validateConfig(cfg Config) error {
	if len(cfg.Pools) == 0 || len(cfg.Pools) > maxPools {
		return fmt.Errorf("disaggregation requires 1–%d pools", maxPools)
	}
	seen := map[Scope]bool{}
	endpoints := map[string]bool{}
	workers := 0
	for _, p := range cfg.Pools {
		if seen[p.Scope] || !identifier.MatchString(p.Namespace) || !identifier.MatchString(p.Pool) ||
			!identifier.MatchString(p.Model) || !identifier.MatchString(p.Revision) || p.ServedModel == "" ||
			len(p.ServedModel) > 512 || p.KVBytesPerToken < 1 || p.KVBytesPerToken > 1<<30 ||
			p.TemplateOverheadTokens < 0 || p.TemplateOverheadTokens > maxTokens ||
			!valid(p.MaxQueueTransferMillis) || p.MaxQueueTransferMillis <= 0 || p.MaxQueueTransferMillis > 600000 ||
			(p.LeaseSeconds != 0 && (p.LeaseSeconds < 30 || p.LeaseSeconds > 3600)) {
			return fmt.Errorf("invalid or repeated disaggregation pool")
		}
		seen[p.Scope] = true
		workers += len(p.Workers)
		if workers > maxWorkers || len(p.Workers) < 2 || len(p.Workers) > maxWorkersPerPool ||
			len(p.Links) < 1 || len(p.Links) > maxLinksPerPool {
			return fmt.Errorf("pool %s: worker/link inventory out of bounds", p.Pool)
		}
		roles := map[string]string{}
		for _, w := range p.Workers {
			u, err := url.Parse(w.URL)
			if err != nil || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" ||
				(u.Scheme != "https" && (u.Scheme != "http" || !w.AllowHTTP)) ||
				(u.Path != "" && u.Path != "/") || u.RawPath != "" {
				return fmt.Errorf("pool %s: worker endpoint must be an administrator-approved HTTPS origin (HTTP opt-in)", p.Pool)
			}
			origin := strings.ToLower(u.Scheme + "://" + u.Host)
			if endpoints[origin] || roles[w.ID] != "" || !identifier.MatchString(w.ID) ||
				(w.Role != "prefill" && w.Role != "decode") || w.TokenCapacity <= 0 || w.TokenCapacity > maxTokens ||
				w.KVCapacityBytes <= 0 || w.KVCapacityBytes > maxKVBytes || w.MaxInflight <= 0 || w.MaxInflight > 1024 {
				return fmt.Errorf("pool %s: invalid worker capacity, identity or duplicate endpoint", p.Pool)
			}
			endpoints[origin] = true
			roles[w.ID] = w.Role
		}
		links := map[[2]string]bool{}
		eligible := false
		for _, l := range p.Links {
			key := [2]string{l.From, l.To}
			if links[key] || roles[l.From] != "prefill" || roles[l.To] != "decode" ||
				(l.Transport != "rdma" && l.Transport != "tcp") ||
				!valid(l.BytesPerSecond) || l.BytesPerSecond <= 0 || l.BytesPerSecond > math.MaxFloat32 ||
				!valid(l.LatencyMillis) || l.LatencyMillis > 600000 {
				return fmt.Errorf("pool %s: invalid prefill/decode link", p.Pool)
			}
			links[key] = true
			eligible = eligible || !p.RequireRDMA || l.Transport == "rdma"
		}
		if !eligible {
			return fmt.Errorf("pool %s: no permitted transfer link", p.Pool)
		}
	}
	return nil
}
