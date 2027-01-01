// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package jobhook

import (
	"context"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestCheckPublicURL(t *testing.T) {
	for _, ok := range []string{"https://hooks.example.com/services/T/B/x", "https://203.0.113.9/x"} {
		if err := CheckPublicURL(ok); err != nil {
			t.Errorf("%s: %v", ok, err)
		}
	}
	for _, bad := range []string{"http://hooks.example.com/x", "https://localhost/x", "https://receiver/x",
		"https://receiver.default.svc/x", "https://receiver.default.svc.cluster.local./x", "https://metadata.google.internal/x",
		"https://printer.local/x", "https://user:pass@hooks.example.com/x", "ftp://hooks.example.com/x"} {
		err := CheckPublicURL(bad)
		if err == nil {
			t.Errorf("%s accepted", bad)
		} else if strings.Contains(err.Error(), bad) {
			t.Errorf("%s: error repeats the URL", bad)
		}
	}
}

func TestGuardBlocksEmbeddedAndMetadataRanges(t *testing.T) {
	for _, ip := range []string{"127.0.0.1", "::1", "::ffff:10.0.0.1", "169.254.169.254", "fd00:ec2::254", "100.100.100.200",
		"168.63.129.16", "192.0.0.192", "198.18.0.1", "64:ff9b::a9fe:a9fe", "2002:0a00:0001::1", "10.43.0.1"} {
		if !(Guard{}).Blocked(net.ParseIP(ip)) {
			t.Errorf("%s is not blocked", ip)
		}
	}
	for _, ip := range []string{"93.184.216.34", "2606:4700::1111"} {
		if (Guard{}).Blocked(net.ParseIP(ip)) {
			t.Errorf("%s is blocked", ip)
		}
	}
}

// The URL is a secret for some callers, so a failed delivery must not repeat it.
func TestPostErrorDoesNotContainURL(t *testing.T) {
	s := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	addr := s.URL
	s.Close()
	_, loopback, _ := net.ParseCIDR("127.0.0.0/8")
	for _, g := range []Guard{{}, {Allowed: []*net.IPNet{loopback}}} {
		_, err := g.Post(context.Background(), Request{URL: addr + "/services/SECRET-TOKEN"})
		if err == nil || strings.Contains(err.Error(), "SECRET-TOKEN") {
			t.Fatalf("error = %v", err)
		}
	}
}
