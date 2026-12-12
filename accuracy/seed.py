"""Deterministic demo cases that reproduce real WRM accuracy issues."""

from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from accuracy.catalog import CLIENTS, FIELDS, HDFC_CLIENT_ID
from accuracy.store import connect, dumps

IST = timezone(timedelta(hours=5, minutes=30))

MERCHANTS = [
    ("luminosindia.com", "Luminos India Private Limited", "Luminos", "Bengaluru", "5732", "Electronics"),
    ("themefisher.com", "Theme Fisher Technologies LLP", "Theme Fisher", "Mumbai", "7372", "Software"),
    ("advanbuy.in", "Advanbuy Retail Private Limited", "Advanbuy", "Delhi", "5311", "Department Store"),
    ("freshbasket.co", "Fresh Basket Foods LLP", "Fresh Basket", "Pune", "5411", "Grocery"),
    ("silkroute.shop", "Silk Route Apparels Private Limited", "Silk Route", "Jaipur", "5651", "Apparel"),
    ("nimbuspay.in", "Nimbus Pay Solutions Private Limited", "Nimbus Pay", "Hyderabad", "7399", "Business Services"),
    ("orbitkart.com", "Orbit Kart Commerce LLP", "Orbit Kart", "Chennai", "5964", "Direct Marketing"),
    ("cedarhome.in", "Cedar Home Living Private Limited", "Cedar Home", "Kochi", "5712", "Furniture"),
]


def _iso(day: datetime) -> str:
    return day.astimezone(timezone.utc).isoformat()


def _base_report(host: str, legal: str, dba: str, city: str, mcc: str, lob: str, created: datetime) -> dict:
    registered = (created - timedelta(days=820)).date().isoformat()
    expiry = (created + timedelta(days=410)).date().isoformat()
    return {
        "legalNameInput": legal,
        "legalNameScrapped": legal,
        "legalNameMatch": "Yes",
        "legalNameMatchPercentage": "100",
        "DBAInput": dba,
        "DBAScrapped": dba,
        "DBAMatch": "Yes",
        "city": city,
        "cityScrapped": city,
        "cityMatch": "Yes",
        "additionalLob": lob,
        "reason": lob,
        "mccCodeInput": mcc,
        "productCategoryCode": mcc,
        "mccCodeMatch": "Yes",
        "UPIMCCinput": mcc,
        "upiMccScrapped": mcc,
        "upiMccCategory": lob,
        "upiMccMatch": "Yes",
        "description": f"{dba} sells {lob.lower()} products online.",
        "business_model": "B2C marketplace" if "Kart" in dba else "B2C website",
        "websiteWorking": "Yes",
        "websiteRedirection": "No",
        "websiteRedirectionURL": "No Data",
        "httpStatusCode": "200",
        "readiness": "Ready",
        "pageLinksConnectivityCheckBrokenLinksSample": "No Data",
        "domainRegistered": "Yes",
        "domainRegistrationCompany": "GoDaddy.com LLC",
        "domainRegistrarRisk": "Low",
        "domainRegistrationDate": registered,
        "domainRegistrationExpiryDate": expiry,
        "domainActivefor": str((created.date() - datetime.fromisoformat(registered).date()).days),
        "domainExpiringin": str((datetime.fromisoformat(expiry).date() - created.date()).days),
        "domainRank": "184220",
        "sslCertificateCheck": "Valid",
        "suspicious": "No",
        "safety": "Safe",
        "phishing": "No",
        "spamming": "No",
        "malwarePresent": "No",
        "malwareRisk": "Low",
        "adultContentMonitoring": "No",
        "parkedDomain": "No",
        "aboutUsStatus": "Accessible",
        "aboutUsPageUrl": f"https://{host}/about",
        "policyComplianceStatusContactUsPage": "Accessible",
        "contactUsPageUrl": f"https://{host}/contact",
        "termsAndConditionStatus": "Accessible",
        "termsAndConditionPageUrl": f"https://{host}/terms",
        "privacyPolicyStatus": "Accessible",
        "privacyPolicyPageUrl": f"https://{host}/privacy",
        "shippingPolicyStatus": "Accessible",
        "shippingPolicyPageUrl": f"https://{host}/shipping",
        "refundPolicyStatus": "Accessible",
        "refundPolicyPageUrl": f"https://{host}/refund",
        "missingPolicyLinks": "No",
        "policyContainsValidPhone": "Yes",
        "policyContainsValidEmail": "Yes",
        "securityKeywordsInPrivacyPage": "Yes",
        "companyNameInTermsPage": "Yes",
        "deliveryTimelineShipping": "Yes",
        "currenciesFoundOnWebsite": "INR",
        "websiteContainsUnreasonablePrice": "No",
        "pricingInINR": "Yes",
        "minPriceListedInHomePage": "199",
        "maxPriceListedInHomePage": "2499",
        "isWebsiteContainLessThanTenProducts": "No",
        "dropShippingWebsite": "No",
        "contactDetailsEmail": f"support@{host}",
        "contactDetailsPhone": "9876543210",
        "addressScrappedFromWebsite": f"14 MG Road, {city}",
        "internationalAddressScrappedFromWebsite": "No",
        "bothInternationalDomesticAddressAvailable": "No",
        "onlyInternationalAddressAvailable": "No",
        "merchantIntelligence": "Yes",
        "merchantIntelligenceRating": "4.2",
        "merchantIntelligence_user_rating_count": "186",
        "pageHealthCheckContentAccessibilty": "content_acessible",
        "pageHealthCheckPageLoadingTime": "2.4",
        "PageLoadingTimeRisk": "Low",
        "giftCardExists": "No",
        "giftCardKeywordsFound": "No Data",
        "discoveredSocialUrls": f"https://instagram.com/{host.split('.')[0]}",
        "wallet_exists": "No",
        "wallet_keywords_found": "No Data",
    }


