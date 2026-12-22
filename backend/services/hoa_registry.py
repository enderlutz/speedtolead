"""Texas Real Estate Commission HOA management-certificate registry, filtered
to Greater Houston property owners' associations (brief 2026-12-19, Appendix
A, ported as is: same counties, cities, fallbacks, priorities and ids).

The registry is public government data, not an email list. Its city/ZIP can
be a management company's mailing address, so geography found only through
the city+ZIP fallback is labelled for review. Grouping by name+city is a
guess (provisional), never an automatic merge.

`fetch_registry()` is the only network call; everything else is pure so the
tests can feed it rows.
"""
from __future__ import annotations

import collections
import datetime
import hashlib
import json
import re
import urllib.request

DATASET_PAGE = "https://data.texas.gov/dataset/TREC-HOA-Management-Certificates/8auc-hzdi"
API_URL = "https://data.texas.gov/resource/8auc-hzdi.json?$limit=50000"
USER_AGENT = "Sterling-HOA-Registry-Research/1.0"

COUNTIES = ["Harris", "Montgomery", "Fort Bend", "Galveston", "Brazoria", "Waller", "Liberty", "Chambers", "Austin"]
CORE_CITIES = {
    "cypress", "katy", "spring", "the woodlands", "woodlands", "magnolia", "tomball", "kingwood", "richmond",
    "fulshear", "conroe", "sugar land", "humble", "hockley", "jersey village", "pinehurst", "montgomery",
    "porter", "new caney", "missouri city",
}
OTHER_CITIES = {
    "houston", "bellaire", "west university place", "pasadena", "baytown", "league city", "friendswood",
    "pearland", "manvel", "alvin", "webster", "clear lake", "seabrook", "kemah", "dickinson", "texas city",
    "galveston", "la porte", "deer park", "south houston", "stafford", "rosenberg", "brookshire", "waller",
    "hempstead", "sealy", "crosby", "highlands", "channelview", "huffman", "dayton", "liberty",
    "mont belvieu", "angleton", "freeport", "lake jackson", "clute", "sweeny", "richwood", "west columbia",
    "anahuac", "bellville", "wallis", "east bernard", "needville", "orchard", "simonton", "beasley", "fresno",
    "arcola", "splendora", "patton village", "roman forest", "cut and shoot", "willis", "oak ridge north",
    "shenandoah", "panorama village", "stagecoach", "plantersville", "bunker hill village", "hedwig village",
    "hunters creek village", "piney point village", "hilshire village", "spring valley village", "el lago",
    "taylor lake village", "nassau bay", "santa fe", "hitchcock", "jamaica beach", "san leon", "bacliff",
    "port bolivar", "sargent", "surfside beach",
}
GENERIC_COUNTY = {"", "tx", "texas", "tx texas", "texas tx", "n a", "na", "unknown", "none"}
HOUSTON_ZIP3 = {"770", "773", "774", "775", "776"}
COMMERCIAL_RE = re.compile(r"\b(commercial|business park|professional park|office park|industrial|warehouse|retail)\b")


def norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").casefold()).strip()


def ncity(s) -> str:
    s = norm(s)
    return re.sub(r"\s+(tx|texas)$", "", s).replace("kkingwood", "kingwood")


def cname(s) -> str:
    return re.sub(r"\b(incorporated|inc|corp|corporation|llc)\b$", "", norm(s)).strip()


def matched_counties(county) -> list[str]:
    c = norm(county).replace("brazorial", "brazoria")
    return [k for k in COUNTIES if re.search(r"\b" + re.escape(k.lower()) + r"\b", c)]


def zip_prefix(z) -> str:
    m = re.match(r"\d{5}", z or "")
    return m[0] if m else ""


def record_id(certificate_url: str) -> str:
    return "TREC-" + hashlib.sha256(certificate_url.encode()).hexdigest()[:16]


def group_id(name: str, city: str) -> str:
    return "HOA-" + hashlib.sha256((cname(name) + "|" + ncity(city)).encode()).hexdigest()[:15]


