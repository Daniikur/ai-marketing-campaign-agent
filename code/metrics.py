
import json
import csv
import operator

from database import MarketingDatabase, DATASET


def safe_divide(numerator, denominator):
    if numerator is None or denominator is None:
        return None

    if denominator <= 0:
        return None

    return numerator / denominator


def percentage(numerator, denominator):
    value = safe_divide(numerator, denominator)

    if value is None:
        return None

    return value * 100


def cost_per_outcome(spend, outcomes):
    return safe_divide(spend, outcomes)


def check_limit(value, comparison, limit):
    if value is None or limit is None:
        return None

    operators = {
        "<=": operator.le,
        ">=": operator.ge,
        "<": operator.lt,
        ">": operator.gt,
        "=": operator.eq,
        "==": operator.eq
    }

    if comparison not in operators:
        raise ValueError(
            f"Unsupported operator: {comparison}"
        )

    return operators[comparison](
        float(value), float(limit)
    )


def latest_report(reports, as_of):
    visible = [
        report for report in reports
        if report.get("reported_on")
        and report["reported_on"] <= as_of
    ]

    if not visible:
        return None

    latest_date = max(
        report["reported_on"]
        for report in visible
    )

    latest = [
        report for report in visible
        if report["reported_on"] == latest_date
    ]

    if len(latest) != 1:
        return None

    return latest[0]


def report_status(report, as_of):
    if report is None:
        return "unavailable"

    if not report.get("reported_on"):
        return "unavailable"

    if report["reported_on"] > as_of:
        return "unavailable"

    settles_on = report.get("settles_on")

    if settles_on and settles_on > as_of:
        return "pending"

    return "confirmed"


def secondary_metric(request, delivery, reports):
    matching = [
        report for report in reports
        if report["delivery_id"] ==
        delivery["delivery_id"]
        and report["metric"] ==
        request["secondary_metric"]
    ]

    report = latest_report(
        matching, request["as_of"]
    )

    status = report_status(
        report, request["as_of"]
    )

    value = None

    if status == "confirmed":
        value = percentage(
            report["numerator"],
            report["denominator"]
        )

        if value is None:
            status = "unavailable"

    limit = float(request["secondary_limit_pct"])

    return {
        "name": request["secondary_metric"],
        "value": value,
        "unit": "percent",
        "status": status,
        "operator": request["secondary_operator"],
        "limit": limit,
        "meets_limit": check_limit(
            value,
            request["secondary_operator"],
            limit
        )
    }


def delivery_statistics(delivery):
    return {
        "delivery_id": delivery["delivery_id"],
        "ad_id": delivery["ad_id"],
        "scope_id": delivery["scope_id"],
        "spend_usd": delivery["spend_usd"],
        "impressions": delivery["impressions"],
        "clicks": delivery["clicks"],
        "ctr_pct": percentage(
            delivery["clicks"],
            delivery["impressions"]
        ),
        "cost_per_click": safe_divide(
            delivery["spend_usd"],
            delivery["clicks"]
        )
    }


def qualifying_outcome(request, delivery, reports):
    matching = [
        report for report in reports
        if report["delivery_id"] ==
        delivery["delivery_id"]
        and report["event"] ==
        request["success_event"]
        and report["stage"] == "outcome"
    ]

    if 'signed seven-day reconciliation' in request.get('question',''):
        matching = [x for x in matching if (x.get('measurement_definition') or '').startswith('Signed seven-day')]

    report = latest_report(
        matching, request["as_of"]
    )

    status = report_status(
        report, request["as_of"]
    )

    count = None

    if status == "confirmed":
        count = report["count"]

        if count is None:
            status = "unavailable"

    return {
        "event": request["success_event"],
        "count": count,
        "status": status,
        "report_id": (
            report["report_id"] if report else None
        )
    }


