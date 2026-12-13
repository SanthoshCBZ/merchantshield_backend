"""Agentic crew: scrape, report, OPS review, midnight compare, approve, deploy."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from accuracy.catalog import FIELD_BY_KEY, FIELDS, HDFC_CLIENT_ID
from accuracy.compare import compare_field, hint_for
from accuracy.scraper import (
    FIELD_TO_RULE,
    RULE_LABELS,
    host_from_url,
    merge_rules,
    ops_corrected_report,
    scrape_website,
    snapshot_for,
)
from accuracy.store import connect, dumps, loads

URL_PATTERN = re.compile(r"^https?://[^\s]+$", re.I)
STATUS_LABELS = {
    "shared": "Shared with OPS",
    "ops_reviewed": "Waiting for midnight",
    "awaiting_approval": "Waiting for human approval",
    "closed": "Closed",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _event(connection, run_id: str, stage: str, actor: str, detail: str) -> None:
    connection.execute(
        """
        INSERT INTO crew_events (run_id, stage, actor, detail, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (run_id, stage, actor, detail, _now()),
    )


def current_scraper(connection) -> dict:
    row = connection.execute(
        """
        SELECT version, status, rules, notes, created_at, deployed_at
        FROM scraper_versions
        WHERE status = 'deployed'
        ORDER BY version DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return {
            "version": 1,
            "status": "deployed",
            "rules": merge_rules(None),
            "notes": "Baseline scraper",
            "createdAt": None,
            "deployedAt": None,
        }
    return {
        "version": row["version"],
        "status": row["status"],
        "rules": merge_rules(loads(row["rules"])),
        "notes": row["notes"],
        "createdAt": row["created_at"],
        "deployedAt": row["deployed_at"],
    }


def _run_payload(row, events: list[dict] | None = None) -> dict:
    first = loads(row["first_report"]) if row["first_report"] else {}
    ops = loads(row["ops_report"]) if row["ops_report"] else {}
    comparison = loads(row["comparison"]) if row["comparison"] else None
    scrape = loads(row["scrape_payload"]) if row["scrape_payload"] else {}
    share = loads(row["share_packet"]) if row["share_packet"] else None
    return {
        "id": row["id"],
        "clientId": row["client_id"],
        "caseId": row["case_id"],
        "webUrl": row["web_url"],
        "host": row["host"],
        "tag": row["tag"],
        "status": row["status"],
        "statusLabel": STATUS_LABELS.get(row["status"], row["status"]),
        "scraperVersion": row["scraper_version"],
        "createdAt": row["created_at"],
        "scrapedAt": row["scraped_at"],
        "reportedAt": row["reported_at"],
        "sharedAt": row["shared_at"],
        "opsReviewedAt": row["ops_reviewed_at"],
        "comparedAt": row["compared_at"],
        "closedAt": row["closed_at"],
        "opsNote": row["ops_note"],
        "scrape": scrape,
        "firstReport": first,
        "opsReport": ops,
        "comparison": comparison,
        "sharePacket": share,
        "events": events or [],
    }


def _events_for(connection, run_id: str) -> list[dict]:
    rows = connection.execute(
        "SELECT stage, actor, detail, created_at FROM crew_events WHERE run_id = ? ORDER BY id",
        (run_id,),
    ).fetchall()
    return [
        {
            "stage": row["stage"],
            "actor": row["actor"],
            "detail": row["detail"],
            "createdAt": row["created_at"],
        }
        for row in rows
    ]


def _feature_payload(row) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "source": row["source"],
        "spec": loads(row["spec"]),
        "status": row["status"],
        "proposedBy": row["proposed_by"],
        "decidedBy": row["decided_by"],
        "decidedAt": row["decided_at"],
        "decisionNote": row["decision_note"],
        "developedAt": row["developed_at"],
        "deployedAt": row["deployed_at"],
        "createdAt": row["created_at"],
        "canDevelop": row["status"] == "approved",
        "canDeploy": row["status"] == "developed",
    }


def _improvement_payload(row) -> dict:
    return {
        "id": row["id"],
        "runId": row["run_id"],
        "fieldKey": row["field_key"],
        "ruleKey": row["rule_key"],
        "ruleLabel": RULE_LABELS.get(row["rule_key"], row["rule_key"]),
        "title": row["title"],
        "body": row["body"],
        "evidence": loads(row["evidence"]),
        "status": row["status"],
        "decidedBy": row["decided_by"],
        "decidedAt": row["decided_at"],
        "decisionNote": row["decision_note"],
        "createdAt": row["created_at"],
    }


def get_board(database_path: Path) -> dict:
    with connect(database_path) as connection:
        scraper = current_scraper(connection)
        runs = connection.execute(
            "SELECT * FROM crew_runs ORDER BY created_at DESC"
        ).fetchall()
        improvements = connection.execute(
            "SELECT * FROM improvements ORDER BY created_at DESC"
        ).fetchall()
        features = connection.execute(
            "SELECT * FROM feature_requests ORDER BY created_at DESC"
        ).fetchall()
        midnight = connection.execute(
            "SELECT * FROM midnight_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        pending_ops = sum(1 for row in runs if row["status"] == "shared")
        waiting_midnight = sum(1 for row in runs if row["status"] == "ops_reviewed")
        waiting_approval = sum(1 for row in improvements if row["status"] == "pending")
        approved = sum(1 for row in improvements if row["status"] == "approved")
        pending_features = sum(1 for row in features if row["status"] == "pending")
        approved_features = sum(1 for row in features if row["status"] == "approved")
        developed_features = sum(1 for row in features if row["status"] == "developed")
        return {
            "scraper": scraper,
            "loop": [
                {"id": "scrape", "label": "Scrape website", "detail": "The scraper reads the merchant website and writes the first report"},
                {"id": "review", "label": "Person reviews", "detail": "A reviewer checks the report, corrects fields and saves the final"},
                {"id": "share", "label": "Share with client", "detail": "The reviewed report is shared with the client"},
                {"id": "compare", "label": "Compare fields", "detail": "On demand, compare scraped values with the final and mark changed or unchanged fields"},
                {"id": "ai", "label": "AI analysis", "detail": "AI writes the analysis and suggests the scraper or code change"},
                {"id": "approval", "label": "User approval", "detail": "AI suggestions wait for a person before any code change"},
                {"id": "github", "label": "Code and GitHub", "detail": "Approved changes are written automatically and pushed to GitHub"},
                {"id": "deploy", "label": "Production deploy", "detail": "GitHub changes still need approval before production deploy"},
            ],
            "counts": {
                "runs": len(runs),
                "pendingOps": pending_ops,
                "waitingMidnight": waiting_midnight,
                "waitingApproval": waiting_approval,
                "approvedReady": approved,
                "pendingFeatures": pending_features,
                "approvedFeatures": approved_features,
                "developedFeatures": developed_features,
            },
            "runs": [_run_payload(row) for row in runs],
            "improvements": [_improvement_payload(row) for row in improvements],
            "features": [_feature_payload(row) for row in features],
            "lastMidnight": None
            if midnight is None
            else {
                "status": midnight["status"],
                "startedAt": midnight["started_at"],
                "finishedAt": midnight["finished_at"],
                "casesCompared": midnight["cases_compared"],
                "insightsCreated": midnight["insights_created"],
                "notes": midnight["notes"],
            },
        }


def get_run(database_path: Path, run_id: str) -> dict | None:
    with connect(database_path) as connection:
        row = connection.execute("SELECT * FROM crew_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        payload = _run_payload(row, _events_for(connection, run_id))
        payload["improvements"] = [
            _improvement_payload(item)
            for item in connection.execute(
                "SELECT * FROM improvements WHERE run_id = ? ORDER BY created_at",
                (run_id,),
            ).fetchall()
        ]
        payload["scraper"] = current_scraper(connection)
        return payload


def _next_case_id(connection) -> str:
    count = connection.execute("SELECT COUNT(*) AS n FROM crew_runs").fetchone()["n"]
    return f"WRMCR{count + 1:010d}"


def start_run(database_path: Path, url: str, client_id: str | None = None) -> dict:
    cleaned = (url or "").strip()
    if not URL_PATTERN.fullmatch(cleaned):
        raise ValueError("Website must include http:// or https://")
    host = host_from_url(cleaned)
    if not host or "." not in host:
        raise ValueError("Website host is not valid")
    now = _now()
    run_id = str(uuid.uuid4())
    client = client_id or HDFC_CLIENT_ID
    with connect(database_path) as connection:
        scraper = current_scraper(connection)
        scraped = scrape_website(cleaned, scraper["rules"])
        first = scraped["fields"]
        case_id = _next_case_id(connection)
        tag = f"CREW-{datetime.now(timezone.utc).strftime('%d%b').upper()}"
        share = {
            "to": "OPS team",
            "channel": "WRM review queue",
            "subject": f"{case_id} report ready for review",
            "summary": (
                f"Scraper v{scraper['version']} and the AI report agent finished {cleaned}. "
                "OPS should review designed fields against website evidence before delivery."
            ),
            "sharedAt": now,
        }
        connection.execute(
            """
            INSERT INTO crew_runs (
                id, client_id, case_id, web_url, host, tag, status, scraper_version,
                created_at, scraped_at, reported_at, shared_at, scrape_payload,
                first_report, share_packet
            ) VALUES (?, ?, ?, ?, ?, ?, 'shared', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                client,
                case_id,
                cleaned,
                host,
                tag,
                scraper["version"],
                now,
                now,
                now,
                now,
                dumps(scraped),
                dumps(first),
                dumps(share),
            ),
        )
        _event(connection, run_id, "scrape", "scraper-agent", f"Captured website evidence for {host} with scraper v{scraper['version']}.")
        _event(connection, run_id, "report", "ai-report-agent", "Wrote the designed-field report from scrape evidence.")
        _event(connection, run_id, "share", "share-agent", "Shared the report packet with the OPS review queue.")
        row = connection.execute("SELECT * FROM crew_runs WHERE id = ?", (run_id,)).fetchone()
        return _run_payload(row, _events_for(connection, run_id))


