# MerchantShield Auth API

A small FastAPI login/register backend with SQLite storage and bearer-token
authentication.

## Run locally (Windows PowerShell)

From the project root:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:JWT_SECRET_KEY = (.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))")
.\.venv\Scripts\python.exe -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

The API is available at `http://127.0.0.1:8000`. Interactive API docs are at
`http://127.0.0.1:8000/docs`. The SQLite database is created as `users.db` in
this folder the first time the app starts. Set a stable, private
`JWT_SECRET_KEY` in the environment for deployments; changing it invalidates
existing tokens.

## Test with Postman

All request bodies below use **Body → raw → JSON** and the
`Content-Type: application/json` header.

### Register

- Method: `POST`
- URL: `http://127.0.0.1:8000/auth/register`
- Body:

```json
{
  "email": "alex@example.com",
  "password": "StrongPass123",
  "full_name": "Alex Smith"
}
```

Success returns `201 Created`, a user object, and an `access_token`.
The password is never included in the response. A repeated email returns
`409 Conflict`; a password shorter than eight characters returns `422`.

### Login

- Method: `POST`
- URL: `http://127.0.0.1:8000/auth/login`
- Body:

```json
{
  "email": "alex@example.com",
  "password": "StrongPass123"
}
```

Success returns `200 OK` with a fresh access token. Incorrect credentials
return `401 Unauthorized`.

### Get the logged-in user

- Method: `GET`
- URL: `http://127.0.0.1:8000/auth/me`
- In **Authorization**, choose **Bearer Token** and paste the
  `access_token` from the register or login response.

The token expires after 60 minutes. Missing, invalid, or expired tokens return
`401 Unauthorized`.

## Run tests

```powershell
py -m pytest
```

## Scraping comparison API

All routes below require the existing bearer token. Comparison results, analytics,
and AI reports from MongoDB are visible to the configured internal account. The PUT
routes also support optional API uploads scoped to the authenticated account.

| Method and path | Purpose |
| --- | --- |
| PUT `/scraping/records` | Import a complete scraped snapshot |
| PUT `/scraping/edits` | Import an individual manual edit |
| GET `/scraping/comparisons` | Browse comparisons, with optional `category`, `record_id`, `comparison_status`, and `analysis_status` filters |
| GET `/scraping/analytics` | Get daily counts by category and comparison status, with optional inclusive UTC `from_date` and `to_date` filters |
| GET `/scraping/reports` | Browse category metrics and AI insights, with optional `category`, `limit`, and `offset` |

Example scraped snapshot:

```json
{"record_id":"listing-123:snapshot-1","fields":{"name":"Example Store","address":null}}
```

Example operations edit:

```json
{"edit_id":"edit-456","record_id":"listing-123:snapshot-1","field_name":"name","category":"merchant_details","edited_value":"Example Store Ltd"}
```

Use a stable record ID for each scraped snapshot and a stable edit ID for each
manual edit event. Replaying identical input is safe. Reusing an ID with
different content returns HTTP 409. An edit waits until its snapshot arrives.
The comparison status is `changed`, `unchanged`, or `missing_scraped_field`.
A missing field and a field containing JSON null have distinct statuses.
Analytics count compared manual edits and group by comparison date. To page
through comparisons, pass the returned `next_after_id` as `after_id`.

## Scheduled jobs

The default comparison source is MongoDB database `merchantai`. The job reads
`bulk_web_risk_raw_collection` and `bulk_web_risk_analysis_report`, matching
completed reports by `tag_id`, `caseId`, and `riskId`. The source `tag` supplies
the tag name and, when a source `tagId` is absent, supplies the input for a
stable derived ID. Results also retain the website. When multiple raw snapshots
match, it uses the earliest available `createdAt` and breaks ties by `_id`.
It stores both values for differing fields, including fields present on only one
side, and excludes record identifiers, timestamps, and workflow metadata.
`scraped_present` and `edited_present` distinguish an absent field from a null
value. It compares raw and final values, so differences
may include automated changes. Repeated runs skip previously observed value pairs.

Set `MERCHANTAI_MONGO_URI` if MongoDB uses an address other than
`mongodb://localhost:27017`. Set `MERCHANTAI_OWNER_EMAIL` to the email of a
registered internal API account authorized to view the imported comparisons for
all clients in these collections. The cron reads MongoDB and writes results to
the API's SQLite database and publishes them to
`merchantai.bulk_web_risk_comparison_results`. The MongoDB collection has a
validator and indexes for owner/case, owner/category/date, and
owner/tag/case/risk lookups. The comparisons API supports `tag_id`, `tag_name`,
`case_id`, `risk_id`, and `website` filters. The next
comparison run also publishes previously saved MongoDB differences and any
pending analysis status updates. MongoDB writes are retried on subsequent runs.
The API and both crons should use Python 3.12 or later.
Use `compare --source uploaded` to compare data submitted through the PUT endpoints.

Run once from the repository on Windows:

```powershell
.\.venv\Scripts\python.exe -m comparison_jobs compare
.\.venv\Scripts\python.exe -m comparison_jobs analyze
```

Both jobs and the API use `users.db` by default. Set
`MERCHANTSHIELD_DATABASE` to the same absolute SQLite path in each process to
use another file. The MongoDB comparison scans completed reports in batches.
Each analysis invocation processes up to 2,000 pending differences. Schedule
the two commands in Windows Task Scheduler with the repository as the working
directory, or use the following Linux crontab with your deployment paths:

```cron
*/5 * * * * cd /srv/merchantshield && .venv/bin/python -m comparison_jobs compare
2-59/10 * * * * cd /srv/merchantshield && .venv/bin/python -m comparison_jobs analyze
```

These schedules compare every five minutes and analyze every ten minutes
starting at minute 02 of each hour. Supply configuration in the scheduler's
process environment.

Set `COMPARISON_AI_URL` to your team's HTTP analysis agent. The job sends
`POST` requests with JSON containing `category` and `metrics`. Metrics contain
`total`, `by_status`, and `by_field`, with per-field counts by comparison status.
The payload contains field labels and counts. An optional `COMPARISON_AI_TOKEN`
sets the Bearer Authorization header. The agent returns HTTP 2xx and JSON:

```json
{"summary":"Two name corrections were observed.","issues":["Names frequently omit the legal suffix."],"recommendations":["Check the legal-name selector."]}
```

Completed reports and their comparison statuses are stored in one transaction.
A failed agent call leaves the comparisons eligible for retry. A crashed job's
claim expires after five minutes.

To enable email delivery on the analysis schedule, set `COMPARISON_REPORT_TO`
to the authorized report recipient and configure `COMPARISON_REPORT_FROM` and
`COMPARISON_SMTP_HOST`. SMTP uses TLS on port 465 by default, configurable with
`COMPARISON_SMTP_PORT`. Set `COMPARISON_SMTP_USER` and
`COMPARISON_SMTP_PASSWORD` if the server requires authentication. The recipient
is deployment-wide and receives reports for every account on that deployment.
Delivery is retried until recorded as sent. A crash after SMTP acceptance can
result in a duplicate email with the same report ID.
