// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"sync"
	"time"
)

// Defaults of the idempotency store.
const (
	DefaultIdempotencyTTL        = 24 * time.Hour
	DefaultIdempotencyMaxEntries = 10000
	// idempotencyMaxReply is the largest reply kept for replay; a bigger one is not stored.
	idempotencyMaxReply = 4 << 20
	// idempotencyMaxBytes bounds the memory of all stored replies together.
	idempotencyMaxBytes = 256 << 20
	maxIdempotencyKey   = 255
)

// storedReply is a finished reply kept for replay.
type storedReply struct {
	status      int
	contentType string
	headers     http.Header
	body        []byte
}

type idemEntry struct {
	fingerprint string
	expires     time.Time
	// reply is nil while the first request is running, or when its reply was too large to keep (tooLarge).
	reply    *storedReply
	tooLarge bool
}

// IdempotencyStore remembers the replies of requests that carried an Idempotency-Key, per key namespace, in memory.
// It is per replica: a retry that reaches another replica is executed again. Retention is bounded by a TTL, a
// number of entries and a total size.
type IdempotencyStore struct {
	TTL        time.Duration
	MaxEntries int

	mu      sync.Mutex
	entries map[string]*idemEntry
	bytes   int64
}

// NewIdempotencyStore returns a store; zero values select the defaults.
func NewIdempotencyStore(ttl time.Duration, maxEntries int) *IdempotencyStore {
	if ttl <= 0 {
		ttl = DefaultIdempotencyTTL
	}
	if maxEntries <= 0 {
		maxEntries = DefaultIdempotencyMaxEntries
	}
	return &IdempotencyStore{TTL: ttl, MaxEntries: maxEntries, entries: map[string]*idemEntry{}}
}

// Outcomes of begin.
type idemState int

const (
	idemNew      idemState = iota // the caller runs the request and must finish or abandon it
	idemReplay                    // reply holds the stored response
	idemConflict                  // the key was used with a different request
	idemInFlight                  // the first request has not finished
	idemUnstored                  // the first request finished but its reply was too large to keep
)

func idemID(namespace, key string) string { return namespace + "\x00" + key }

// begin looks the key up; for idemNew it reserves it.
func (s *IdempotencyStore) begin(namespace, key, fingerprint string, now time.Time) (idemState, *storedReply) {
	s.mu.Lock()
	defer s.mu.Unlock()
	id := idemID(namespace, key)
	if e, ok := s.entries[id]; ok {
		if now.Before(e.expires) {
			switch {
			case e.fingerprint != fingerprint:
				return idemConflict, nil
			case e.reply != nil:
				return idemReplay, e.reply
			case e.tooLarge:
				return idemUnstored, nil
			default:
				return idemInFlight, nil
			}
		}
		s.dropLocked(id, e)
	}
	if len(s.entries) >= s.MaxEntries {
		s.evictLocked(now)
	}
	s.entries[id] = &idemEntry{fingerprint: fingerprint, expires: now.Add(s.TTL)}
	return idemNew, nil
}

// finish stores the reply of a request begin reserved. A nil reply with tooLarge keeps only the marker.
func (s *IdempotencyStore) finish(namespace, key string, reply *storedReply, tooLarge bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	e, ok := s.entries[idemID(namespace, key)]
	if !ok {
		return
	}
	if reply != nil && s.bytes+int64(len(reply.body)) > idempotencyMaxBytes {
		reply, tooLarge = nil, true
	}
	e.reply, e.tooLarge = reply, tooLarge
	if reply != nil {
		s.bytes += int64(len(reply.body))
	}
}

// abandon releases a reservation whose request did not produce a replayable reply (a server error, a rate limit,
// a caller that left), so a retry runs again.
func (s *IdempotencyStore) abandon(namespace, key string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	id := idemID(namespace, key)
	if e, ok := s.entries[id]; ok {
		s.dropLocked(id, e)
	}
}

func (s *IdempotencyStore) dropLocked(id string, e *idemEntry) {
	if e.reply != nil {
		s.bytes -= int64(len(e.reply.body))
	}
	delete(s.entries, id)
}

// evictLocked removes expired entries and, if the store is still full, the entries closest to expiry (finished ones
// first), so a full store keeps accepting new keys.
func (s *IdempotencyStore) evictLocked(now time.Time) {
	for id, e := range s.entries {
		if !now.Before(e.expires) {
			s.dropLocked(id, e)
		}
	}
	for len(s.entries) >= s.MaxEntries {
		var oldestID string
		var oldest *idemEntry
		for id, e := range s.entries {
			if e.reply == nil && !e.tooLarge {
				continue // running requests are not evicted
			}
			if oldest == nil || e.expires.Before(oldest.expires) {
				oldestID, oldest = id, e
			}
		}
		if oldest == nil {
			return
		}
		s.dropLocked(oldestID, oldest)
	}
}

// Len is the number of remembered keys.
func (s *IdempotencyStore) Len() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return len(s.entries)
}

