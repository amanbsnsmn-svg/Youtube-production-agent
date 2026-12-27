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
        response = requests.get(source["url"], headers=headers, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "").lower()
        if "html" not in content_type and "text" not in content_type:
            result.update({"accessibility": "partially_accessible", "retrieval_error": f"Unsupported content type: {content_type or 'unknown'}"})
            return result
        soup = BeautifulSoup(response.text, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
            tag.decompose()
        page_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
        if not page_text:
            result.update({"accessibility": "partially_accessible", "retrieval_error": "No readable page text extracted"})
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
            "provided_content": "" if s.get("retrieved_text") else (s.get("provided_content") or "")[:5000],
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

Use claim_type company_specific for every figure about a named company, with value and reporting_period filled in.
claim_type must be one of: {', '.join(sorted(CLAIM_TYPES))}.
importance must be HIGH, MEDIUM, or LOW.
Each source_assessment: source_id, support_classification (DIRECT/PARTIAL/CONTEXTUAL/NONE/CONTRADICTORY),
evidence_location, evidence_excerpt, explanation, relevance, source_quality.
independent_confirmation: independent_source_families, independence_uncertain, explanation.
calculation_check: required, performed, formula, inputs, calculated_result, reported_result, result, explanation.
verification_status must be one of {', '.join(sorted(VERDICTS))}.
confidence must be a number from 0 to 1, and is not a substitute for evidence.
limitations must be an array of strings. required_qualification must be a string or null.

Balanced policy: VERIFIED may be approved; PARTIALLY_VERIFIED may be approved only with a specific non-empty qualification; UNVERIFIED and CONTRADICTED must not be approved. A direct, credible source may suffice for ordinary claims. Important financial and controversial claims need stronger corroboration. Do not count duplicate sources as independent. Preserve unresolved conflicts. Every research finding should be broken into atomic claims. If there are no explicit claims, extract atomic factual claims from the research findings.

Source family entries: source_family_id, source_ids, underlying_evidence, independence_status (independent/dependent/uncertain), explanation.
Issues are objects with severity (HIGH/MEDIUM/LOW), issue_type, description, related_claim_ids, related_source_ids.

RESEARCH JSON:
{json.dumps(research, ensure_ascii=False)}

SOURCE REGISTRY WITH ACTUAL RETRIEVED TEXT WHERE AVAILABLE:
{json.dumps(source_context, ensure_ascii=False)}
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


def deterministic_calculation_check(claim: Dict[str, Any]) -> None:
    """Recompute only explicitly supplied basic arithmetic; never infer missing inputs."""
    check = claim.get("calculation_check")
    if not isinstance(check, dict) or not check.get("required"):
        return
    inputs = check.get("inputs")
    formula = (check.get("formula") or "").strip().lower()
    if not isinstance(inputs, list) or not inputs or not all(isinstance(x, (int, float)) for x in inputs):
        check.update({"performed": False, "result": "not_performed", "explanation": "Numeric inputs were not supplied in a deterministic, machine-readable form."})
        if claim.get("verification_status") == "VERIFIED":
            claim["verification_status"] = "PARTIALLY_VERIFIED"
            claim["required_qualification"] = claim.get("required_qualification") or "The reported calculation could not be independently recomputed because machine-readable inputs were unavailable."
        return
    result = None
    if formula in {"sum", "addition", "add"}:
        result = sum(inputs)
    elif formula in {"difference", "subtraction", "subtract"} and len(inputs) >= 2:
        result = inputs[0] - sum(inputs[1:])
    elif formula in {"product", "multiplication", "multiply"}:
        result = 1
        for number in inputs:
            result *= number
    elif formula in {"average", "mean"}:
        result = sum(inputs) / len(inputs)
    elif formula in {"percentage_change", "percent_change"} and len(inputs) == 2 and inputs[0] != 0:
        result = ((inputs[1] - inputs[0]) / abs(inputs[0])) * 100
    elif formula in {"weighted_average", "weighted average"} and len(inputs) >= 4 and len(inputs) % 2 == 0:
        pairs = list(zip(inputs[::2], inputs[1::2]))
        weight_total = sum(weight for _, weight in pairs)
        if weight_total:
            result = sum(value * weight for value, weight in pairs) / weight_total
    if result is None:
        check.update({"performed": False, "result": "not_performed", "explanation": "Formula is unsupported or its required inputs are missing."})
        return
    reported = check.get("reported_result")
    check.update({"performed": True, "calculated_result": result, "result": "pass" if isinstance(reported, (int, float)) and abs(result - reported) <= max(0.01, abs(result) * 0.001) else "discrepancy" if isinstance(reported, (int, float)) else "calculated_reported_value_missing"})
    if check["result"] == "discrepancy":
        claim.setdefault("limitations", []).append(f"Deterministic calculation returned {result}; reported result was {reported}.")
        claim["approved_for_scriptwriting"] = False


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


def normalize_claim(claim: Dict[str, Any]) -> None:
    """Fill fields the model left out so one gap does not fail schema validation."""
    def as_text(value: Any) -> Optional[str]:
        return None if value is None else text_value(value)

    for key in ("unit", "reporting_period", "required_qualification"):
        claim[key] = as_text(claim.get(key))
    claim["claim_text"] = text_value(claim.get("claim_text"))
    claim["limitations"] = [text_value(x) for x in claim.get("limitations") or []]

    assessments = [a for a in claim.get("source_assessments") or [] if isinstance(a, dict)]
    for a in assessments:
        a["source_id"] = text_value(a.get("source_id"))
        if a.get("support_classification") not in SUPPORT:
            a["support_classification"] = "NONE"
        a["evidence_location"] = as_text(a.get("evidence_location"))
        a["evidence_excerpt"] = as_text(a.get("evidence_excerpt"))
        a["explanation"] = text_value(a.get("explanation"))
        a.setdefault("relevance", None)
        a.setdefault("source_quality", None)
    claim["source_assessments"] = assessments

    confirmation = claim.get("independent_confirmation")
    confirmation = confirmation if isinstance(confirmation, dict) else {}
    families = confirmation.get("independent_source_families")
    claim["independent_confirmation"] = {
        "independent_source_families": families if isinstance(families, list) else [],
        "independence_uncertain": bool(confirmation.get("independence_uncertain", True)),
        "explanation": text_value(confirmation.get("explanation")) or "Not established.",
    }

    check = claim.get("calculation_check")
    check = check if isinstance(check, dict) else {}
    number = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    claim["calculation_check"] = {
        "required": bool(check.get("required")),
        "performed": False,
        "formula": as_text(check.get("formula")),
        "inputs": check.get("inputs") if isinstance(check.get("inputs"), list) else [],
        "calculated_result": None,
        "reported_result": number(check.get("reported_result")),
        "result": "not_performed" if check.get("required") else "not_required",
        "explanation": text_value(check.get("explanation")),
    }


def hold_unconfirmed_company_figure(claim: Dict[str, Any], sources_by_id: Dict[str, Dict[str, Any]]) -> None:
    """Company figures need an inspected official source, otherwise a person must check them."""
    if claim.get("claim_type") not in {"company_specific", "financial"}:
        return
    if claim.get("value") is None or not claim.get("reporting_period") or not claim.get("approved_for_scriptwriting"):
        return
    for a in claim.get("source_assessments", []):
        source = sources_by_id.get(a.get("source_id"), {})
        if (a.get("support_classification") == "DIRECT" and source.get("inspected")
                and source.get("source_type") == "official/institutional"):
            return
    claim["approved_for_scriptwriting"] = False
    claim["limitations"].append("Held: company figure has no inspected official source. Check the company filing.")


def enforce_policy(claims: List[Dict[str, Any]], sources_by_id: Dict[str, Dict[str, Any]]) -> None:
    for index, claim in enumerate(claims, 1):
        claim.setdefault("claim_id", f"CLM-{index:03d}")
        normalize_claim(claim)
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
        else:
            claim["approved_for_scriptwriting"] = True
        # Any referenced source that could not be inspected prevents VERIFIED status.
        assessments = claim.get("source_assessments", [])
        referenced = [a.get("source_id") for a in assessments if isinstance(a, dict) and a.get("source_id")]
        if verdict == "VERIFIED":
            inspected_direct = any(
                sid in sources_by_id and sources_by_id[sid].get("inspected")
                and next((a.get("support_classification") == "DIRECT" for a in assessments if a.get("source_id") == sid), False)
                for sid in referenced
            )
            if not inspected_direct:
                claim["verification_status"] = "UNVERIFIED"
                claim["approved_for_scriptwriting"] = False
                claim["limitations"].append("No directly supporting source with inspected page text was available; fail-safe downgrade applied.")
        deterministic_calculation_check(claim)
        hold_unconfirmed_company_figure(claim, sources_by_id)


def source_reliability_indicators(source: Dict[str, Any]) -> Dict[str, Any]:
    """Record observable source indicators without treating domain type as proof of credibility."""
    url = source.get("url") or ""
    domain = (urlparse(url).hostname or "").lower().removeprefix("www.") or None
    publisher = text_value(source.get("publisher"))
    raw_date = source.get("publication_date")
    if raw_date in (None, "", [], {}):
        date_status = "not_provided"
    else:
        date_text = text_value(raw_date)
        parsed = False
        try:
            datetime.fromisoformat(date_text.replace("Z", "+00:00"))
            parsed = True
        except (TypeError, ValueError):
            for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y"):
                try:
                    datetime.strptime(date_text, fmt)
                    parsed = True
                    break
                except ValueError:
                    pass
        date_status = "provided_and_parseable" if parsed else "provided_but_unparsed"
    page_chars = len(source.get("retrieved_text") or "")
    limitations = []
    if not domain:
        limitations.append("Source domain could not be identified from the URL.")
    if not publisher:
        limitations.append("Publisher was not explicitly identified in the supplied source record.")
    if date_status == "not_provided":
        limitations.append("Publication date was not provided.")
    elif date_status == "provided_but_unparsed":
        limitations.append("Publication date was provided but could not be parsed automatically.")
    if not source.get("inspected"):
        limitations.append("Substantive page text was not inspected by this agent.")
    elif page_chars < 500:
        limitations.append("Retrieved page text is short; substantive coverage may be limited.")
    # Classification is descriptive only. It is not a credibility score.
    domain_classification = "government_or_regulator" if domain and (domain.endswith(".gov") or domain.endswith(".gov.uk") or domain.endswith(".gov.au")) else "academic_or_research" if domain and (domain.endswith(".edu") or "research" in domain) else "unclassified"
    return {
        "domain": domain,
        "domain_classification": domain_classification,
        "publisher_identified": bool(publisher),
        "publication_date_status": date_status,
        "page_text_characters": page_chars,
        "substantive_text_inspected": bool(source.get("inspected") and page_chars >= 500),
        "accessibility": source.get("accessibility", "not_provided"),
        "source_type_as_supplied": source.get("source_type"),
        "limitations": limitations,
    }


def validate_schema_if_available(output: Dict[str, Any], schema_path: Optional[Path]) -> None:
    if not schema_path:
        raise RuntimeError("A JSON schema path is required; validation cannot be bypassed.")
    if not schema_path.exists():
        raise RuntimeError(f"Required JSON schema file was not found: {schema_path}")
    try:
        import jsonschema
        schema = load_json(schema_path)
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.validate(instance=output, schema=schema)
    except ImportError as exc:
        raise RuntimeError("jsonschema is required. Install it with: pip install jsonschema") from exc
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
        lines.append(f"- {s['source_id']}: {s.get('title') or s['url']} — {s.get('accessibility')}; inspected={s.get('inspected')}")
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
        # Use the report's own source IDs (S01, S02...).
        is_dict = isinstance(research, dict)
        sources = collect_sources((is_dict and research.get("sources_used_in_report")) or research)
        if args.no_fetch:
            source_records = [{**s, "accessibility": "not_provided", "inspected": False, "retrieved_text": None, "retrieval_error": "Source retrieval disabled by --no-fetch"} for s in sources]
        else:
            source_records = []
            for source in sources[:MAX_SOURCES_TO_FETCH]:
                source_records.append(fetch_source(source))
                time.sleep(0.15)
            for source in sources[MAX_SOURCES_TO_FETCH:]:
                source_records.append({**source, "accessibility": "not_provided", "inspected": False, "retrieved_text": None, "retrieval_error": "Source fetch limit reached"})
        log.info("Found %d source records; %d pages inspected", len(source_records), sum(bool(s.get("inspected")) for s in source_records))
        report = research.get("report") if is_dict else None
        verification_input = {"topic": research.get("topic"), "report": report} if report else research
        prompt = build_prompt(verification_input, sources, source_records)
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
        human_items += [f"{c['claim_id']}: {c['claim_text']} (check the company filing)"
                        for c in claims if any(x.startswith("Held:") for x in c["limitations"])]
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
            "source_registry": [
                {**{k: v for k, v in s.items() if k not in {"retrieved_text", "provided_content"}},
                 "reliability_indicators": source_reliability_indicators(s)}
                for s in source_records
            ],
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
