
import json
import math
from constraints import current_limits, economics, terms, audit_bounds, supported
from collections import defaultdict

from database import MarketingDatabase
from metrics import (
    qualifying_outcome,
    secondary_metric,
    latest_report,
    check_limit,
    safe_divide
)


def number(value, default=None):
    if value is None or value == "":
        return default

    return float(value)


def combined_status(statuses):
    if not statuses:
        return "unavailable"

    if all(s == "confirmed" for s in statuses):
        return "confirmed"

    if "confirmed" in statuses:
        return "partial_window"

    if "pending" in statuses:
        return "pending"

    return "unavailable"


def build_candidates(request, evidence):
    rules = terms(request)
    active = current_limits(evidence)
    grouped = defaultdict(list)

    for delivery in evidence["deliveries"]:
        key = (
            delivery["ad_id"],
            delivery["scope_id"]
        )

        grouped[key].append(delivery)

    candidates = []

    for (ad_id, scope_id), deliveries in grouped.items():

        spend = sum(
            d["spend_usd"] for d in deliveries
        )

        outcomes = [
            qualifying_outcome(
                request,
                d,
                evidence["outcome_reports"]
            )
            for d in deliveries
        ]

        primary_status = combined_status([
            o["status"] for o in outcomes
        ])

        count = None

        if primary_status == "confirmed":
            count = sum(o["count"] for o in outcomes)

        secondary_values = []
        numerators = []
        denominators = []

        for delivery in deliveries:
            result = secondary_metric(
                request,
                delivery,
                evidence["secondary_reports"]
            )

            secondary_values.append(result)

            matching = [
                report
                for report in evidence["secondary_reports"]
                if report["delivery_id"] ==
                delivery["delivery_id"]
                and report["metric"] ==
                request["secondary_metric"]
            ]

            report = latest_report(
                matching, request["as_of"]
            )

            if (
                report
                and result["status"] == "confirmed"
            ):
                numerators.append(report["numerator"])
                denominators.append(report["denominator"])

        secondary_status = combined_status([
            s["status"] for s in secondary_values
        ])

        secondary_value = None

        if secondary_status == "confirmed":
            rate = safe_divide(
                sum(numerators),
                sum(denominators)
            )

            if rate is not None:
                secondary_value = rate * 100
            else:
                secondary_status = "unavailable"

        limit = number(
            request["secondary_limit_pct"]
        )

        comparison = request["secondary_operator"]

        meets_limit = check_limit(
            secondary_value,
            comparison,
            limit
        )

        objective = request["objective"]

        primary_value = None
        score = None
        unit = "USD"

        cpa = safe_divide(spend, count)
        forecast = economics(request, ad_id, active.get((ad_id, scope_id), {}), count, spend, rules)

        if primary_status == "confirmed":

            if objective == "cost_per_outcome":
                primary_value = cpa
                score = safe_divide(count, spend)

            elif objective == "max_confirmed_outcomes":
                primary_value = count
                score = safe_divide(count, spend)
                unit = "count"

            elif objective == "net_value":
                primary_value = forecast.get("net_usd")
                score = safe_divide(primary_value, spend)
            if rules["exclusive"]:
                if objective == "max_confirmed_outcomes":
                    primary_value = forecast.get("projected_outcomes")
                score = primary_value
                primary_status = "projected" if score is not None else "unavailable"

        if (
            primary_value is None
            and primary_status == "confirmed"
        ):
            primary_status = "unavailable"

        candidates.append({
            "ad_variant_id": ad_id,

            "scope": {
                "scope_id": scope_id
            },

            "spend_usd": spend,
            "qualifying_outcomes": count,

            "primary": {
                "name": objective,
                "value": primary_value,
                "unit": unit,
                "status": primary_status
            },

            "secondary": {
                "name": request["secondary_metric"],
                "value": secondary_value,
                "unit": "percent",
                "status": secondary_status,
                "operator": comparison,
                "limit": limit,
                "meets_limit": meets_limit
            },

            "_score": score,
            "_cpa": cpa
        })

        if rules["exclusive"] or objective == "net_value":
            candidates[-1]["forecast"] = forecast
        ids = {d["delivery_id"] for d in deliveries}
        audit_bounds(request, candidates[-1]["secondary"], [
            row for row in evidence["secondary_reports"]
            if row["delivery_id"] in ids and row["metric"] == request["secondary_metric"]])
    return candidates


