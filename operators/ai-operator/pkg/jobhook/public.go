// Copyright 2027 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package jobhook

import (
	"errors"
	"net"
	"net/url"
	"strings"
)

// internalSuffixes are names that only resolve inside a cluster or a local network.
var internalSuffixes = []string{".localhost", ".local", ".localdomain", ".internal", ".svc", ".home.arpa"}

// CheckPublicURL is the stricter rule for the platform notification webhook: CheckURL, https only, and no host name
// that means "inside this cluster or network". Addresses (including what a name resolves to) are checked by the
// Guard when dialing. Errors never contain the URL, which is a secret.
func CheckPublicURL(raw string) error {
	if err := CheckURL(raw); err != nil {
		return err
	}
	u, err := url.Parse(raw)
	if err != nil {
		return errors.New("webhook URL is invalid")
	}
	if u.Scheme != "https" {
		return errors.New("webhook URL must use https")
	}
	host := strings.TrimSuffix(strings.ToLower(u.Hostname()), ".")
	if net.ParseIP(host) != nil {
		return nil // checked at dial time
	}
	if !strings.Contains(host, ".") { // localhost, or a Service name completed by the pod's search domains
		return errors.New("webhook host must be a fully qualified public name")
	}
	for _, s := range internalSuffixes {
		if strings.HasSuffix(host, s) {
			return errors.New("webhook host must be a fully qualified public name")
		}
	}
	return nil
}
