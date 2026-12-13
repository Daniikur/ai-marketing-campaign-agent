
import sqlite3
import re
import csv
import json
from pathlib import Path
from contextlib import closing

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "dataset"


class MarketingDatabase:

    def query(self, database, sql, params=()):
        path = DATASET / f"{database}.sqlite"

        if not path.is_file():
            raise FileNotFoundError(path)

        with closing(sqlite3.connect(
            path.as_uri() + "?mode=ro", uri=True
        )) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(sql, params).fetchall()
            return [dict(row) for row in rows]

    def get_requests(self, sample=False):
        filename = (
            "sample_marketing_requests.csv"
            if sample else "marketing_requests.csv"
        )

        with open(
            DATASET / filename,
            encoding="utf-8-sig",
            newline=""
        ) as file:
            return list(csv.DictReader(file))

    def get_scopes(self, case_id):
        return self.query(
            "case_scopes",
            "SELECT * FROM case_scopes WHERE case_id = ?",
            (case_id,)
        )

    def get_deliveries(self, scope_ids, as_of):
        if not scope_ids:
            return []

        marks = ",".join("?" for _ in scope_ids)

        return self.query(
            "delivery_report",
            f"""
            SELECT * FROM delivery_report
            WHERE scope_id IN ({marks})
            AND delivery_date <= ?
            """,
            (*scope_ids, as_of)
        )

    def get_ads(self, ad_ids):
        if not ad_ids:
            return []

        marks = ",".join("?" for _ in ad_ids)

        return self.query(
            "ads",
            f"SELECT * FROM ads WHERE ad_id IN ({marks})",
            ad_ids
        )

    def get_reports(self, table, delivery_ids, as_of):
        allowed = {
            "outcome_reports",
            "secondary_reports",
            "ab_tests",
            "video_segment_metrics"
        }

        if table not in allowed:
            raise ValueError("Invalid report table")

        if not delivery_ids:
            return []

        marks = ",".join("?" for _ in delivery_ids)

        return self.query(
            table,
            f"""
            SELECT * FROM {table}
            WHERE delivery_id IN ({marks})
            AND reported_on <= ?
            """,
            (*delivery_ids, as_of)
        )

    def get_ad_limits(self, scope_ids, as_of):
        if not scope_ids:
            return []

        marks = ",".join("?" for _ in scope_ids)

        return self.query(
            "ad_limits",
            f"""
            SELECT * FROM ad_limits
            WHERE scope_id IN ({marks})
            AND reported_on <= ?
            AND effective_on <= ?
            """,
            (*scope_ids, as_of, as_of)
        )

    def get_case_evidence(self, request):
        case_id = request["case_id"]
        as_of = request["as_of"]

        scopes = self.get_scopes(case_id)
        scope_ids = [s["scope_id"] for s in scopes]

        deliveries = self.get_deliveries(
            scope_ids, as_of
        )

        # Peer reference scopes may have no case_id. Fetch only the named
        # extract, never broaden the rollout to other deliveries in that scope.
        known = {d["delivery_id"] for d in deliveries}
        for ref in sorted(set(re.findall(r"\bdelivery_\d+\b", request["question"])) - known):
            rows = self.query("delivery_report",
                "SELECT * FROM delivery_report WHERE delivery_id=? AND delivery_date<=?", (ref, as_of))
            for row in rows:
                peer = self.query("case_scopes",
                    "SELECT * FROM case_scopes WHERE scope_id=? AND case_id IS NULL", (row["scope_id"],))
                ads = self.get_ads([row["ad_id"]])
                if peer and ads and ads[0]["ad_source"] == "peer" and ads[0]["campaign_id"] == request["campaign_id"]:
                    deliveries.append(row)
                    scopes.extend(peer)

        delivery_ids = [
            d["delivery_id"] for d in deliveries
        ]

        ad_ids = sorted({
            d["ad_id"] for d in deliveries
        })

        evidence = {
            "request": request,
            "scopes": scopes,
            "deliveries": deliveries,
            "ads": self.get_ads(ad_ids),
            "ad_limits": self.get_ad_limits(
                scope_ids, as_of
            )
        }

        if 'new still-image ad' in request['question']:
            catalog = self.query('ads', "SELECT * FROM ads WHERE campaign_id=? AND ad_source='peer'",
                                 (request['campaign_id'],))
            evidence['ads'].extend(x for x in catalog if x['brand'] in request['question']
                                   and x['ad_id'] not in ad_ids)

        for table in [
            "outcome_reports",
            "secondary_reports",
            "ab_tests",
            "video_segment_metrics"
        ]:
            evidence[table] = self.get_reports(
                table, delivery_ids, as_of
            )

        return evidence


if __name__ == "__main__":
    db = MarketingDatabase()

    requests = db.get_requests(sample=True)
    evidence = db.get_case_evidence(requests[0])

    print("Sample requests:", len(requests))
    print("Case ID:", requests[0]["case_id"])
    print("Cutoff:", requests[0]["as_of"])

    print("\nRetrieved evidence:")

    for name, records in evidence.items():
        if isinstance(records, list):
            print(f"{name}: {len(records)} records")

    print("\nExample delivery:")
    if evidence["deliveries"]:
        print(json.dumps(
            evidence["deliveries"][0],
            indent=2
        ))

    print("\nDatabase retrieval completed.")
