// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package llmgateway

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"

	"github.com/prometheus/client_golang/prometheus/testutil"

	"github.com/zyvorai/gryvia/operators/ai-operator/pkg/disaggregate"
)

type fakeDisaggregate struct {
	calls int
	scope disaggregate.Scope
	path  string
	body  map[string]interface{}
	err   error
}

func (d *fakeDisaggregate) Dispatch(_ context.Context, scope disaggregate.Scope, path string, body []byte) (*http.Response, error) {
	d.calls++
	d.scope, d.path = scope, path
	_ = json.Unmarshal(body, &d.body)
	if d.err != nil {
		return nil, d.err
	}
	return &http.Response{StatusCode: 200, Header: http.Header{"Content-Type": {"text/event-stream"}},
		Body: io.NopCloser(strings.NewReader("data: {\"choices\":[],\"usage\":{\"prompt_tokens\":12,\"completion_tokens\":3}}\n\ndata: [DONE]\n\n"))}, nil
}

func disaggregateRoute(url string) Route {
	return Route{Model: "chat", Namespace: "team-a", Service: "chat", Upstream: url, ServedModel: "engine-chat",
		PoolSafe: true, DisaggregatePool: "chat-pool", DisaggregateRevision: "v3"}
}

func TestGatewayDisaggregateDispatchAndNoFallback(t *testing.T) {
	g, up, _ := newGateway(t, func(url string) []Route { return []Route{disaggregateRoute(url)} })
	f := &fakeDisaggregate{}
	g.Disaggregate = f
	body := `{"model":"chat","messages":[{"role":"user","content":"hello"}],"max_tokens":8,"stream":true}`
	rec := call(t, g, "POST", "/v1/chat/completions", keyA, body)
	if rec.Code != 200 || !strings.Contains(rec.Body.String(), "[DONE]") || f.calls != 1 ||
		f.scope != (disaggregate.Scope{Namespace: "team-a", Pool: "chat-pool", Model: "chat", Revision: "v3"}) ||
		f.path != "/v1/chat/completions" || f.body["model"] != "engine-chat" || len(up.bodies) != 0 {
		t.Fatalf("disaggregated dispatch did not preserve routing and streaming: %d %+v", rec.Code, f)
	}
	if opts, ok := f.body["stream_options"].(map[string]interface{}); !ok || opts["include_usage"] != true {
		t.Fatal("stream usage metering was lost")
	}
	f.err = &disaggregate.DispatchError{Status: 429, Reason: "no_capacity"}
	rec = call(t, g, "POST", "/v1/chat/completions", keyA, body)
	if rec.Code != 429 || rec.Header().Get("Retry-After") == "" || f.calls != 2 || len(up.bodies) != 0 {
		t.Fatal("admission rejection incorrectly fell back to normal upstream")
	}
	f.err = &disaggregate.DispatchError{Status: 502, Reason: "prefill_or_ticket_failed"}
	rec = call(t, g, "POST", "/v1/chat/completions", keyA, body)
	if rec.Code != 502 || f.calls != 3 || len(up.bodies) != 0 {
		t.Fatal("partially executed request was replayed")
	}
	if testutil.ToFloat64(g.Meter.disaggregateDecisions.WithLabelValues("decode_accepted")) != 1 {
		t.Fatal("disaggregation not metered")
	}
	rec = call(t, g, "POST", "/v1/chat/completions", keyB, body)
	if rec.Code != 404 || f.calls != 3 {
		t.Fatal("foreign key reached private workers")
	}
}

func TestGatewayDisaggregateFailsClosedForIncompatibleRoutes(t *testing.T) {
	for _, tc := range []struct {
		name     string
		change   func(*Route)
		disabled bool
	}{
		{"no coordinator", func(*Route) {}, true},
		{"shared", func(r *Route) { r.Shared = true }, false},
		{"scale zero", func(r *Route) { r.ScaleToZero = true }, false},
		{"canary", func(r *Route) { r.PoolSafe = false }, false},
		{"ordinary pool", func(r *Route) { r.Pool = "pool" }, false},
		{"missing revision", func(r *Route) { r.DisaggregateRevision = "" }, false},
		{"revision alone", func(r *Route) { r.DisaggregatePool = "" }, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			g, up, _ := newGateway(t, func(url string) []Route {
				r := disaggregateRoute(url)
				tc.change(&r)
				return []Route{r}
			})
			f := &fakeDisaggregate{}
			if !tc.disabled {
				g.Disaggregate = f
			}
			rec := call(t, g, "POST", "/v1/chat/completions", keyA, `{"model":"chat","max_tokens":8}`)
			if rec.Code != 503 || f.calls != 0 || len(up.bodies) != 0 {
				t.Fatalf("incompatible route was used: %d %s", rec.Code, rec.Body.String())
			}
		})
	}
}
