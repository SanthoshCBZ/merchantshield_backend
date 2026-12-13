"""Demo WRM scraper that follows versioned extraction rules.

Live IRM scrape, MCC and report services stay the source of production
truth. This crew uses merchant website snapshots so the hackathon loop can
run without the Mongo tunnel, then improve those extraction rules after a
human approves the midnight comparison.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse


BASE_RULES = {
    "legalNameKeepSuffix": False,
    "cityFromFooter": False,
    "normalizeInr": False,
    "privacyAltPath": False,
    "phoneFromContact": False,
}

RULE_LABELS = {
    "legalNameKeepSuffix": "Keep legal-name suffix from the footer",
    "cityFromFooter": "Read city from footer and contact page",
    "normalizeInr": "Normalize ₹ prices to INR",
    "privacyAltPath": "Follow /privacy-policy when /privacy is missing",
    "phoneFromContact": "Read the phone number from the contact page",
}

FIELD_TO_RULE = {
    "legalNameScrapped": "legalNameKeepSuffix",
    "legalNameMatch": "legalNameKeepSuffix",
    "legalNameMatchPercentage": "legalNameKeepSuffix",
    "cityScrapped": "cityFromFooter",
    "cityMatch": "cityFromFooter",
    "currenciesFoundOnWebsite": "normalizeInr",
    "privacyPolicyPageUrl": "privacyAltPath",
    "privacyPolicyStatus": "privacyAltPath",
    "contactDetailsPhone": "phoneFromContact",
}

SNAPSHOTS = {
    "luminosindia.com": {
        "legal_short": "Luminos India",
        "legal_full": "Luminos India Private Limited",
        "dba": "Luminos",
        "city": "Bengaluru",
        "address": "14 MG Road, Bengaluru",
        "mcc": "5732",
        "lob": "Electronics",
        "phone": "9876543210",
        "email": "support@luminosindia.com",
        "currency_symbol": "₹",
        "privacy_path": "/privacy-policy",
        "about_path": "/about",
        "contact_path": "/contact",
    },
    "themefisher.com": {
        "legal_short": "Theme Fisher Technologies",
        "legal_full": "Theme Fisher Technologies LLP",
        "dba": "Theme Fisher",
        "city": "Mumbai",
        "address": "22 Linking Road, Mumbai",
        "mcc": "7372",
        "lob": "Software",
        "phone": "9820011122",
        "email": "hello@themefisher.com",
        "currency_symbol": "₹",
        "privacy_path": "/privacy-policy",
        "about_path": "/about",
        "contact_path": "/contact",
    },
    "advanbuy.in": {
        "legal_short": "Advanbuy Retail",
        "legal_full": "Advanbuy Retail Private Limited",
        "dba": "Advanbuy",
        "city": "Delhi",
        "address": "8 Connaught Place, Delhi",
        "mcc": "5311",
        "lob": "Department Store",
        "phone": "9811122233",
        "email": "care@advanbuy.in",
        "currency_symbol": "₹",
        "privacy_path": "/privacy-policy",
        "about_path": "/about",
        "contact_path": "/contact",
    },
    "freshbasket.co": {
        "legal_short": "Fresh Basket Foods",
        "legal_full": "Fresh Basket Foods LLP",
        "dba": "Fresh Basket",
        "city": "Pune",
        "address": "41 FC Road, Pune",
        "mcc": "5411",
        "lob": "Grocery",
        "phone": "9765432109",
        "email": "orders@freshbasket.co",
        "currency_symbol": "₹",
        "privacy_path": "/privacy-policy",
        "about_path": "/about",
        "contact_path": "/contact",
    },
    "silkroute.shop": {
        "legal_short": "Silk Route Apparels",
        "legal_full": "Silk Route Apparels Private Limited",
        "dba": "Silk Route",
        "city": "Jaipur",
        "address": "12 MI Road, Jaipur",
        "mcc": "5651",
        "lob": "Apparel",
        "phone": "01411234567",
        "email": "studio@silkroute.shop",
        "currency_symbol": "₹",
        "privacy_path": "/privacy-policy",
        "about_path": "/about",
        "contact_path": "/contact",
    },
}


def host_from_url(url: str) -> str:
    parsed = urlparse(url.strip())
    host = (parsed.netloc or parsed.path).lower()
    if host.startswith("www."):
        host = host[4:]
    return host.split("/")[0]


def snapshot_for(url: str) -> dict:
    host = host_from_url(url)
    if host in SNAPSHOTS:
        return {"host": host, **SNAPSHOTS[host]}
    label = host.split(".")[0].replace("-", " ").title() or "Merchant"
    return {
        "host": host,
        "legal_short": label,
        "legal_full": f"{label} Private Limited",
        "dba": label,
        "city": "Bengaluru",
        "address": f"1 Market Road, Bengaluru",
        "mcc": "5999",
        "lob": "Retail",
        "phone": "9800000000",
        "email": f"support@{host}",
        "currency_symbol": "₹",
        "privacy_path": "/privacy-policy",
        "about_path": "/about",
        "contact_path": "/contact",
    }


def merge_rules(current: dict | None, patch: dict | None = None) -> dict:
    rules = deepcopy(BASE_RULES)
    if current:
        rules.update({key: bool(value) for key, value in current.items()})
    if patch:
        rules.update({key: bool(value) for key, value in patch.items()})
    return rules


def scrape_website(url: str, rules: dict | None = None) -> dict:
    snap = snapshot_for(url)
    active = merge_rules(rules)
    created = datetime.now(timezone.utc)
    registered = (created - timedelta(days=820)).date().isoformat()
    expiry = (created + timedelta(days=410)).date().isoformat()
    host = snap["host"]
    legal = snap["legal_full"] if active["legalNameKeepSuffix"] else snap["legal_short"]
    city = snap["city"] if active["cityFromFooter"] else "No Data"
    currency = "INR" if active["normalizeInr"] else snap["currency_symbol"]
    privacy_url = f"https://{host}{snap['privacy_path']}" if active["privacyAltPath"] else "No Data"
    phone = snap["phone"] if active["phoneFromContact"] else "No Data"
    legal_match = "Yes" if legal == snap["legal_full"] else "No"
    city_match = "Yes" if city == snap["city"] else "No"
    report = {
        "legalNameInput": snap["legal_full"],
        "legalNameScrapped": legal,
        "legalNameMatch": legal_match,
        "legalNameMatchPercentage": "100" if legal_match == "Yes" else "72",
        "DBAInput": snap["dba"],
        "DBAScrapped": snap["dba"],
        "DBAMatch": "Yes",
        "city": snap["city"],
        "cityScrapped": city,
        "cityMatch": city_match,
        "additionalLob": snap["lob"],
        "reason": snap["lob"],
        "mccCodeInput": snap["mcc"],
        "productCategoryCode": snap["mcc"],
        "mccCodeMatch": "Yes",
        "UPIMCCinput": snap["mcc"],
        "upiMccScrapped": snap["mcc"],
        "upiMccCategory": snap["lob"],
        "upiMccMatch": "Yes",
        "description": f"{snap['dba']} sells {snap['lob'].lower()} products online.",
        "business_model": "B2C website",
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
        "aboutUsPageUrl": f"https://{host}{snap['about_path']}",
        "policyComplianceStatusContactUsPage": "Accessible",
        "contactUsPageUrl": f"https://{host}{snap['contact_path']}",
        "termsAndConditionStatus": "Accessible",
        "termsAndConditionPageUrl": f"https://{host}/terms",
        "privacyPolicyStatus": "Accessible" if privacy_url != "No Data" else "Missing",
        "privacyPolicyPageUrl": privacy_url,
        "shippingPolicyStatus": "Accessible",
        "shippingPolicyPageUrl": f"https://{host}/shipping",
        "refundPolicyStatus": "Accessible",
        "refundPolicyPageUrl": f"https://{host}/refund",
        "missingPolicyLinks": "No" if privacy_url != "No Data" else "Yes",
        "policyContainsValidPhone": "Yes" if phone != "No Data" else "No",
        "policyContainsValidEmail": "Yes",
        "securityKeywordsInPrivacyPage": "Yes",
        "companyNameInTermsPage": "Yes",
        "deliveryTimelineShipping": "Yes",
        "currenciesFoundOnWebsite": currency,
        "websiteContainsUnreasonablePrice": "No",
        "pricingInINR": "Yes",
        "minPriceListedInHomePage": "199",
        "maxPriceListedInHomePage": "2499",
        "isWebsiteContainLessThanTenProducts": "No",
        "dropShippingWebsite": "No",
        "contactDetailsEmail": snap["email"],
        "contactDetailsPhone": phone,
        "addressScrappedFromWebsite": snap["address"] if active["cityFromFooter"] else "No Data",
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
    evidence = {
        "host": host,
        "title": snap["legal_short"],
        "footerLegalName": snap["legal_full"],
        "footerCity": snap["city"],
        "contactPhone": snap["phone"],
        "privacyPath": snap["privacy_path"],
        "currencySymbol": snap["currency_symbol"],
        "pages": [
            f"https://{host}/",
            f"https://{host}{snap['about_path']}",
            f"https://{host}{snap['contact_path']}",
            f"https://{host}{snap['privacy_path']}",
        ],
        "rulesApplied": active,
    }
    return {"url": url, "host": host, "snapshot": snap, "evidence": evidence, "fields": report}


def ops_corrected_report(first: dict, snapshot: dict) -> dict:
    """OPS fills the values a reviewer would restore from website evidence."""
    final = dict(first)
    host = snapshot["host"]
    final["legalNameScrapped"] = snapshot["legal_full"]
    final["legalNameMatch"] = "Yes"
    final["legalNameMatchPercentage"] = "100"
    final["cityScrapped"] = snapshot["city"]
    final["cityMatch"] = "Yes"
    final["currenciesFoundOnWebsite"] = "INR"
    final["privacyPolicyPageUrl"] = f"https://{host}{snapshot['privacy_path']}"
    final["privacyPolicyStatus"] = "Accessible"
    final["missingPolicyLinks"] = "No"
    final["contactDetailsPhone"] = snapshot["phone"]
    final["policyContainsValidPhone"] = "Yes"
    final["addressScrappedFromWebsite"] = snapshot["address"]
    return final