def primary_metric(request, delivery, reports):
    outcome = qualifying_outcome(
        request, delivery, reports
    )

    objective = request["objective"]
    count = outcome["count"]
    spend = delivery["spend_usd"]
    status = outcome["status"]

    value = None
    unit = "USD"

    if objective == "cost_per_outcome":
        value = cost_per_outcome(spend, count)

    elif objective == "max_confirmed_outcomes":
        value = count
        unit = "count"

    elif objective == "net_value":
        # Per-delivery value only. Signed booking terms require the optimizer's limit rows.
        if status == "confirmed":
            from decimal import Decimal
            unit = request.get("outcome_value_usd")
            if unit:
                incentive = Decimal(request.get("incentive_cost_usd") or "0")
                value = float(count * (Decimal(unit) - incentive) - Decimal(str(spend)))
            else:
                status = "unavailable"
    else:
        status = "unavailable"

    if value is None and status == "confirmed":
        status = "unavailable"

    return {
        "name": objective,
        "value": value,
        "unit": unit,
        "status": status
    }


def calculate_decision_metrics(request, evidence):
    results = []

    for delivery in evidence["deliveries"]:
        primary = primary_metric(
            request,
            delivery,
            evidence["outcome_reports"]
        )

        secondary = secondary_metric(
            request,
            delivery,
            evidence["secondary_reports"]
        )

        results.append({
            "ad_variant_id": delivery["ad_id"],
            "scope": {
                "scope_id": delivery["scope_id"]
            },
            "primary": primary,
            "secondary": secondary
        })

    return results


if __name__ == "__main__":

    # Basic mathematical tests
    assert percentage(4, 100) == 4
    assert cost_per_outcome(90, 10) == 9
    assert safe_divide(100, 0) is None
    assert check_limit(8, "<=", 8) is True
    assert check_limit(9, "<=", 8) is False
    assert check_limit(85, ">=", 80) is True
    assert check_limit(None, "<=", 8) is None

    # Report status tests
    assert report_status({
        "reported_on": "2026-05-29",
        "settles_on": None
    }, "2026-06-05") == "confirmed"

    assert report_status({
        "reported_on": "2026-06-03",
        "settles_on": "2026-06-10"
    }, "2026-06-05") == "pending"

    assert report_status({
        "reported_on": "2026-06-10",
        "settles_on": None
    }, "2026-06-05") == "unavailable"

    print("All basic metric tests passed.")

    db = MarketingDatabase()
    request = db.get_requests(sample=True)[0]
    evidence = db.get_case_evidence(request)

    print("\nCASE:", request["case_id"])
    print("OBJECTIVE:", request["objective"])
    print("SUCCESS EVENT:", request["success_event"])

    results = calculate_decision_metrics(
        request, evidence
    )

    print("\nCALCULATED DECISION METRICS:")

    print(json.dumps(results, indent=2))

    print("\nSAMPLE EXPECTED METRICS:")

    with open(
        DATASET / "sample_output.csv",
        encoding="utf-8-sig",
        newline=""
    ) as file:
        for row in csv.DictReader(file):
            if row["case_id"] == request["case_id"]:
                print(json.dumps(
                    json.loads(
                        row["decision_metrics_json"]
                    ),
                    indent=2
                ))
                break

    print("\nBUDGET AND SCOPE INFORMATION:")

    for key in [
        "scopes",
        "ad_limits",
        "ads",
        "secondary_reports",
        "ab_tests"
    ]:
        print("\n" + "=" * 50)
        print(key.upper())
        print(json.dumps(evidence[key], indent=2))

    print("\nNET VALUE SAMPLE:")

    sample_requests = db.get_requests(sample=True)

    with open(
        DATASET / "sample_output.csv",
        encoding="utf-8-sig",
        newline=""
    ) as file:
        sample_outputs = {
            row["case_id"]: row
            for row in csv.DictReader(file)
        }

    for sample_request in sample_requests:
        if sample_request["objective"] == "net_value":
            print(json.dumps(
                sample_request,
                indent=2
            ))

            print(json.dumps(
                sample_outputs.get(
                    sample_request["case_id"]
                ),
                indent=2
            ))
            break

    print("\nMetric inspection completed.")