def certificate_url(row: dict) -> str:
    cert = row.get("certificate")
    if isinstance(cert, dict):
        return cert.get("url") or ""
    return ""


def fetch_registry(timeout: int = 90) -> list[dict]:
    """The whole public dataset, one request. Raises on anything unexpected:
    the caller stops and reports the blocker rather than importing a part."""
    req = urllib.request.Request(API_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as response:  # noqa: S310 (fixed public https URL)
        raw = json.load(response)
    check_complete(raw)
    return raw


def check_complete(raw) -> None:
    if not isinstance(raw, list) or len(raw) <= 10000:
        raise ValueError("Unexpected registry response; stop and investigate.")
    if len(raw) >= 50000:
        raise ValueError("Result reached row limit; paginate and verify complete dataset.")


def filter_registry(raw: list[dict], source_date: str | None = None) -> tuple[list[dict], dict]:
    """Greater Houston POA certificates with priority and provisional groups,
    plus the summary the dry run prints. Same rules as Appendix A."""
    source_date = source_date or datetime.date.today().isoformat()
    rows: list[dict] = []
    condo = 0
    omitted = 0
    all_cities = CORE_CITIES | OTHER_CITIES
    for x in raw:
        cm = matched_counties(x.get("county"))
        c = ncity(x.get("city"))
        z = zip_prefix(x.get("zip"))
        # Only fall back where the county is blank/generic, never where another
        # real county is named.
        city_geo = c in all_cities or any(c == s + " " + t for s in all_cities for t in ("tx", "texas"))
        zip_geo = bool(z and z[:3] in HOUSTON_ZIP3)
        if not cm and not (norm(x.get("county")) in GENERIC_COUNTY and city_geo and zip_geo):
            continue
        if x.get("type") != "POA":
            condo += 1
            continue
        primary = cm[0] if cm else None
        source = certificate_url(x)
        if not source:
            omitted += 1
            continue
        n = norm(x.get("name"))
        if COMMERCIAL_RE.search(n):
            priority = "exclude_commercial_review"
        # Existing clients are no longer guessed from a name keyword here
        # (Phase 2A, 2026-12-21): services/hoa_clients.py holds proposed
        # matches from explicit, reviewed mappings.
        elif c in CORE_CITIES and cm:
            priority = "P1_core_city"
        elif cm:
            priority = "P2_county_match"
        else:
            priority = "P3_geography_review"
        rows.append(dict(
            record_id=record_id(source), association_name=x.get("name"), county_reported=x.get("county"),
            matched_counties=cm, city_reported=x.get("city"), zip_reported=x.get("zip"),
            association_type=x.get("type"), certificate_url=source,
            geography_status="county_match" if cm else "city_zip_fallback_review",
            priority=priority, wood_fence_fit="unknown", fence_ownership="unknown",
            contact_status="not_researched", outreach_status="hold_research", source_date=source_date,
        ))
    groups: dict[tuple, list[dict]] = collections.defaultdict(list)
    for row in rows:
        groups[(cname(row["association_name"]), ncity(row["city_reported"]))].append(row)
    for members in groups.values():
        gid = group_id(members[0]["association_name"], members[0]["city_reported"])
        for m in members:
            m["association_group_id"] = gid
            m["possible_duplicate_group_size"] = len(members)
    rows.sort(key=lambda r: (r["priority"], ncity(r["city_reported"]), norm(r["association_name"])))
    summary = dict(
        statewide_source_records=len(raw),
        metro_poa_certificates=len(rows),
        metro_coa_filtered=condo,
        omitted_no_certificate_url=omitted,
        conservative_association_groups=len(groups),
        extra_records_in_duplicate_groups=len(rows) - len(groups),
        priority_counts=dict(collections.Counter(r["priority"] for r in rows)),
        county_matched_record_counts=dict(collections.Counter(c for r in rows for c in r["matched_counties"])),
        city_zip_fallback=sum(not r["matched_counties"] for r in rows),
        source=DATASET_PAGE,
        as_of=source_date,
    )
    return rows, summary