def submit_ops_review(database_path: Path, run_id: str, fields: dict | None, note: str | None, actor: str) -> dict:
    with connect(database_path) as connection:
        row = connection.execute("SELECT * FROM crew_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown crew run")
        if row["status"] != "shared":
            raise ValueError("This report is not waiting for OPS review")
        first = loads(row["first_report"])
        snapshot = snapshot_for(row["web_url"])
        final = ops_corrected_report(first, snapshot)
        if fields:
            for key, value in fields.items():
                if key in first or key in FIELD_BY_KEY:
                    final[key] = value
        now = _now()
        connection.execute(
            """
            UPDATE crew_runs
            SET status = 'ops_reviewed', ops_reviewed_at = ?, ops_report = ?, ops_note = ?
            WHERE id = ?
            """,
            (now, dumps(final), (note or "").strip() or None, run_id),
        )
        _event(connection, run_id, "ops", actor, "OPS reviewed the report and saved the final designed fields.")
        updated = connection.execute("SELECT * FROM crew_runs WHERE id = ?", (run_id,)).fetchone()
        return _run_payload(updated, _events_for(connection, run_id))


def _proposal_for(rule_key: str, field_key: str, first_value: str, final_value: str, host: str) -> dict:
    titles = {
        "legalNameKeepSuffix": "Keep the full legal name from the footer",
        "cityFromFooter": "Read city from the footer and contact page",
        "normalizeInr": "Normalize rupee prices to INR",
        "privacyAltPath": "Follow the live privacy-policy path",
        "phoneFromContact": "Capture the contact-page phone number",
    }
    bodies = {
        "legalNameKeepSuffix": (
            f"OPS restored the legal name on {host} from '{first_value}' to '{final_value}'. "
            "The scraper should keep Private Limited, LLP and similar suffixes."
        ),
        "cityFromFooter": (
            f"OPS filled city on {host} as '{final_value}' after the first report left it empty. "
            "The scraper should read the footer and contact page before writing No Data."
        ),
        "normalizeInr": (
            f"OPS changed currency on {host} from '{first_value}' to '{final_value}'. "
            "The scraper should normalize ₹ to INR before the report is shared."
        ),
        "privacyAltPath": (
            f"OPS restored the privacy URL on {host} to '{final_value}'. "
            "The scraper should try /privacy-policy when /privacy is missing."
        ),
        "phoneFromContact": (
            f"OPS filled the phone number on {host} as '{final_value}'. "
            "The scraper should read the contact page before writing No Data."
        ),
    }
    return {
        "title": titles[rule_key],
        "body": bodies[rule_key],
        "evidence": {
            "host": host,
            "fieldKey": field_key,
            "firstValue": first_value,
            "opsValue": final_value,
            "ruleKey": rule_key,
        },
    }