def _mutate(rng: random.Random, first: dict, final: dict, host: str) -> None:
    roll = rng.random()
    if roll < 0.46:
        scraped = first["legalNameScrapped"]
        first["legalNameScrapped"] = scraped.replace(" Private Limited", "").replace(" LLP", "")
        final["legalNameScrapped"] = scraped
        final["legalNameMatch"] = "Yes"
        first["legalNameMatch"] = "No"
        first["legalNameMatchPercentage"] = "72"
        final["legalNameMatchPercentage"] = "100"
    elif roll < 0.58:
        first["legalNameScrapped"] = "No Data"
        final["legalNameScrapped"] = final["legalNameInput"]
        first["legalNameMatch"] = "No"
        final["legalNameMatch"] = "Yes"
    if rng.random() < 0.22:
        first["cityScrapped"] = "No Data"
        final["cityScrapped"] = final["city"]
        first["cityMatch"] = "No"
        final["cityMatch"] = "Yes"
    if rng.random() < 0.18:
        first["productCategoryCode"] = "5999"
        final["productCategoryCode"] = final["mccCodeInput"]
        first["mccCodeMatch"] = "No"
        final["mccCodeMatch"] = "Yes"
    if rng.random() < 0.16:
        first["contactDetailsPhone"] = "No Data"
        final["contactDetailsPhone"] = "9876543210"
    if rng.random() < 0.12:
        first["privacyPolicyPageUrl"] = "No Data"
        final["privacyPolicyPageUrl"] = f"https://{host}/privacy-policy"
        first["privacyPolicyStatus"] = "Missing"
        final["privacyPolicyStatus"] = "Accessible"
    if rng.random() < 0.14:
        first["currenciesFoundOnWebsite"] = "₹"
        final["currenciesFoundOnWebsite"] = "INR"
    if rng.random() < 0.10:
        first["pageHealthCheckContentAccessibilty"] = "content_acessible"
        final["pageHealthCheckContentAccessibilty"] = "Yes"
    if rng.random() < 0.20:
        first["domainActivefor"] = str(int(first["domainActivefor"]) - rng.randint(2, 9))
        # Formula still holds on the final report; first API text drifted with the calendar.
        final["domainActivefor"] = first["domainActivefor"]
        # Keep final equal to current formula later in scoring via as_of = created date.
    if rng.random() < 0.08:
        first["websiteWorking"] = "No"
        final["websiteWorking"] = "Yes"
    if rng.random() < 0.07:
        first["addressScrappedFromWebsite"] = "No Data"
        final["addressScrappedFromWebsite"] = final["addressScrappedFromWebsite"] or f"14 MG Road, {final['city']}"


def _light_mutate(rng: random.Random, first: dict, final: dict, host: str, intensity: float) -> None:
    if rng.random() < intensity:
        _mutate(rng, first, final, host)
        return
    if rng.random() < intensity * 0.6:
        first["legalNameScrapped"] = "No Data"
        final["legalNameScrapped"] = final["legalNameInput"]
    if rng.random() < intensity * 0.35:
        first["cityScrapped"] = "No Data"
        final["cityScrapped"] = final["city"]
    if rng.random() < intensity * 0.25:
        first["productCategoryCode"] = "5999"
        final["productCategoryCode"] = final["mccCodeInput"]


def seed_accuracy(database_path) -> None:
    rng = random.Random(42)
    now = datetime(2026, 12, 12, 10, 14, tzinfo=timezone.utc)
    with connect(database_path) as connection:
        existing_clients = connection.execute("SELECT COUNT(*) AS n FROM clients").fetchone()["n"]
        if existing_clients == len(CLIENTS):
            return
    if existing_clients:
        from accuracy.store import reset_store

        reset_store(database_path)

    with connect(database_path) as connection:
        connection.executemany(
            "INSERT INTO clients (id, name) VALUES (?, ?)",
            [(client["id"], client["name"]) for client in CLIENTS],
        )
        cases = []
        case_index = 1
        for client_index, client in enumerate(CLIENTS):
            intensity = 0.72 if client["id"] == HDFC_CLIENT_ID else 0.18 + ((client_index % 7) * 0.07)
            case_count = 16 if client["id"] == HDFC_CLIENT_ID else 10
            for i in range(case_count):
                created = now - timedelta(days=(i * 2 + client_index) % 16, hours=rng.randint(1, 8))
                host, legal, dba, city, mcc, lob = MERCHANTS[(case_index + client_index) % len(MERCHANTS)]
                first = _base_report(host, legal, dba, city, mcc, lob, created)
                final = dict(first)
                _light_mutate(rng, first, final, host, intensity)
                pending_today = created.date() == now.date() and i % 3 == 0
                cases.append(
                    (
                        f"{client['id'][:8]}-{case_index:04d}",
                        client["id"],
                        f"WRM{70 + client_index:02d}{case_index:010d}",
                        f"https://{host}",
                        f"{client['name'].split()[0].upper()}-{created.strftime('%d%b').upper()}",
                        _iso(created),
                        None if pending_today else _iso(created + timedelta(hours=5)),
                        "COMPLETED",
                        None,
                        dumps(first),
                        dumps(final),
                    )
                )
                case_index += 1
        connection.executemany(
            """
            INSERT INTO cases (
                id, client_id, case_id, web_url, tag, created_at, completed_at,
                status, scored_at, first_api, final_report
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            cases,
        )
        assert {field["key"] for field in FIELDS}.issubset(set(_base_report("x.com", "A", "A", "Pune", "1234", "Retail", now)))
