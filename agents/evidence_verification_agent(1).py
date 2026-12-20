"""Evidence Verification Agent - Balanced policy.

Usage:
  python agents/evidence_verification_agent.py --input research_response.json

Environment:
  GEMINI_API_KEY       Required Google Gemini API key.
  GEMINI_MODEL         Optional; defaults to gemini-3.8-flash.

Dependencies:
  pip install google-genai requests beautifulsoup4 jsonschema

The agent never treats an uninspected URL or search snippet as verified evidence.
The original research JSON is read-only and is never modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import sys
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

AGENT_VERSION = "1.1.0"
SCHEMA_VERSION = "1.0.0"
DEFAULT_MODEL = "gemini-3.8-flash"
MAX_SOURCE_CHARS = 18000
REQUEST_TIMEOUT = 15
MAX_SOURCES_TO_FETCH = 30
MAX_SOURCE_BYTES = 3_000_000
NUMERIC_ABS_TOLERANCE = 0.01
NUMERIC_REL_TOLERANCE = 0.001

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(levelname)s: %(message)s")
log = logging.getLogger("evidence_verification_agent")

CLAIM_TYPES = {
    "statistical", "financial", "historical", "company_specific", "industry_wide",
    "economic", "scientific", "regulatory", "geographical", "causal", "comparative",
    "predictive", "hypothetical", "interpretative", "opinion",
}
IMPORTANCE = {"HIGH", "MEDIUM", "LOW"}
VERDICTS = {"VERIFIED", "PARTIALLY_VERIFIED", "UNVERIFIED", "CONTRADICTED"}
SUPPORT = {"DIRECT", "PARTIAL", "CONTEXTUAL", "NONE", "CONTRADICTORY"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in {path}: {exc}") from exc


def dump_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    tmp.replace(path)


def text_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)


def find_first(obj: Any, keys: Iterable[str]) -> Any:
    wanted = {k.lower() for k in keys}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in wanted and v not in (None, "", [], {}):
                return v
        for v in obj.values():
            found = find_first(v, wanted)
            if found not in (None, "", [], {}):
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_first(v, wanted)
            if found not in (None, "", [], {}):
                return found
    return None


def canonical_url(url: str) -> str:
    try:
        p = urlparse(url.strip())
        if p.scheme not in {"http", "https"} or not p.netloc:
            return ""
        host = p.netloc.lower().removeprefix("www.")
        path = re.sub(r"/+", "/", p.path or "/").rstrip("/") or "/"
        ignored = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "gclid", "fbclid"}
        query = urlencode(sorted((k, v) for k, v in parse_qsl(p.query) if k.lower() not in ignored))
        return urlunparse((p.scheme.lower(), host, path, "", query, ""))
    except Exception:
        return ""


def collect_sources(data: Any) -> List[Dict[str, Any]]:
    """Find source-like records without assuming one Research Agent schema."""
    candidates: List[Dict[str, Any]] = []
    seen_objects: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            url = find_shallow(node, ("url", "source_url", "link", "uri"))
            title = find_shallow(node, ("title", "source_title", "name", "headline"))
            sid = find_shallow(node, ("source_id", "id", "ref_id"))
            if isinstance(url, str) and urlparse(url).scheme in {"http", "https"}:
                marker = canonical_url(url) or url
                if marker not in seen_objects:
                    seen_objects.add(marker)
                    candidates.append({
                        "source_id": text_value(sid) or f"SRC-{len(candidates)+1:03d}",
                        "title": text_value(title) or None,
                        "publisher": text_value(find_shallow(node, ("publisher", "author", "organization", "website"))) or None,
                        "url": url,
                        "publication_date": find_shallow(node, ("publication_date", "published_at", "date")),
                        "source_type": text_value(find_shallow(node, ("source_type", "type"))) or None,
                        "provided_content": text_value(find_shallow(node, ("content", "text", "snippet", "excerpt", "description"))) or None,
                        "canonical_url": marker,
                    })
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(data)
    # Stable unique IDs, retaining the first supplied ID where possible.
    used: set[str] = set()
    for i, source in enumerate(candidates, 1):
        sid = source["source_id"]
        if sid in used:
            sid = f"SRC-{i:03d}"
            source["source_id"] = sid
        used.add(sid)
    return candidates


def find_shallow(node: Dict[str, Any], keys: Iterable[str]) -> Any:
    wanted = {k.lower() for k in keys}
    for key, value in node.items():
        if str(key).lower() in wanted and value not in (None, "", [], {}):
            return value
    return None


def fetch_source(source: Dict[str, Any]) -> Dict[str, Any]:
    """Fetch readable page text; source is not considered inspected on URL alone."""
    result = dict(source)
    result.update({"accessibility": "not_provided", "inspected": False, "retrieved_text": None, "retrieval_error": None})
    try:
        import requests
        from bs4 import BeautifulSoup
        headers = {"User-Agent": "Mozilla/5.0 (compatible; EvidenceVerifier/1.0; +https://example.invalid)"}
        response = requests.get(source["url"], headers=headers, timeout=REQUEST_TIMEOUT, stream=True)
        response.raise_for_status()
        content_length = response.headers.get("Content-Length")
        if content_length and int(content_length) > MAX_SOURCE_BYTES:
            result.update({"accessibility": "partially_accessible", "retrieval_error": "Source exceeds configured response-size limit"})
            return result
        raw_body = bytearray()
        for chunk in response.iter_content(chunk_size=65536):
            if chunk:
                raw_body.extend(chunk)
                if len(raw_body) > MAX_SOURCE_BYTES:
                    result.update({"accessibility": "partially_accessible", "retrieval_error": "Source exceeded configured response-size limit while downloading"})
                    return result
        response.encoding = response.encoding or "utf-8"
        page_html = bytes(raw_body).decode(response.encoding, errors="replace")
        content_type = response.headers.get("Content-Type", "").lower()
        if "html" not in content_type and "text" not in content_type:
            result.update({"accessibility": "partially_accessible", "retrieval_error": f"Unsupported content type: {content_type or 'unknown'}"})
            return result
        soup = BeautifulSoup(page_html, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
            tag.decompose()
        page_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
        if len(page_text) < 200:
            result.update({"accessibility": "partially_accessible", "retrieval_error": "Insufficient readable page text for substantive inspection"})
            return result
        result.update({
            "title": result.get("title") or (soup.title.get_text(" ", strip=True) if soup.title else None),
            "accessibility": "accessible",
            "inspected": True,
            "retrieved_text": page_text[:MAX_SOURCE_CHARS],
            "retrieved_at": utc_now(),
            "http_status": response.status_code,
        })
    except Exception as exc:
        result.update({"accessibility": "inaccessible", "retrieval_error": f"{type(exc).__name__}: {exc}"})
    return result



OFFICIAL_DOMAIN_SUFFIXES = (".gov", ".gov.uk", ".europa.eu", ".gc.ca", ".gov.au")
ACADEMIC_DOMAIN_HINTS = (".edu", "doi.org", "arxiv.org", "pubmed.ncbi.nlm.nih.gov")


def assess_source_reliability(source: Dict[str, Any]) -> Dict[str, Any]:
    """Attach transparent source-quality indicators; never treat a domain tier as proof."""
    host = (urlparse(source.get("url", "")).hostname or "").lower().removeprefix("www.")
    publisher = text_value(source.get("publisher")) or None
    source_type = (text_value(source.get("source_type")) or "").lower()
    if host.endswith(OFFICIAL_DOMAIN_SUFFIXES):
        domain_class = "government_or_intergovernmental_domain"
    elif any(hint in host for hint in ACADEMIC_DOMAIN_HINTS):
        domain_class = "academic_or_research_platform"
    elif any(token in source_type for token in ("filing", "annual report", "regulatory", "primary")):
        domain_class = "declared_primary_source_type"
    else:
        domain_class = "general_or_unclassified_domain"

    content = source.get("retrieved_text") or ""
    inspected = bool(source.get("inspected") and len(content.strip()) >= 200)
    date_value = source.get("publication_date")
    date_status = "not_provided"
    if date_value:
        try:
            parsed = datetime.fromisoformat(str(date_value).replace("Z", "+00:00"))
            date_status = "provided_and_parseable"
        except (TypeError, ValueError):
            date_status = "provided_but_unparsed"
    return {
        "domain": host or None,
        "domain_classification": domain_class,
        "publisher_identified": bool(publisher),
        "publication_date_status": date_status,
        "page_text_characters": len(content),
        "substantive_text_inspected": inspected,
        "accessibility": source.get("accessibility", "unknown"),
        "source_type_as_supplied": source.get("source_type"),
        "limitations": ["Domain classification is a heuristic, not an endorsement.",
                        "Publisher identity, methodology, conflicts of interest, and claim-specific relevance require contextual review."],
    }


def enrich_source_records(source_records: List[Dict[str, Any]]) -> None:
    for source in source_records:
        source["reliability_indicators"] = assess_source_reliability(source)


def _numeric_close(a: float, b: float) -> bool:
    return abs(a - b) <= max(NUMERIC_ABS_TOLERANCE, abs(a) * NUMERIC_REL_TOLERANCE)


def deterministic_calculation_check(claim: Dict[str, Any]) -> None:
    """Recompute explicitly specified calculations; unsupported or ambiguous math fails closed."""
    check = claim.get("calculation_check")
    if not isinstance(check, dict) or not check.get("required"):
        return
    inputs = check.get("inputs")
    formula = re.sub(r"[ -]+", "_", str(check.get("formula") or "").strip().lower())
    if not isinstance(inputs, list) or not inputs or not all(
        isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x)) for x in inputs
    ):
        check.update({"performed": False, "result": "not_performed", "explanation": "Inputs are missing, non-numeric, boolean, or non-finite; no calculation was inferred."})
        if claim.get("verification_status") == "VERIFIED":
            claim["verification_status"] = "PARTIALLY_VERIFIED"
            claim["required_qualification"] = claim.get("required_qualification") or "The numerical result could not be independently recomputed from explicit machine-readable inputs."
        return

    result = None
    if formula in {"sum", "addition", "add"}:
        result = sum(inputs)
    elif formula in {"difference", "subtraction", "subtract"} and len(inputs) >= 2:
        result = inputs[0] - sum(inputs[1:])
    elif formula in {"product", "multiplication", "multiply"}:
        result = math.prod(inputs)
    elif formula in {"average", "mean"}:
        result = sum(inputs) / len(inputs)
    elif formula in {"percentage_change", "percent_change", "growth_rate"} and len(inputs) == 2 and inputs[0] != 0:
        result = ((inputs[1] - inputs[0]) / abs(inputs[0])) * 100
    elif formula in {"percent_of", "percentage_of"} and len(inputs) == 2:
        result = inputs[0] * inputs[1] / 100
    elif formula in {"ratio"} and len(inputs) == 2 and inputs[1] != 0:
        result = inputs[0] / inputs[1]
    elif formula in {"per_unit", "unit_cost", "unit_revenue"} and len(inputs) == 2 and inputs[1] != 0:
        result = inputs[0] / inputs[1]
    elif formula in {"weighted_average", "weighted_mean"} and len(inputs) >= 4 and len(inputs) % 2 == 0:
        pairs = list(zip(inputs[::2], inputs[1::2]))
        weight_total = sum(weight for _, weight in pairs)
        if weight_total > 0 and all(weight >= 0 for _, weight in pairs):
            result = sum(value * weight for value, weight in pairs) / weight_total
    elif formula in {"gross_margin_percent", "margin_percent"} and len(inputs) == 2 and inputs[0] != 0:
        # Inputs: revenue, cost. Result is (revenue - cost) / revenue * 100.
        result = ((inputs[0] - inputs[1]) / inputs[0]) * 100
    elif formula in {"cagr", "compound_annual_growth_rate"} and len(inputs) == 3 and inputs[0] > 0 and inputs[1] >= 0 and inputs[2] > 0:
        # Inputs: beginning value, ending value, number of years. Result is percent.
        result = ((inputs[1] / inputs[0]) ** (1 / inputs[2]) - 1) * 100
    elif formula in {"simple_interest"} and len(inputs) == 3:
        # Inputs: principal, annual rate as decimal, years.
        result = inputs[0] * inputs[1] * inputs[2]

    if result is None or not math.isfinite(float(result)):
        check.update({"performed": False, "result": "not_performed", "explanation": "Formula is unsupported, inputs are insufficient, or the calculation is undefined."})
        if claim.get("verification_status") == "VERIFIED":
            claim["verification_status"] = "PARTIALLY_VERIFIED"
            claim["required_qualification"] = claim.get("required_qualification") or "The numerical calculation was not independently recomputed; do not present it as independently verified."
        return

    reported = check.get("reported_result")
    check["performed"] = True
    check["calculated_result"] = round(float(result), 10)
    if isinstance(reported, (int, float)) and not isinstance(reported, bool) and math.isfinite(float(reported)):
        if _numeric_close(float(result), float(reported)):
            check.update({"result": "pass", "explanation": f"Deterministic recomputation matched the reported result ({result})."})
        else:
            check.update({"result": "discrepancy", "explanation": f"Recomputed {result}; reported {reported}. Numerical discrepancy must be resolved before approval."})
            claim.setdefault("limitations", []).append(f"Numerical discrepancy: recomputed {result}, reported {reported}.")
            claim["verification_status"] = "PARTIALLY_VERIFIED"
            claim["approved_for_scriptwriting"] = False
            claim["required_qualification"] = "Numerical discrepancy unresolved. Do not use this figure until corrected and re-verified."
    else:
        check.update({"result": "calculated_reported_value_missing", "explanation": f"Recomputed value: {result}; no comparable reported result was supplied."})
        if claim.get("verification_status") == "VERIFIED":
            claim["verification_status"] = "PARTIALLY_VERIFIED"
            claim["required_qualification"] = claim.get("required_qualification") or "The calculation was recomputed, but no reported result was available for comparison."


def extract_claim_texts(data: Any) -> List[str]:
    """Collect explicit research finding/claim strings as candidate input context."""
    out: List[str] = []
    keys = {"claim", "claim_text", "finding", "statement", "key_finding", "conclusion"}
    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if str(k).lower() in keys:
                    if isinstance(v, str) and len(v.strip()) > 8:
                        out.append(v.strip())
                    elif isinstance(v, list):
                        out.extend(text_value(x) for x in v if isinstance(x, str) and len(x.strip()) > 8)
                else:
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(data)
    # If research structure is unfamiliar, provide findings/report text as a fallback.
    unique = list(dict.fromkeys(out))
    return unique[:200]


def build_prompt(research: Any, sources: List[Dict[str, Any]], source_records: List[Dict[str, Any]]) -> str:
    source_context = []
    for s in source_records:
        source_context.append({
            "source_id": s["source_id"], "title": s.get("title"), "publisher": s.get("publisher"),
            "url": s["url"], "publication_date": s.get("publication_date"),
            "accessibility": s.get("accessibility"), "inspected": s.get("inspected"),
            "retrieval_error": s.get("retrieval_error"),
            "reliability_indicators": s.get("reliability_indicators"),
            "provided_content": (s.get("provided_content") or "")[:5000],
            "retrieved_text": (s.get("retrieved_text") or "")[:MAX_SOURCE_CHARS],
        })
    return f'''You are an independent Evidence Verification Agent. Apply the BALANCED policy exactly.
Do not assume a claim is true because it appears in research. Do not invent evidence, dates, locations, values, or citations.
A URL alone or a search snippet alone is not full source inspection. If source text is unavailable, use UNVERIFIED unless the supplied research itself contains sufficient directly inspectable evidence.

Return ONLY valid JSON with this exact top-level shape:
{{"claims":[],"source_family_registry":[],"issues":[],"human_review_required":false,"human_review_items":[]}}

Each claim object must contain:
claim_id, claim_text, claim_type, importance, entities, value, unit, reporting_period,
source_assessments, independent_confirmation, calculation_check, verification_status,
confidence, limitations, approved_for_scriptwriting, required_qualification.

claim_type must be one of: {', '.join(sorted(CLAIM_TYPES))}.
importance must be HIGH, MEDIUM, or LOW.
Each source_assessment: source_id, support_classification (DIRECT/PARTIAL/CONTEXTUAL/NONE/CONTRADICTORY),
evidence_location, evidence_excerpt, explanation, relevance, source_quality.
independent_confirmation: independent_source_families, independence_uncertain, explanation.
calculation_check: required, performed, formula, inputs, calculated_result, reported_result, result, explanation.
verification_status must be one of {', '.join(sorted(VERDICTS))}.
confidence must be a number from 0 to 1, and is not a substitute for evidence.
limitations must be an array of strings. required_qualification must be a string or null.

Balanced policy: VERIFIED may be approved; PARTIALLY_VERIFIED may be approved only with a specific non-empty qualification; UNVERIFIED and CONTRADICTED must not be approved. A direct, credible source may suffice for ordinary claims. Important financial and controversial claims need stronger corroboration. Source quality must be assessed on publisher identity, primary/secondary status, methodology, date, conflicts, actual page inspection, and claim-specific relevance. A government or academic domain is not automatic proof. Do not count duplicate sources as independent. Numerical claims must identify units, currency, period, population, and formula where applicable. Distinguish arithmetic correctness from reliability of the input data. Do not approve a number merely because the arithmetic is correct. Preserve unresolved conflicts. Every research finding should be broken into atomic claims. If there are no explicit claims, extract atomic factual claims from the research findings.

Source family entries: source_family_id, source_ids, underlying_evidence, independence_status (independent/dependent/uncertain), explanation.
Issues are objects with severity (HIGH/MEDIUM/LOW), issue_type, description, related_claim_ids, related_source_ids.

RESEARCH JSON:
{json.dumps(research, ensure_ascii=False)[:45000]}

SOURCE REGISTRY WITH ACTUAL RETRIEVED TEXT WHERE AVAILABLE:
{json.dumps(source_context, ensure_ascii=False)[:65000]}
'''


def call_gemini(prompt: str) -> Dict[str, Any]:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY environment variable is missing")
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise RuntimeError("Missing dependency. Install with: pip install google-genai") from exc
    client = genai.Client(api_key=api_key)
    model = os.getenv("GEMINI_MODEL", DEFAULT_MODEL)
    response = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.1,
        ),
    )
    raw = getattr(response, "text", None)
    if not raw:
        raise RuntimeError("Gemini returned an empty response")
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Gemini returned malformed JSON: {exc}") from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("claims"), list):
        raise RuntimeError("Gemini response must be an object containing a claims array")
    return {"model": model, "data": parsed}


def source_family_fallback(sources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    groups: Dict[str, List[str]] = {}
    for s in sources:
        key = s.get("canonical_url") or s["url"]
        groups.setdefault(key, []).append(s["source_id"])
    return [{"source_family_id": f"FAM-{i:03d}", "source_ids": ids,
             "underlying_evidence": "Not independently established by URL deduplication alone.",
             "independence_status": "uncertain" if len(ids) == 1 else "dependent",
             "explanation": "Canonical URL grouping is a preliminary duplicate check, not proof of independent evidence."}
            for i, ids in enumerate(groups.values(), 1)]


def enforce_policy(claims: List[Dict[str, Any]], sources_by_id: Dict[str, Dict[str, Any]]) -> None:
    for index, claim in enumerate(claims, 1):
        claim.setdefault("claim_id", f"CLM-{index:03d}")
        claim.setdefault("claim_text", "")
        if claim.get("claim_type") not in CLAIM_TYPES:
            claim["claim_type"] = "interpretative"
            claim.setdefault("limitations", []).append("Claim type was missing or invalid and was normalized.")
        if claim.get("importance") not in IMPORTANCE:
            claim["importance"] = "MEDIUM"
        for key in ("entities", "limitations", "source_assessments"):
            if not isinstance(claim.get(key), list):
                claim[key] = []
        for key in ("value", "unit", "reporting_period", "required_qualification"):
            claim.setdefault(key, None)
        claim.setdefault("independent_confirmation", {"independent_source_families": [], "independence_uncertain": True, "explanation": "Not established."})
        claim.setdefault("calculation_check", {"required": False, "performed": False, "formula": None, "inputs": [], "calculated_result": None, "reported_result": None, "result": "not_required", "explanation": "No calculation check specified."})
        claim.setdefault("confidence", 0.0)
        if not isinstance(claim.get("confidence"), (int, float)):
            claim["confidence"] = 0.0
        claim["confidence"] = min(1.0, max(0.0, float(claim["confidence"])))
        verdict = claim.get("verification_status")
        if verdict not in VERDICTS:
            verdict = "UNVERIFIED"
            claim["limitations"].append("Missing or invalid verdict; fail-safe default applied.")
        claim["verification_status"] = verdict
        # Recompute deterministic arithmetic before the final approval gate.
        deterministic_calculation_check(claim)
        verdict = claim.get("verification_status", verdict)
        # Never let model approval override the policy gate.
        if verdict in {"UNVERIFIED", "CONTRADICTED"}:
            claim["approved_for_scriptwriting"] = False
            claim["required_qualification"] = None if verdict == "CONTRADICTED" else claim.get("required_qualification")
        elif verdict == "PARTIALLY_VERIFIED":
            qualification = claim.get("required_qualification")
            if not claim["source_assessments"]:
                claim["approved_for_scriptwriting"] = False
                claim["limitations"].append("Partially verified claim had no claim-level source assessment; excluded by policy gate.")
            elif not isinstance(qualification, str) or not qualification.strip():
                claim["approved_for_scriptwriting"] = False
                claim["limitations"].append("Partially verified claim had no mandatory qualification; excluded by policy gate.")
            else:
                claim["approved_for_scriptwriting"] = True
                # A partial claim still needs at least one real, inspected source record.
                known_inspected = any(
                    isinstance(a, dict) and a.get("source_id") in sources_by_id
                    and sources_by_id[a.get("source_id")].get("inspected")
                    for a in claim["source_assessments"]
                )
                if not known_inspected:
                    claim["approved_for_scriptwriting"] = False
                    claim["limitations"].append("Partial claim had no known, substantively inspected source; excluded by policy gate.")
        else:
            claim["approved_for_scriptwriting"] = True
        if claim.get("calculation_check", {}).get("result") == "discrepancy":
            claim["approved_for_scriptwriting"] = False
        # Any referenced source that could not be inspected prevents VERIFIED status.
        assessments = claim.get("source_assessments", [])
        referenced = [a.get("source_id") for a in assessments if isinstance(a, dict) and a.get("source_id")]
        if verdict == "VERIFIED":
            inspected_direct = any(
                isinstance(a, dict) and a.get("source_id") in sources_by_id
                and sources_by_id[a.get("source_id")].get("inspected")
                and a.get("support_classification") == "DIRECT"
                for a in assessments
            )
            if not inspected_direct:
                claim["verification_status"] = "UNVERIFIED"
                claim["approved_for_scriptwriting"] = False
                claim["limitations"].append("No directly supporting source with inspected page text was available; fail-safe downgrade applied.")


def validate_schema_if_available(output: Dict[str, Any], schema_path: Optional[Path]) -> None:
    if not schema_path or not schema_path.exists():
        log.warning("JSON schema not found; built-in policy checks applied, formal schema validation skipped: %s", schema_path)
        return
    try:
        import jsonschema
        schema = load_json(schema_path)
        jsonschema.validate(instance=output, schema=schema)
    except ImportError as exc:
        raise RuntimeError("jsonschema is required when a schema file is supplied") from exc
    except Exception as exc:
        raise RuntimeError(f"Output schema validation failed: {exc}") from exc


def render_report(data: Dict[str, Any]) -> str:
    claims = data["claims"]
    by_status = {v: [c for c in claims if c["verification_status"] == v] for v in VERDICTS}
    lines = [
        "# Evidence Verification Report", "", "## 1. Verification Overview", "",
        f"- Verification ID: `{data['verification_id']}`", f"- Research ID: `{data['research_id']}`",
        f"- Policy: **{data['verification_policy']}**", f"- Execution status: **{data['status']}**", "",
        "## 2. Overall Verification Summary", "",
        f"- Total claims: {len(claims)}",
        f"- Verified: {len(by_status['VERIFIED'])}",
        f"- Partially verified: {len(by_status['PARTIALLY_VERIFIED'])}",
        f"- Unverified: {len(by_status['UNVERIFIED'])}",
        f"- Contradicted: {len(by_status['CONTRADICTED'])}",
        f"- Approved for Scriptwriting: {sum(bool(c['approved_for_scriptwriting']) for c in claims)}",
        f"- Excluded from Scriptwriting: {sum(not c['approved_for_scriptwriting'] for c in claims)}", "",
    ]
    section_titles = [("VERIFIED", "3. Verified Claims"), ("PARTIALLY_VERIFIED", "4. Partially Verified Claims"),
                      ("UNVERIFIED", "5. Unverified Claims"), ("CONTRADICTED", "6. Contradicted Claims")]
    for verdict, title in section_titles:
        lines += [f"## {title}", ""]
        if not by_status[verdict]:
            lines += ["None.", ""]
        for c in by_status[verdict]:
            lines += [f"### {c['claim_id']} — {c['claim_text']}", f"- Importance: {c['importance']}",
                      f"- Approved for Scriptwriting: {c['approved_for_scriptwriting']}"]
            if c.get("required_qualification"):
                lines.append(f"- Required qualification: {c['required_qualification']}")
            if c.get("limitations"):
                lines.append("- Limitations: " + "; ".join(c["limitations"]))
            for a in c.get("source_assessments", []):
                lines.append(f"- Source {a.get('source_id')}: {a.get('support_classification')} — {a.get('explanation', '')}")
            lines.append("")
    lines += ["## 7. Source Quality Assessment", ""]
    for s in data["source_registry"]:
        indicators = s.get("reliability_indicators", {})
        lines.append(
            f"- {s['source_id']}: {s.get('title') or s['url']} — {s.get('accessibility')}; "
            f"inspected={s.get('inspected')}; domain_class={indicators.get('domain_classification', 'unknown')}; "
            f"publisher_identified={indicators.get('publisher_identified', False)}; "
            f"publication_date={indicators.get('publication_date_status', 'unknown')}"
        )
    lines += ["", "## 8. Duplicate Source Findings", ""]
    for fam in data["source_family_registry"]:
        lines.append(f"- {fam['source_family_id']}: {', '.join(fam.get('source_ids', []))} — {fam.get('independence_status')}. {fam.get('explanation', '')}")
    lines += ["", "## 9. Numerical and Logical Checks", ""]
    checks = [c for c in claims if c.get("calculation_check", {}).get("required")]
    if not checks:
        lines.append("No calculation checks were required or identified.")
    for c in checks:
        lines.append(f"- {c['claim_id']}: {c['calculation_check'].get('result')} — {c['calculation_check'].get('explanation', '')}")
    lines += ["", "## 10. Unresolved Conflicts", ""]
    conflicts = [i for i in data["issues"] if "conflict" in str(i.get("issue_type", "")).lower() or i.get("severity") == "HIGH"]
    lines += [f"- {i.get('description')}" for i in conflicts] or ["No explicit unresolved conflicts were returned."]
    lines += ["", "## 11. Human Review Required", "", f"Required: {data['human_review_required']}"]
    for item in data["human_review_items"]:
        lines.append(f"- {item}")
    lines += ["", "## 12. Scriptwriting Handoff", "", "### Eligible claims", ""]
    eligible = [c for c in claims if c["approved_for_scriptwriting"]]
    for c in eligible:
        q = f" Qualification: {c['required_qualification']}" if c.get("required_qualification") else ""
        lines.append(f"- {c['claim_id']}: {c['claim_text']}.{q}")
    if not eligible:
        lines.append("No claims are approved for Scriptwriting.")
    lines += ["", "### Excluded claims", ""]
    excluded = [c for c in claims if not c["approved_for_scriptwriting"]]
    for c in excluded:
        lines.append(f"- {c['claim_id']} ({c['verification_status']}): {c['claim_text']}")
    if not excluded:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Balanced Evidence Verification Agent")
    parser.add_argument("--input", required=True, help="Path to Research Agent JSON")
    parser.add_argument("--output-dir", default=None, help="Output directory (default: alongside input)")
    parser.add_argument("--schema", default="schemas/evidence_verification.schema.json", help="Optional JSON schema path")
    parser.add_argument("--no-fetch", action="store_true", help="Do not retrieve source URLs")
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        log.error("Input file does not exist: %s", input_path)
        return 2
    try:
        research = load_json(input_path)
        if not isinstance(research, (dict, list)):
            raise ValueError("Research JSON root must be an object or array")
        research_id = text_value(find_first(research, ("research_id", "run_id", "id"))) or f"RESEARCH-{hashlib.sha256(input_path.read_bytes()).hexdigest()[:10]}"
        sources = collect_sources(research)
        if args.no_fetch:
            source_records = [{**s, "accessibility": "not_provided", "inspected": False, "retrieved_text": None, "retrieval_error": "Source retrieval disabled by --no-fetch"} for s in sources]
        else:
            source_records = []
            for source in sources[:MAX_SOURCES_TO_FETCH]:
                source_records.append(fetch_source(source))
                time.sleep(0.15)
            for source in sources[MAX_SOURCES_TO_FETCH:]:
                source_records.append({**source, "accessibility": "not_provided", "inspected": False, "retrieved_text": None, "retrieval_error": "Source fetch limit reached"})
        enrich_source_records(source_records)
        log.info("Found %d source records; %d pages inspected", len(source_records), sum(bool(s.get("inspected")) for s in source_records))
        prompt = build_prompt(research, sources, source_records)
        model_result = call_gemini(prompt)
        result = model_result["data"]
        claims = result.get("claims", [])
        if not claims:
            raise RuntimeError("Verifier returned no claims; refusing to create a successful verification report")
        source_map = {s["source_id"]: s for s in source_records}
        enforce_policy(claims, source_map)
        # Claims with no source assessments cannot pass as verified.
        for claim in claims:
            if claim["verification_status"] == "VERIFIED" and not claim["source_assessments"]:
                claim["verification_status"] = "UNVERIFIED"
                claim["approved_for_scriptwriting"] = False
                claim["limitations"].append("No claim-level source assessment was supplied; fail-safe downgrade applied.")
        families = result.get("source_family_registry")
        if not isinstance(families, list) or not families:
            families = source_family_fallback(source_records)
        issues = result.get("issues") if isinstance(result.get("issues"), list) else []
        inaccessible = sum(s.get("accessibility") in {"inaccessible", "not_provided", "partially_accessible"} for s in source_records)
        human_items = result.get("human_review_items") if isinstance(result.get("human_review_items"), list) else []
        if inaccessible:
            human_items.append(f"{inaccessible} source(s) were inaccessible, not provided, or only partially accessible.")
        human_required = bool(result.get("human_review_required") or human_items or any(c["importance"] == "HIGH" and c["verification_status"] in {"PARTIALLY_VERIFIED", "UNVERIFIED", "CONTRADICTED"} for c in claims))
        counts = Counter(c["verification_status"] for c in claims)
        approved = sum(bool(c["approved_for_scriptwriting"]) for c in claims)
        status = "completed" if all(c["verification_status"] in VERDICTS for c in claims) else "incomplete"
        output = {
            "schema_version": SCHEMA_VERSION,
            "verification_id": f"VERIFY-{uuid.uuid4().hex[:12]}",
            "research_id": research_id,
            "agent_version": AGENT_VERSION,
            "verification_policy": "BALANCED",
            "status": status,
            "summary": {
                "total_claims": len(claims), "verified_claims": counts["VERIFIED"],
                "partially_verified_claims": counts["PARTIALLY_VERIFIED"], "unverified_claims": counts["UNVERIFIED"],
                "contradicted_claims": counts["CONTRADICTED"], "approved_for_scriptwriting": approved,
                "excluded_from_scriptwriting": len(claims) - approved,
                "sources_inspected": sum(bool(s.get("inspected")) for s in source_records),
                "sources_inaccessible": inaccessible,
                "calculation_checks_performed": sum(bool(c.get("calculation_check", {}).get("performed")) for c in claims),
                "outstanding_review_issues": len(issues) + len(human_items),
            },
            "claims": claims,
            "source_registry": [{k: v for k, v in s.items() if k not in {"retrieved_text", "provided_content"}} for s in source_records],
            "source_family_registry": families,
            "issues": issues,
            "human_review_required": human_required,
            "human_review_items": human_items,
            "execution_metadata": {"model": model_result["model"], "model_version": model_result["model"],
                "agent_version": AGENT_VERSION, "prompt_version": "1.0.0", "research_id": research_id,
                "executed_at": utc_now(), "source_retrieval_enabled": not args.no_fetch,
                "sources_attempted": len(source_records), "sources_inspected": sum(bool(s.get("inspected")) for s in source_records)},
        }
        out_dir = Path(args.output_dir) if args.output_dir else input_path.parent
        schema_path = Path(args.schema) if args.schema else None
        validate_schema_if_available(output, schema_path)
        json_path = out_dir / "evidence_verification.json"
        report_path = out_dir / "verification_report.md"
        dump_json(json_path, output)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(render_report(output), encoding="utf-8")
        log.info("Verification complete: %d claims, %d approved, %d excluded", len(claims), approved, len(claims)-approved)
        log.info("Wrote %s and %s", json_path, report_path)
        return 0
    except Exception as exc:
        log.exception("Verification failed safely: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
