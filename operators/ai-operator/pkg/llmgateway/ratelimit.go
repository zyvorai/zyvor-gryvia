// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"math"
	"slices"
	"time"
)

// RateDecision is the answer of a RateLimiter. When OK is false, Quota names the GryviaQuota, Limit is "requests"
// or "tokens", PerMinute its configured value and RetryAfter how long until a request can pass.
type RateDecision struct {
	OK         bool
	Quota      string
	Limit      string
	PerMinute  int64
	RetryAfter time.Duration
}

// RateLimiter enforces per-minute limits. A QuotaChecker that also implements it is rate limited.
type RateLimiter interface {
	Allow(ns string, now time.Time) RateDecision
}

type rateRule struct {
	name       string
	namespaces []string
	rpm, tpm   int64
}

// bucket of a token-bucket limit: level refills at the per-minute rate up to capacity. The token bucket of a quota
// is charged after a response (its size is not known before), so it may go below zero; requests then wait.
type tokenBucket struct {
	level float64
	last  time.Time
}

type rateState struct{ requests, tokens tokenBucket }

// perSecond and capacity of this replica's share of a per-minute limit. A replica holds at least one request, so a
// limit smaller than the replica count allows a burst of one request per replica.
func share(perMinute int64, replicas int) (capacity, perSecond float64) {
	mine := float64(perMinute) / float64(max(replicas, 1))
	return math.Max(mine, 1), mine / 60
}

func (b *tokenBucket) refill(perMinute int64, replicas int, now time.Time) (perSecond float64) {
	capacity, perSecond := share(perMinute, replicas)
	if b.last.IsZero() {
		b.level, b.last = capacity, now
		return perSecond
	}
	if d := now.Sub(b.last).Seconds(); d > 0 {
		b.level, b.last = b.level+d*perSecond, now
	}
	b.level = math.Min(b.level, capacity)
	return perSecond
}

func wait(missing, perSecond float64) time.Duration {
	return time.Duration(math.Ceil(missing/perSecond)) * time.Second
}

// SetReplicas tells the limiter how many gateway replicas share each per-minute limit: every replica enforces an
// equal part, so together they never allow more than the limit (beyond the one-request minimum).
func (q *Quotas) SetReplicas(n int) {
	q.mu.Lock()
	defer q.mu.Unlock()
	q.replicas = n
}

// Allow takes one request from every rate limit that covers ns, or none of them when one is exhausted.
func (q *Quotas) Allow(ns string, now time.Time) RateDecision {
	q.mu.Lock()
	defer q.mu.Unlock()
	var take []*rateState
	for _, r := range q.rates {
		if !slices.Contains(r.namespaces, ns) {
			continue
		}
		s := q.rateState(r.name)
		if r.rpm > 0 {
			per := s.requests.refill(r.rpm, q.replicas, now)
			if s.requests.level < 1 {
				return RateDecision{Quota: r.name, Limit: "requests", PerMinute: r.rpm, RetryAfter: wait(1-s.requests.level, per)}
			}
			take = append(take, s)
		}
		if r.tpm > 0 {
			per := s.tokens.refill(r.tpm, q.replicas, now)
			if s.tokens.level <= 0 {
				// Wait until at least one token is available again.
				return RateDecision{Quota: r.name, Limit: "tokens", PerMinute: r.tpm, RetryAfter: wait(1-s.tokens.level, per)}
			}
		}
	}
	for _, s := range take {
		s.requests.level--
	}
	return RateDecision{OK: true}
}

func (q *Quotas) rateState(name string) *rateState {
	if q.buckets == nil {
		q.buckets = map[string]*rateState{}
	}
	s := q.buckets[name]
	if s == nil {
		s = &rateState{}
		q.buckets[name] = s
	}
	return s
}

// spend charges a finished request's tokens to the token buckets that cover ns. q.mu is held.
func (q *Quotas) spend(ns string, tokens int64, now time.Time) {
	for _, r := range q.rates {
		if r.tpm <= 0 || !slices.Contains(r.namespaces, ns) {
			continue
		}
		s := q.rateState(r.name)
		s.tokens.refill(r.tpm, q.replicas, now)
		s.tokens.level -= float64(tokens)
	}
}

// setRates replaces the rate limits, keeping the buckets of quotas that still have one. q.mu is held.
func (q *Quotas) setRates(rules []rateRule) {
	q.rates = rules
	for name := range q.buckets {
		if !slices.ContainsFunc(rules, func(r rateRule) bool { return r.name == name }) {
			delete(q.buckets, name)
		}
	}
}