def run_midnight(database_path: Path) -> dict:
    started = _now()
    compared = 0
    created = 0
    with connect(database_path) as connection:
        scraper = current_scraper(connection)
        pending = connection.execute(
            "SELECT * FROM crew_runs WHERE status = 'ops_reviewed'"
        ).fetchall()
        existing_rules = {
            row["rule_key"]
            for row in connection.execute(
                "SELECT rule_key FROM improvements WHERE status IN ('pending', 'approved')"
            ).fetchall()
        }
        deployed_rules = scraper["rules"]
        for row in pending:
            first = loads(row["first_report"])
            final = loads(row["ops_report"])
            as_of = datetime.fromisoformat(row["ops_reviewed_at"] or row["created_at"])
            rows = []
            issues = []
            for field in FIELDS:
                result = compare_field(field["key"], first, final, as_of)
                result["hint"] = hint_for(result["outcome"], result["fieldKind"])
                rows.append(result)
                if not result["accurate"]:
                    issues.append(result)
            comparison = {
                "compared": len(rows),
                "issues": len(issues),
                "accurate": len(rows) - len(issues),
                "accuracyPct": round(((len(rows) - len(issues)) / len(rows)) * 100, 2) if rows else 0,
                "rows": issues,
            }
            now = _now()
            next_status = "closed" if not issues else "awaiting_approval"
            connection.execute(
                """
                UPDATE crew_runs
                SET status = ?, compared_at = ?, comparison = ?, closed_at = ?
                WHERE id = ?
                """,
                (next_status, now, dumps(comparison), now if next_status == "closed" else None, row["id"]),
            )
            _event(
                connection,
                row["id"],
                "midnight",
                "midnight-agent",
                f"Compared first report with OPS final: {len(issues)} designed-field issues.",
            )
            compared += 1
            seen_rules = set()
            for issue in issues:
                rule_key = FIELD_TO_RULE.get(issue["reportKey"])
                if not rule_key or rule_key in seen_rules:
                    continue
                seen_rules.add(rule_key)
                if deployed_rules.get(rule_key) or rule_key in existing_rules:
                    continue
                proposal = _proposal_for(
                    rule_key,
                    issue["reportKey"],
                    issue["rawValue"],
                    issue["finalValue"],
                    row["host"],
                )
                improvement_id = str(uuid.uuid4())
                connection.execute(
                    """
                    INSERT INTO improvements (
                        id, run_id, field_key, rule_key, title, body, evidence, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (
                        improvement_id,
                        row["id"],
                        issue["reportKey"],
                        rule_key,
                        proposal["title"],
                        proposal["body"],
                        dumps(proposal["evidence"]),
                        now,
                    ),
                )
                existing_rules.add(rule_key)
                created += 1
                _event(
                    connection,
                    row["id"],
                    "insight",
                    "insight-agent",
                    f"Proposed scraper rule {rule_key} from the OPS correction.",
                )
        finished = _now()
        connection.execute(
            """
            INSERT INTO midnight_runs (status, started_at, finished_at, cases_compared, insights_created, notes)
            VALUES ('completed', ?, ?, ?, ?, ?)
            """,
            (
                started,
                finished,
                compared,
                created,
                "Midnight comparison against OPS-reviewed reports. Insights wait for human approval.",
            ),
        )
    board = get_board(database_path)
    board["midnight"] = {
        "casesCompared": compared,
        "insightsCreated": created,
        "startedAt": started,
    }
    return board


def decide_improvement(database_path: Path, improvement_id: str, decision: str, note: str | None, actor: str) -> dict:
    if decision not in {"approved", "rejected"}:
        raise ValueError("Decision must be approved or rejected")
    with connect(database_path) as connection:
        row = connection.execute("SELECT * FROM improvements WHERE id = ?", (improvement_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown improvement")
        if row["status"] != "pending":
            raise ValueError("This proposal already has a human decision")
        now = _now()
        connection.execute(
            """
            UPDATE improvements
            SET status = ?, decided_by = ?, decided_at = ?, decision_note = ?
            WHERE id = ?
            """,
            (decision, actor, now, (note or "").strip() or None, improvement_id),
        )
        if row["run_id"]:
            _event(
                connection,
                row["run_id"],
                "approval",
                actor,
                f"Human {decision} scraper change {row['rule_key']}.",
            )
            pending = connection.execute(
                "SELECT COUNT(*) AS n FROM improvements WHERE run_id = ? AND status = 'pending'",
                (row["run_id"],),
            ).fetchone()["n"]
            approved = connection.execute(
                "SELECT COUNT(*) AS n FROM improvements WHERE run_id = ? AND status = 'approved'",
                (row["run_id"],),
            ).fetchone()["n"]
            if pending == 0 and approved == 0:
                connection.execute(
                    "UPDATE crew_runs SET status = 'closed', closed_at = ? WHERE id = ? AND status = 'awaiting_approval'",
                    (now, row["run_id"]),
                )
        updated = connection.execute("SELECT * FROM improvements WHERE id = ?", (improvement_id,)).fetchone()
        return _improvement_payload(updated)


def propose_feature(database_path: Path, title: str, body: str, spec: dict | None, actor: str) -> dict:
    cleaned_title = (title or "").strip()
    cleaned_body = (body or "").strip()
    if len(cleaned_title) < 4:
        raise ValueError("Feature title is required")
    if len(cleaned_body) < 8:
        raise ValueError("Feature description is required")
    feature_id = str(uuid.uuid4())
    now = _now()
    with connect(database_path) as connection:
        connection.execute(
            """
            INSERT INTO feature_requests (
                id, title, body, source, spec, status, proposed_by, created_at
            ) VALUES (?, ?, ?, 'manual', ?, 'pending', ?, ?)
            """,
            (feature_id, cleaned_title, cleaned_body, dumps(spec or {}), actor, now),
        )
        row = connection.execute("SELECT * FROM feature_requests WHERE id = ?", (feature_id,)).fetchone()
        return _feature_payload(row)


def decide_feature(database_path: Path, feature_id: str, decision: str, note: str | None, actor: str) -> dict:
    if decision not in {"approved", "rejected"}:
        raise ValueError("Decision must be approved or rejected")
    with connect(database_path) as connection:
        row = connection.execute("SELECT * FROM feature_requests WHERE id = ?", (feature_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown feature")
        if row["status"] != "pending":
            raise ValueError("This feature already has a human development decision")
        now = _now()
        connection.execute(
            """
            UPDATE feature_requests
            SET status = ?, decided_by = ?, decided_at = ?, decision_note = ?
            WHERE id = ?
            """,
            (decision, actor, now, (note or "").strip() or None, feature_id),
        )
        updated = connection.execute("SELECT * FROM feature_requests WHERE id = ?", (feature_id,)).fetchone()
        return _feature_payload(updated)


def develop_feature(database_path: Path, feature_id: str, actor: str) -> dict:
    with connect(database_path) as connection:
        row = connection.execute("SELECT * FROM feature_requests WHERE id = ?", (feature_id,)).fetchone()
        if row is None:
            raise KeyError("Unknown feature")
        if row["status"] != "approved":
            raise ValueError("Human approval is required before this feature can be developed")
        now = _now()
        connection.execute(
            """
            UPDATE feature_requests
            SET status = 'developed', developed_at = ?
            WHERE id = ?
            """,
            (now, feature_id),
        )
        updated = connection.execute("SELECT * FROM feature_requests WHERE id = ?", (feature_id,)).fetchone()
        payload = _feature_payload(updated)
        payload["developedBy"] = actor
        return payload


def deploy_approved(database_path: Path, actor: str) -> dict:
    with connect(database_path) as connection:
        approved = connection.execute(
            "SELECT * FROM improvements WHERE status = 'approved'"
        ).fetchall()
        developed = connection.execute(
            "SELECT * FROM feature_requests WHERE status = 'developed'"
        ).fetchall()
        if not approved and not developed:
            raise ValueError("No human-approved scraper changes or developed features are waiting to deploy")
        scraper = current_scraper(connection)
        patch = {row["rule_key"]: True for row in approved}
        rules = merge_rules(scraper["rules"], patch)
        for feature in developed:
            spec = loads(feature["spec"])
            rule_key = spec.get("ruleKey")
            if rule_key:
                rules[rule_key] = True
        version = scraper["version"] + 1
        now = _now()
        connection.execute(
            "UPDATE scraper_versions SET status = 'retired' WHERE status = 'deployed'"
        )
        connection.execute(
            """
            INSERT INTO scraper_versions (version, status, rules, notes, created_at, deployed_at)
            VALUES (?, 'deployed', ?, ?, ?, ?)
            """,
            (
                version,
                dumps(rules),
                (
                    f"Deployed after human approval of {len(approved)} scraper change(s) "
                    f"and {len(developed)} developed feature(s)."
                ),
                now,
                now,
            ),
        )
        connection.execute(
            "UPDATE improvements SET status = 'deployed' WHERE status = 'approved'"
        )
        connection.execute(
            "UPDATE feature_requests SET status = 'deployed', deployed_at = ? WHERE status = 'developed'",
            (now,),
        )
        run_ids = {row["run_id"] for row in approved if row["run_id"]}
        for run_id in run_ids:
            pending = connection.execute(
                "SELECT COUNT(*) AS n FROM improvements WHERE run_id = ? AND status = 'pending'",
                (run_id,),
            ).fetchone()["n"]
            if pending == 0:
                connection.execute(
                    "UPDATE crew_runs SET status = 'closed', closed_at = ? WHERE id = ?",
                    (now, run_id),
                )
            _event(
                connection,
                run_id,
                "deploy",
                actor,
                f"Deployed scraper v{version} with human-approved rules.",
            )
        return {
            "scraper": current_scraper(connection),
            "deployed": [_improvement_payload(row) | {"status": "deployed"} for row in approved],
            "features": [_feature_payload(row) | {"status": "deployed"} for row in developed],
        }


def seed_features(database_path: Path) -> None:
    with connect(database_path) as connection:
        existing = connection.execute("SELECT COUNT(*) AS n FROM feature_requests").fetchone()["n"]
        if existing:
            return
        now = _now()
        connection.execute(
            """
            INSERT INTO feature_requests (
                id, title, body, source, spec, status, proposed_by, created_at
            ) VALUES (?, ?, ?, 'insight', ?, 'pending', 'insight-agent', ?)
            """,
            (
                str(uuid.uuid4()),
                "Read refund timeline from the policy page",
                "OPS repeatedly restores delivery and refund timing after the first report. Develop a scraper feature that reads the refund policy page only after a human approves the work.",
                dumps({"ruleKey": "refundTimelineFromPolicy", "page": "refund"}),
                now,
            ),
        )


def seed_crew(database_path: Path) -> None:
    with connect(database_path) as connection:
        existing = connection.execute("SELECT COUNT(*) AS n FROM scraper_versions").fetchone()["n"]
        already_seeded = existing > 0
        if not already_seeded:
            now = _now()
            connection.execute(
                """
                INSERT INTO scraper_versions (version, status, rules, notes, created_at, deployed_at)
                VALUES (1, 'deployed', ?, ?, ?, ?)
                """,
                (
                    dumps(merge_rules(None)),
                    "Baseline WRM scraper. Suffix, city, INR, privacy path and phone rules wait for human approval.",
                    now,
                    now,
                ),
            )
    if already_seeded:
        seed_features(database_path)
        return

    start_run(database_path, "https://luminosindia.com")
    compared = start_run(database_path, "https://advanbuy.in")
    submit_ops_review(
        database_path,
        compared["id"],
        None,
        "OPS completed the Advanbuy report for midnight comparison.",
        "ops-analyst",
    )
    run_midnight(database_path)
    waiting_midnight = start_run(database_path, "https://themefisher.com")
    submit_ops_review(
        database_path,
        waiting_midnight["id"],
        None,
        "OPS restored legal name, city, phone, INR and privacy URL from the website.",
        "ops-analyst",
    )
    seed_features(database_path)