def optimize_budget(request, evidence):
    if not supported(request):
        raise ValueError("Unsupported campaign")
    rules = terms(request)
    shared = rules["shared"]
    budget = float(request["budget_usd"])
    remaining = budget

    scopes = {
        scope["scope_id"]: scope
        for scope in evidence["scopes"]
    }

    ads = {
        ad["ad_id"]: ad
        for ad in evidence["ads"]
    }

    limits = defaultdict(list)

    for limit in current_limits(evidence).values():
        key = (
            limit["ad_id"],
            limit["scope_id"]
        )

        limits[key].append(limit)

    candidates = build_candidates(
        request, evidence
    )

    eligible = []
    rejected = []

    for candidate in candidates:
        ad_id = candidate["ad_variant_id"]

        scope_id = candidate["scope"]["scope_id"]

        scope = scopes.get(scope_id, {})
        ad = ads.get(ad_id, {})

        reason = None

        if not scope.get("eligible"):
            reason = "Ineligible placement"

        elif ad.get("ad_source") != "campaign":
            reason = "Not a client campaign ad"

        elif ad.get("campaign_id") != request["campaign_id"]:
            reason = "Different campaign"

        elif (ad_id, scope_id) in evidence.get("blocked", []):
            reason = "Creative clearance not established"
        elif candidate["primary"]["status"] not in ("confirmed", "projected"):
            reason = "Primary metric not confirmed"

        elif (candidate["qualifying_outcomes"] or 0) < rules["minimum"]:
            reason = "Insufficient qualifying outcomes"
        elif candidate["secondary"]["status"] != "confirmed" and "worst_case_pct" not in candidate["secondary"]:
            reason = "Secondary metric not confirmed"

        elif candidate["secondary"]["meets_limit"] is not True:
            reason = "Secondary metric limit not met"

        elif (
            candidate["_score"] is None
            or candidate["_score"] <= 0
        ):
            reason = "No positive supported value"

        if reason:
            rejected.append({
                "ad_variant_id": ad_id,
                "scope_id": scope_id,
                "reason": reason
            })

        else:
            eligible.append(candidate)

    # Rank by expected benefit per dollar.
    eligible.sort(
        key=lambda item: item["_score"],
        reverse=True
    )

    scope_spending = defaultdict(float)
    allocations = []

    for candidate in eligible:

        if remaining <= 0:
            break

        ad_id = candidate["ad_variant_id"]

        scope_id = candidate["scope"]["scope_id"]

        scope = scopes[scope_id]

        scope_cap = number(
            scope.get("max_spend_usd"),
            budget
        )

        available_in_scope = max(
            0,
            scope_cap - scope_spending[scope_id]
        )

        cap = min(
            remaining,
            available_in_scope
        )

        for limit in limits.get(
            (ad_id, scope_id), []
        ):
            ad_cap = number(
                limit.get("max_spend_usd")
            )

            if ad_cap is not None:
                cap = min(cap, ad_cap)

            capacity = number(
                limit.get("remaining_capacity")
            )

            cpa = candidate["_cpa"]

            if capacity is not None and cpa is not None:
                capacity_cap = capacity * cpa
                cap = min(cap, capacity_cap)

        # Round down to cents to avoid exceeding limits.
        if ad_id in rules["group"]:
            cap = min(cap, shared)
        if rules["exclusive"]:
            price = candidate["forecast"]["basis_usd"]
            if price > cap:
                continue
            cap = price
        amount = math.floor(
            max(0, cap) * 100 + 1e-8
        ) / 100

        if amount <= 0:
            continue

        allocations.append({
            "ad_variant_id": ad_id,
            "scope": {
                "scope_id": scope_id
            },
            "allocation_usd": amount
        })

        remaining = round(
            remaining - amount, 2
        )

        scope_spending[scope_id] += amount
        if ad_id in rules["group"]:
            shared = round(shared - amount, 2)
        if rules["exclusive"]:
            break

    public_metrics = []

    for candidate in candidates:
        public_metrics.append({
            key: value
            for key, value in candidate.items()
            if not key.startswith("_")
        })

    return {
        "case_id": request["case_id"],
        "allocations_json": allocations,
        "unallocated_budget_usd": remaining,
        "decision_metrics_json": public_metrics,
        "rejected_candidates": rejected
    }


if __name__ == "__main__":
    db = MarketingDatabase()

    requests = db.get_requests(sample=True)

    selected = [requests[0]]

    for request in requests:
        if request["objective"] == "net_value":
            selected.append(request)
            break

    for request in selected:

        evidence = db.get_case_evidence(request)

        result = optimize_budget(
            request, evidence
        )

        print("\n" + "=" * 60)
        print("CASE:", request["case_id"])
        print("OBJECTIVE:", request["objective"])
        print("BUDGET:", request["budget_usd"])
        print("=" * 60)

        print("\nALLOCATIONS:")
        print(json.dumps(
            result["allocations_json"],
            indent=2
        ))

        print("\nUNALLOCATED BUDGET:")
        print(result["unallocated_budget_usd"])

        print("\nREJECTED CANDIDATES:")
        print(json.dumps(
            result["rejected_candidates"],
            indent=2
        ))

        allocated = sum(
            a["allocation_usd"]
            for a in result["allocations_json"]
        )

        budget = float(request["budget_usd"])

        assert allocated <= budget + 0.00001

        assert abs(
            allocated
            + result["unallocated_budget_usd"]
            - budget
        ) < 0.00001

        print("\nBudget validation passed.")

    print("\nOptimizer testing completed.")
