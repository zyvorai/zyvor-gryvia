"""Integer-only GPU revenue and utilization calculations, not a forecast."""
def report(capacity_share_seconds, sold_share_seconds, revenue_nanocurrency, cost_nanocurrency):
    vals=(capacity_share_seconds,sold_share_seconds,revenue_nanocurrency,cost_nanocurrency)
    if any(type(v) is not int or v<0 for v in vals) or sold_share_seconds>capacity_share_seconds:
        raise ValueError('invalid totals')
    return {'utilization_basis_points': (sold_share_seconds*10000//capacity_share_seconds if capacity_share_seconds else 0),
            'revenue_nanocurrency':revenue_nanocurrency,
            'cost_nanocurrency':cost_nanocurrency,
            'profit_nanocurrency':revenue_nanocurrency-cost_nanocurrency,
            'margin_basis_points': ((revenue_nanocurrency-cost_nanocurrency)*10000//revenue_nanocurrency if revenue_nanocurrency else None)}
