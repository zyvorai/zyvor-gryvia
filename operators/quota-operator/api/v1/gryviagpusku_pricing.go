// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

import "strings"

// DefaultCurrency is the currency of a SKU that sets none.
const DefaultCurrency = "USD"

// Price is the hourly GPU price resolved for one tenant.
type Price struct {
	// HourlyRate is the price per GPU-hour
	HourlyRate float64
	// Currency is an upper-case ISO code
	Currency string
	// Region and Tier name the matched spec.prices entry; both are empty when the base price applied
	Region, Tier string
}

// BaseCurrency is the SKU currency, USD when unset.
func (s GryviaGpuSkuSpec) BaseCurrency() string {
	if s.Currency == "" {
		return DefaultCurrency
	}
	return strings.ToUpper(s.Currency)
}

// PriceFor resolves the price a tenant in region/tier pays. An entry applies when each of its region and tier
// that is set equals the tenant's (case-insensitively). Among the entries that apply the most specific wins: both
// region and tier, then region only, then tier only. With none the base hourlyRate and currency apply. A tenant
// without a region or tier never matches an entry that names one. Equal entries resolve to the first listed.
func (s GryviaGpuSkuSpec) PriceFor(region, tier string) Price {
	best, bestScore := -1, 0
	for i, p := range s.Prices {
		if (p.Region == "" && p.Tier == "") ||
			(p.Region != "" && !strings.EqualFold(p.Region, region)) ||
			(p.Tier != "" && !strings.EqualFold(p.Tier, tier)) {
			continue
		}
		score := 1 // tier only
		switch {
		case p.Region != "" && p.Tier != "":
			score = 3
		case p.Region != "":
			score = 2
		}
		if score > bestScore {
			best, bestScore = i, score
		}
	}
	if best < 0 {
		return Price{HourlyRate: s.HourlyRate, Currency: s.BaseCurrency()}
	}
	p := s.Prices[best]
	cur := s.BaseCurrency()
	if p.Currency != "" {
		cur = strings.ToUpper(p.Currency)
	}
	return Price{HourlyRate: p.HourlyRate, Currency: cur, Region: p.Region, Tier: p.Tier}
}

// PricingFor is the region and tier of a tenant (empty for a nil tenant).
func (t *GryviaTenant) PricingFor() (region, tier string) {
	if t == nil || t.Spec.Billing == nil {
		return "", ""
	}
	return t.Spec.Billing.Region, t.Spec.Billing.Tier
}
