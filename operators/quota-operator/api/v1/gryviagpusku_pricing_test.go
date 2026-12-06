// Copyright 2026 Zyvor AI Labs · https://zyvor.dev
// SPDX-License-Identifier: LicenseRef-Zyvor-Production-2.0

package v1

import "testing"

func TestPriceFor(t *testing.T) {
	sku := GryviaGpuSkuSpec{GpuType: "H100", HourlyRate: 4, Prices: []GryviaSkuPrice{
		{Region: "eu-west", HourlyRate: 4.4, Currency: "EUR"},
		{Tier: "premium", HourlyRate: 5},
		{Region: "eu-west", Tier: "premium", HourlyRate: 5.5, Currency: "eur"},
		{Region: "ap-south", HourlyRate: 3.2},
	}}
	for _, c := range []struct {
		name, region, tier string
		rate               float64
		cur                string
		mRegion, mTier     string
	}{
		{"base without region or tier", "", "", 4, "USD", "", ""},
		{"unknown region falls back to base", "us-east", "", 4, "USD", "", ""},
		{"region only", "eu-west", "", 4.4, "EUR", "eu-west", ""},
		{"region match is case-insensitive", "EU-West", "standard", 4.4, "EUR", "eu-west", ""},
		{"tier only", "us-east", "premium", 5, "USD", "", "premium"},
		{"region and tier beat both", "eu-west", "premium", 5.5, "EUR", "eu-west", "premium"},
		{"region entry inherits the SKU currency", "ap-south", "", 3.2, "USD", "ap-south", ""},
		{"tier entry needs the tier", "", "", 4, "USD", "", ""},
	} {
		got := sku.PriceFor(c.region, c.tier)
		if got.HourlyRate != c.rate || got.Currency != c.cur || got.Region != c.mRegion || got.Tier != c.mTier {
			t.Errorf("%s: got %+v", c.name, got)
		}
	}
}

func TestPriceForEdgeCases(t *testing.T) {
	// No prices: base price, currency defaults to USD and is upper-cased.
	if p := (GryviaGpuSkuSpec{HourlyRate: 2}).PriceFor("x", "y"); p.HourlyRate != 2 || p.Currency != "USD" {
		t.Errorf("no prices: %+v", p)
	}
	if p := (GryviaGpuSkuSpec{HourlyRate: 2, Currency: "gbp"}).PriceFor("", ""); p.Currency != "GBP" {
		t.Errorf("currency: %+v", p)
	}
	// An entry that names neither region nor tier (rejected by the CRD) never applies.
	s := GryviaGpuSkuSpec{HourlyRate: 2, Prices: []GryviaSkuPrice{{HourlyRate: 1}}}
	if p := s.PriceFor("a", "b"); p.HourlyRate != 2 {
		t.Errorf("empty entry applied: %+v", p)
	}
	// Equal entries: the first listed wins. A zero price is a price.
	s = GryviaGpuSkuSpec{HourlyRate: 2, Prices: []GryviaSkuPrice{{Region: "r", HourlyRate: 0}, {Region: "R", HourlyRate: 9}}}
	if p := s.PriceFor("r", ""); p.HourlyRate != 0 || p.Region != "r" {
		t.Errorf("duplicates: %+v", p)
	}
}

func TestTenantPricingFor(t *testing.T) {
	var nilTenant *GryviaTenant
	if r, tier := nilTenant.PricingFor(); r != "" || tier != "" {
		t.Error("nil tenant")
	}
	if r, tier := (&GryviaTenant{}).PricingFor(); r != "" || tier != "" {
		t.Error("no billing")
	}
	tn := &GryviaTenant{Spec: GryviaTenantSpec{Billing: &TenantBilling{Region: "eu", Tier: "gold"}}}
	if r, tier := tn.PricingFor(); r != "eu" || tier != "gold" {
		t.Errorf("%s %s", r, tier)
	}
}
