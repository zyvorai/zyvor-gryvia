// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package disaggregate

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"mime"
	"net/http"
	"strings"
	"sync"
	"time"
)

// StageLease binds a unique request to a specific prefill/decode pair and
// absolute expiration. Adapters must validate the scope and enforce their
// own worker-global reservation atomically (including other coordinators).
type StageLease struct {
	Scope
	RequestID string    `json:"requestID"`
	PrefillID string    `json:"prefillID"`
	DecodeID  string    `json:"decodeID"`
	Transport string    `json:"transport"`
	ExpiresAt time.Time `json:"expiresAt"`
	Demand    Demand    `json:"demand"`
}

type PrefillRequest struct {
	StageLease
	Request json.RawMessage `json:"request"`
}

// Ticket is opaque engine-adapter state, not a URL. A decoder must resolve
// its peer only through its own trusted worker configuration.
type Ticket struct {
	Scope
	RequestID     string    `json:"requestID"`
	PrefillID     string    `json:"prefillID"`
	DecodeID      string    `json:"decodeID"`
	Transport     string    `json:"transport"`
	TransferToken string    `json:"transferToken"`
	PromptTokens  int64     `json:"promptTokens"`
	KVBytes       int64     `json:"kvBytes"`
	ExpiresAt     time.Time `json:"expiresAt"`
}

type DecodeRequest struct {
	StageLease
	Ticket  Ticket          `json:"ticket"`
	Request json.RawMessage `json:"request"`
}