// idempotencyFingerprint identifies a request by path and canonical JSON body (key order and whitespace do not
// matter).
func idempotencyFingerprint(path string, raw []byte) string {
	var v interface{}
	canon := raw
	if json.Unmarshal(raw, &v) == nil {
		if c, err := json.Marshal(v); err == nil {
			canon = c
		}
	}
	sum := sha256.Sum256(append([]byte(path+"\x00"), canon...))
	return hex.EncodeToString(sum[:])
}

func validIdempotencyKey(k string) bool {
	if k == "" || len(k) > maxIdempotencyKey {
		return false
	}
	for _, c := range k {
		if c < 0x21 || c > 0x7e {
			return false
		}
	}
	return true
}

// recorder passes a reply through to the caller while keeping a copy, up to idempotencyMaxReply bytes.
type recorder struct {
	http.ResponseWriter
	status   int
	buf      bytes.Buffer
	overflow bool
}

func (r *recorder) WriteHeader(code int) {
	if r.status == 0 {
		r.status = code
	}
	r.ResponseWriter.WriteHeader(code)
}

func (r *recorder) Write(p []byte) (int, error) {
	if r.status == 0 {
		r.status = http.StatusOK
	}
	if !r.overflow {
		if r.buf.Len()+len(p) > idempotencyMaxReply {
			r.overflow = true
			r.buf.Reset()
		} else {
			r.buf.Write(p)
		}
	}
	return r.ResponseWriter.Write(p)
}

func (r *recorder) Flush() {
	if f, ok := r.ResponseWriter.(http.Flusher); ok {
		f.Flush()
	}
}

// withIdempotency runs serve for a request with an Idempotency-Key header, replaying a stored reply for a repeat.
// It reports whether it handled the request (serve already ran, or an error or replay was written).
func (g *Gateway) withIdempotency(w http.ResponseWriter, r *http.Request, k Key, serve func(http.ResponseWriter, *http.Request)) bool {
	key := r.Header.Get("Idempotency-Key")
	if g.Idempotency == nil || key == "" {
		return false
	}
	if !validIdempotencyKey(key) {
		WriteError(w, http.StatusBadRequest, openAIErrorInvalid, "Idempotency-Key must be 1 to 255 printable ASCII characters")
		return true
	}
	limit := g.MaxBody
	if limit <= 0 {
		limit = defaultMaxBody
	}
	raw, err := io.ReadAll(io.LimitReader(r.Body, limit+1))
	if err != nil || int64(len(raw)) > limit {
		WriteError(w, http.StatusRequestEntityTooLarge, openAIErrorInvalid, "request body too large")
		return true
	}
	r.Body = io.NopCloser(bytes.NewReader(raw))

	now := g.now()
	state, stored := g.Idempotency.begin(k.Namespace, key, idempotencyFingerprint(r.URL.Path, raw), now)
	switch state {
	case idemReplay:
		for h, vs := range stored.headers {
			w.Header()[h] = vs
		}
		w.Header().Set("Idempotent-Replayed", "true")
		w.WriteHeader(stored.status)
		_, _ = w.Write(stored.body)
		g.Meter.IdempotentReplay(k.Tenant)
		return true
	case idemConflict:
		WriteError(w, http.StatusUnprocessableEntity, openAIErrorInvalid, "this Idempotency-Key was already used with a different request")
		return true
	case idemInFlight:
		w.Header().Set("Retry-After", "1")
		WriteError(w, http.StatusConflict, openAIErrorInvalid, "a request with this Idempotency-Key is still running")
		return true
	case idemUnstored:
		WriteError(w, http.StatusConflict, openAIErrorInvalid,
			"a request with this Idempotency-Key already completed, but its reply was too large to keep; use a new key to run it again")
		return true
	}

	rec := &recorder{ResponseWriter: w}
	serve(rec, r)
	// Only complete, deterministic outcomes are kept. Server errors and 429 may be retried, and a caller that left
	// may have seen a cut-off reply.
	switch {
	case r.Context().Err() != nil || rec.status == 0 || rec.status >= http.StatusInternalServerError || rec.status == http.StatusTooManyRequests:
		g.Idempotency.abandon(k.Namespace, key)
	case rec.overflow:
		g.Idempotency.finish(k.Namespace, key, nil, true)
	default:
		hdr := http.Header{}
		for _, h := range []string{"Content-Type", "Cache-Control", "X-Gryvia-Model-Namespace", "X-Gryvia-Resolved-Model", "X-Gryvia-Overflow", "X-Gryvia-Burst"} {
			if v := w.Header().Values(h); len(v) > 0 {
				hdr[http.CanonicalHeaderKey(h)] = append([]string(nil), v...)
			}
		}
		g.Idempotency.finish(k.Namespace, key, &storedReply{status: rec.status, headers: hdr, body: append([]byte(nil), rec.buf.Bytes()...)}, false)
	}
	return true
}
