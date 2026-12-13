"""Turn category accuracy stats into analyst-facing insights."""

from __future__ import annotations

from accuracy.catalog import CATEGORY_BY_ID
from accuracy.compare import pct


def build_insights(overview: dict, categories: list[dict], fields: list[dict]) -> list[dict]:
    insights: list[dict] = []
    compared = overview.get("compared") or 0
    if not compared:
        return [
            {
                "id": "empty",
                "severity": "info",
                "title": "No scored category fields yet",
                "body": "Score completed cases to generate accuracy issues and insights.",
                "action": "Use Score completed cases. Scoring runs on demand, with no nightly cron.",
            }
        ]

    api_accuracy = overview.get("apiAccuracyPct") or 0
    if api_accuracy < 70:
        insights.append(
            {
                "id": "api-quality",
                "severity": "high",
                "title": f"API accuracy is {api_accuracy:.1f}%",
                "body": "More than three in ten API fields are being corrected before the final report.",
                "action": "Start with the weakest API fields below. Those corrections are extractor or mapping bugs.",
            }
        )
    elif api_accuracy < 90:
        insights.append(
            {
                "id": "api-quality",
                "severity": "medium",
                "title": f"API accuracy is {api_accuracy:.1f}%",
                "body": "The delivered report still depends on analyst correction for a visible share of API fields.",
                "action": "Review mismatch and miss counts by category before the next client batch.",
            }
        )
    else:
        insights.append(
            {
                "id": "api-quality",
                "severity": "low",
                "title": f"API accuracy is {api_accuracy:.1f}%",
                "body": "Most designed API fields survive into the final report without analyst edits.",
                "action": "Keep watching miss-heavy fields; empty first snapshots are still expensive to repair.",
            }
        )

    ranked = sorted(categories, key=lambda row: (row["accuracyPct"], -row["issues"]))
    if ranked:
        weakest = ranked[0]
        insights.append(
            {
                "id": "weakest-category",
                "severity": "high" if weakest["accuracyPct"] < 75 else "medium",
                "title": f"{weakest['label']} is the weakest category",
                "body": (
                    f"{weakest['label']} is {weakest['accuracyPct']:.1f}% accurate across "
                    f"{weakest['compared']} field comparisons, with {weakest['issues']} issues."
                ),
                "action": weakest["summary"],
                "category": weakest["id"],
            }
        )

    worst_fields = sorted(fields, key=lambda row: (-row["issues"], row["accuracyPct"]))[:3]
    for field in worst_fields:
        if field["issues"] <= 0:
            continue
        miss = field["miss"]
        error = field["error"]
        formula_fail = field["formulaFail"]
        if miss >= error and miss >= formula_fail:
            issue = f"{miss} API misses — the first snapshot was empty"
            action = "Improve extraction coverage for this report key."
        elif formula_fail > error:
            issue = f"{formula_fail} formula failures"
            action = "Check the auto-calc formula and the source API field it reads."
        else:
            issue = f"{error} API mismatches — the delivered value was rewritten"
            action = "Compare first API vs final on the field page and fix mapping or scrape rules."
        insights.append(
            {
                "id": f"field-{field['reportKey']}",
                "severity": "high" if field["accuracyPct"] < 70 else "medium",
                "title": f"{field['reportValue']} needs attention",
                "body": f"{field['reportValue']} is {field['accuracyPct']:.1f}% accurate. {issue}.",
                "action": action,
                "reportKey": field["reportKey"],
                "category": field["category"],
            }
        )

    formula_ok = overview.get("formulaOk") or 0
    changed = overview.get("changedYes") or 0
    if formula_ok and changed:
        drift_share = pct(formula_ok, changed)
        if drift_share >= 15:
            insights.append(
                {
                    "id": "formula-drift",
                    "severity": "info",
                    "title": "Some changes are formula drift, not API bugs",
                    "body": (
                        f"{formula_ok} auto-calc rows are formula-correct even though first API text changed. "
                        "Domain Active For / Expiring In often move with the calendar."
                    ),
                    "action": "Do not send formula-OK rows to extractor owners. Keep them in the auto-calc review.",
                }
            )

    pending = overview.get("pending") or 0
    if pending:
        insights.append(
            {
                "id": "pending",
                "severity": "medium",
                "title": f"{pending} completed cases are waiting to be scored",
                "body": "New completions are scored on demand. There is no overnight cron holding this dashboard back.",
                "action": "Score completed cases to refresh category accuracy and insights.",
            }
        )
    return insights


def category_issue_label(category_id: str) -> str:
    category = CATEGORY_BY_ID.get(category_id)
    return category["label"] if category else category_id