func (c *Coordinator) request(ctx context.Context, w WorkerConfig, method, path string, value interface{}) (*http.Response, error) {
	var body io.Reader
	if value != nil {
		raw, err := json.Marshal(value)
		if err != nil {
			return nil, err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(w.URL, "/")+path, body)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept", "application/json, text/event-stream")
	if value != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	// Do not forward client Authorization, cookies, or arbitrary headers.
	return c.client.Do(req)
}

func decodeBounded(body io.Reader, limit int64, into interface{}) error {
	raw, err := io.ReadAll(io.LimitReader(body, limit+1))
	if err != nil || int64(len(raw)) > limit {
		return fmt.Errorf("malformed or oversized adapter response")
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	if err := dec.Decode(into); err != nil {
		return fmt.Errorf("invalid adapter response")
	}
	if err := dec.Decode(new(interface{})); err != io.EOF {
		return fmt.Errorf("trailing adapter response")
	}
	return nil
}

func (c *Coordinator) readInventory(ctx context.Context, w WorkerConfig, inv *Inventory) error {
	resp, err := c.request(ctx, w, http.MethodGet, InventoryPath, nil)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("worker inventory unavailable")
	}
	return decodeBounded(resp.Body, 16<<10, inv)
}

func (c *Coordinator) prefill(ctx context.Context, w WorkerConfig, req PrefillRequest) (Ticket, error) {
	var ticket Ticket
	resp, err := c.request(ctx, w, http.MethodPost, PrefillPath, req)
	if err != nil {
		return ticket, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return ticket, fmt.Errorf("prefill adapter rejected request")
	}
	err = decodeBounded(resp.Body, 16<<10, &ticket)
	return ticket, err
}

func ticketValid(ticket Ticket, lease StageLease, now time.Time) bool {
	return ticket.Scope == lease.Scope && ticket.RequestID == lease.RequestID &&
		ticket.PrefillID == lease.PrefillID && ticket.DecodeID == lease.DecodeID &&
		ticket.Transport == lease.Transport && len(ticket.TransferToken) > 0 && len(ticket.TransferToken) <= 4096 &&
		now.Before(ticket.ExpiresAt) && !ticket.ExpiresAt.After(lease.ExpiresAt) &&
		safeActual(lease.Demand, ticket.PromptTokens, ticket.KVBytes)
}

func (c *Coordinator) remoteRelease(w WorkerConfig, lease StageLease) bool {
	// Cleanup must still run when the inference caller canceled.
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	resp, err := c.request(ctx, w, http.MethodPost, ReleasePath, lease)
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	return resp.StatusCode >= 200 && resp.StatusCode < 300
}

func (c *Coordinator) cleanup(r *reservation, lease StageLease) {
	var wg sync.WaitGroup
	var preOK, decOK bool
	wg.Add(2)
	go func() {
		defer wg.Done()
		preOK = c.remoteRelease(r.prefill.cfg, lease)
	}()
	go func() {
		defer wg.Done()
		decOK = c.remoteRelease(r.decode.cfg, lease)
	}()
	wg.Wait()
	r.release(preOK, decOK)
}

// leasedBody keeps both stages reserved until the streaming response is
// closed, including failure/cancellation. The context callback closes it at
// the lease deadline even if the caller forgot to close the body.
type leasedBody struct {
	io.ReadCloser
	once     sync.Once
	closeErr error
	cancel   context.CancelFunc
	cleanup  func()
}

func (b *leasedBody) Close() error {
	b.once.Do(func() {
		b.cancel()
		b.closeErr = b.ReadCloser.Close()
		b.cleanup()
	})
	return b.closeErr
}

// Dispatch runs prefill followed by decode for a private configured scope.
// Only an authenticated gateway should call it. It never sends the OpenAI
// request to an unconfigured worker or retries a stage on another worker.
func (c *Coordinator) Dispatch(ctx context.Context, scope Scope, path string, raw []byte) (*http.Response, error) {
	if path != "/v1/chat/completions" {
		return nil, dispatchError(http.StatusBadRequest, "text_chat_only")
	}
	p := c.pools[scope]
	if p == nil {
		return nil, dispatchError(http.StatusServiceUnavailable, "pool_unavailable")
	}
	demand, err := estimateDemand(p.cfg, raw)
	if err != nil {
		return nil, dispatchError(http.StatusBadRequest, "invalid_request_demand")
	}
	r, reason := c.reserve(p, demand, c.now())
	if r == nil {
		code := http.StatusTooManyRequests
		if reason == "inventory_unavailable" {
			code = http.StatusServiceUnavailable
		}
		return nil, dispatchError(code, reason)
	}
	var nonce [16]byte
	if _, err := rand.Read(nonce[:]); err != nil {
		r.release(true, true)
		return nil, dispatchError(http.StatusServiceUnavailable, "request_id_unavailable")
	}
	lease := StageLease{Scope: scope, RequestID: hex.EncodeToString(nonce[:]), PrefillID: r.prefill.cfg.ID,
		DecodeID: r.decode.cfg.ID, Transport: r.link.Transport, ExpiresAt: r.expires, Demand: demand}
	stage, cancel := context.WithTimeout(ctx, r.expires.Sub(c.now()))
	cleanup := func() {
		cancel()
		c.cleanup(r, lease)
	}
	ticket, err := c.prefill(stage, r.prefill.cfg, PrefillRequest{StageLease: lease, Request: raw})
	if err != nil || !ticketValid(ticket, lease, c.now()) || stage.Err() != nil {
		cleanup()
		return nil, dispatchError(http.StatusBadGateway, "prefill_or_ticket_failed")
	}
	// The consumer must accept before the transfer ticket expires; the
	// overall lease still bounds streaming and owns cleanup.
	resp, err := c.request(stage, r.decode.cfg, http.MethodPost, DecodePath,
		DecodeRequest{StageLease: lease, Ticket: ticket, Request: raw})
	if err != nil {
		cleanup()
		return nil, dispatchError(http.StatusBadGateway, "decode_failed")
	}
	media, _, mediaErr := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 || mediaErr != nil ||
		(media != "application/json" && media != "text/event-stream") {
		resp.Body.Close()
		cleanup()
		return nil, dispatchError(http.StatusBadGateway, "decode_response_invalid")
	}
	body := &leasedBody{ReadCloser: resp.Body, cancel: cancel, cleanup: cleanup}
	context.AfterFunc(stage, func() { _ = body.Close() })
	resp.Body = body
	return resp, nil
}
