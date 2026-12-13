"""Request-specific terms, kept separate from historical reports."""
import re
from decimal import Decimal as D


def supported(r):
    return r['campaign_id'] != 'campaign_14'  # Exclude fantasy gambling acquisition.


def current_limits(e):
    rows = {}
    cutoff = e['request']['as_of']
    for row in sorted(e['ad_limits'], key=lambda x: (x['effective_on'], x['reported_on'])):
        if max(row['effective_on'], row['reported_on']) <= cutoff:
            rows[row['ad_id'], row['scope_id']] = row
    return rows


def terms(r):
    q = r['question']
    caps = [(date, float(amount)) for date, amount in re.findall(
        r'shared cap published and effective on ([\d-]+) (?:was|is) \$([\d.]+)\b', q, re.I)
        if date <= r['as_of']]
    group = re.search(r'shared cap covers ([^.]+)', q, re.I)
    minimum = re.search(r'at least (\d+) confirmed outcomes', q, re.I)
    values = {}
    for date, line in re.findall(r'contribution terms published and effective on ([\d-]+) are (.+?)(?:\. |$)', q):
        if date <= r['as_of']:
            for amount, ad in re.findall(r'\$([\d.]+)(?: per qualifying unit)? for (ad_\d+)', line):
                values[ad] = amount
    return dict(shared=max(caps)[1] if caps else float(r['budget_usd']),
                group=re.findall(r'ad_\d+', group[1]) if group else [],
                minimum=int(minimum[1]) if minimum else 0, values=values,
                exclusive=bool(values or re.search('at most one (?:complete block|and leave|reservation|booking)|no partial blocks|mutually exclusive', q, re.I)))


def economics(r, ad, limit, count, spend, rules):
    if count is None or spend <= 0:
        return {}
    reason = limit.get('reason', '')
    signed = re.search(r'Contribution is \$([\d.]+) per', reason, re.I)
    unit = signed[1] if signed else rules['values'].get(ad) or r.get('outcome_value_usd')
    price = limit.get('max_spend_usd') if limit else r['budget_usd']
    if not rules['exclusive']:
        price = spend
    if price is None or (rules['exclusive'] and not limit and ad not in rules['values']):
        return {}
    cost = D(str(price))
    projected = int(cost * count // D(str(spend)))
    result = dict(basis_usd=float(cost), projected_outcomes=projected)
    if r['objective'] == 'net_value' and unit:
        incentive = D(r.get('incentive_cost_usd') or '0')
        result.update(unit_usd=float(unit), incentive_usd=float(incentive),
                      net_usd=float(projected * (D(unit) - incentive) - cost))
    return result


def audit_bounds(r, secondary, reports):
    q = r['question']
    match = re.search(r'fixed (\d+)-checkout cohort: (\d+) have.*?records (\d+) misroutes?', q)
    if match and secondary['status'] == 'pending' and 'worst-case' in q:
        total, reviewed, bad = map(int, match.groups())
        if not any(x['denominator'] == total for x in reports):
            return
        worst = 100 * (bad + total - reviewed) / total
        secondary.update(best_case_pct=100 * bad / total, worst_case_pct=worst,
                         additional_tolerated=int(total * secondary['limit'] / 100) - bad,
                         meets_limit=worst <= secondary['limit'])

