import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request


MODEL = "gemini-3.1-flash-lite"

SEARCH_COUNTS = {
    "simple": 2,
    "normal": 3,
    "complex": 5
}

MAX_RESULTS_PER_SEARCH = 8
MAX_SOURCES_FOR_REPORT = 30
MAX_CONTENT_LENGTH = 1800


# --------------------------------------------------
# SOURCE CLASSIFICATION
# --------------------------------------------------

OFFICIAL_DOMAINS = [
    "gov",
    "gov.uk",
    "sec.gov",
    "federalreserve.gov",
    "bea.gov",
    "bls.gov",
    "census.gov",
    "treasury.gov",
    "irs.gov",
    "fdic.gov",
    "fiscal.treasury.gov",
    "fiscaldata.treasury.gov",
    "federalregister.gov",
    "congress.gov",
    "gao.gov",
    "cbo.gov",
    "eia.gov",
    "energy.gov",
    "cftc.gov",
    "finra.org",
    "investor.gov",
    "worldbank.org",
    "imf.org",
    "oecd.org",
    "bis.org",
    "federalreservehistory.org",
    "fred.stlouisfed.org",
    "stlouisfed.org",
    "chicagofed.org",
    "newyorkfed.org",
    "richmondfed.org",
    "atlantafed.org",
    "clevelandfed.org",
    "dallasfed.org",
    "kansascityfed.org",
    "minneapolisfed.org",
    "bostonfed.org",
    "philadelphiafed.org",
    "frbsf.org"
]

RESEARCH_DOMAINS = [
    "brookings.edu",
    "nber.org",
    "urban.org",
    "rand.org",
    "pewresearch.org",
    "cbpp.org",
    "crfb.org",
    "pgpf.org",
    "mckinsey.com",
    "deloitte.com",
    "pwc.com",
    "ey.com",
    "kpmg.com",
    "spglobal.com",
    "morningstar.com",
    "statista.com",
    "hbr.org",
    "cfr.org",
    "piie.com",
    "taxpolicycenter.org",
    "ifs.org.uk"
]

NEWS_DOMAINS = [
    "reuters.com",
    "apnews.com",
    "bloomberg.com",
    "cnbc.com",
    "wsj.com",
    "ft.com",
    "nytimes.com",
    "bbc.com",
    "economist.com",
    "businessinsider.com",
    "fortune.com",
    "forbes.com",
    "marketwatch.com",
    "finance.yahoo.com",
    "investing.com",
    "theguardian.com",
    "axios.com",
    "npr.org"
]

SOCIAL_DOMAINS = [
    "youtube.com",
    "youtu.be",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "x.com",
    "twitter.com",
    "pinterest.com",
    "reddit.com"
]


def get_domain(url):
    try:
        hostname = urllib.parse.urlparse(url).hostname or ""
        return hostname.lower().removeprefix("www.")
    except Exception:
        return ""


def domain_matches(domain, known_domain):
    if known_domain in ("gov", "gov.uk"):
        return (
            domain == known_domain
            or domain.endswith("." + known_domain)
        )

    return (
        domain == known_domain
        or domain.endswith("." + known_domain)
    )


def matches_any_domain(domain, domain_list):
    return any(
        domain_matches(domain, item)
        for item in domain_list
    )


def classify_source(url):
    domain = get_domain(url)

    if not domain:
        return "unclassified"

    if matches_any_domain(domain, SOCIAL_DOMAINS):
        return "social/video"

    if matches_any_domain(domain, OFFICIAL_DOMAINS):
        return "official/institutional"

    if matches_any_domain(domain, RESEARCH_DOMAINS):
        return "academic/research"

    if matches_any_domain(domain, NEWS_DOMAINS):
        return "established news/financial publisher"

    return "other web source"


def source_priority(source):
    priorities = {
        "official/institutional": 100,
        "academic/research": 85,
        "established news/financial publisher": 70,
        "other web source": 30,
        "social/video": 5,
        "unclassified": 0
    }

    source_type = source.get("source_type", "unclassified")

    try:
        score = float(source.get("score", 0) or 0)
    except (TypeError, ValueError):
        score = 0

    if not 0 <= score <= 1:
        score = 0

    return priorities.get(source_type, 0) + score * 10


# --------------------------------------------------
# API REQUESTS
# --------------------------------------------------

def make_api_request(url, payload, headers, service_name):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST"
    )

    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.loads(response.read().decode("utf-8"))

    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"{service_name} HTTP error {error.code}: {details[:1000]}"
        )

    except urllib.error.URLError as error:
        raise RuntimeError(
            f"{service_name} connection error: {error.reason}"
        )

    except json.JSONDecodeError:
        raise RuntimeError(
            f"{service_name} returned invalid JSON."
        )


def call_gemini(prompt, api_key, max_tokens=8000, json_mode=False):
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + MODEL
        + ":generateContent?"
        + urllib.parse.urlencode({"key": api_key})
    )

    generation_config = {
        "temperature": 0.2,
        "maxOutputTokens": max_tokens
    }

    if json_mode:
        generation_config["responseMimeType"] = "application/json"

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt}
                ]
            }
        ],
        "generationConfig": generation_config
    }

    return make_api_request(
        url,
        payload,
        {"Content-Type": "application/json"},
        "Gemini"
    )


def extract_gemini_text(result):
    if not isinstance(result, dict):
        raise ValueError("Gemini returned an invalid response format.")

    candidates = result.get("candidates", [])

    if not candidates:
        prompt_feedback = result.get("promptFeedback", {})
        block_reason = prompt_feedback.get("blockReason")

        if block_reason:
            raise ValueError(
                f"Gemini blocked the prompt. Reason: {block_reason}"
            )

        raise ValueError("Gemini returned no response candidates.")

    candidate = candidates[0]

    if not isinstance(candidate, dict):
        raise ValueError("Gemini returned an invalid candidate.")

    finish_reason = candidate.get("finishReason")

    if finish_reason and finish_reason != "STOP":
        raise ValueError(
            f"Gemini response was not completed. "
            f"Finish reason: {finish_reason}"
        )

    content = candidate.get("content", {})
    parts = content.get("parts", []) if isinstance(content, dict) else []

    text_parts = [
        part["text"]
        for part in parts
        if isinstance(part, dict)
        and isinstance(part.get("text"), str)
    ]

    response_text = "\n".join(text_parts).strip()

    if not response_text:
        raise ValueError("Gemini returned an empty text response.")

    return response_text


# --------------------------------------------------
# RESEARCH PLANNING
# --------------------------------------------------

def plan_research(topic, api_key):
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError(
            "Research topic must be a non-empty string."
        )

    prompt = f"""
You are the research-planning agent for an educational
United States finance, business and economics YouTube channel.

TOPIC:
{topic}

First classify the research complexity as exactly one of:

simple
normal
complex

Required number of distinct search queries:

simple = {SEARCH_COUNTS["simple"]}
normal = {SEARCH_COUNTS["normal"]}
complex = {SEARCH_COUNTS["complex"]}

Return valid JSON only, using this structure:

{{
  "complexity": "simple",
  "reason": "Short explanation",
  "queries": [
    "search query"
  ]
}}

RESEARCH PLANNING RULES:

1. Search for primary sources wherever possible.
2. For financial topics, prioritize government datasets,
   regulatory filings, company annual reports and official
   institutional publications.
3. For economic topics, prioritize official statistics,
   central banks, government departments and reputable
   economic research organizations.
4. For company topics, investigate the company's history,
   business model, revenue streams, financial performance,
   competition and major milestones.
5. For historical topics, include searches for the relevant
   timeline and original records.
6. For claims involving numbers, search for the original
   data source, not just an article repeating the number.
7. Use different queries to investigate different aspects.
8. Do not generate multiple queries that ask essentially
   the same question.
9. Do not assume the topic is about a company.
10. Do not invent search results or sources.

Return exactly the required number of queries.
"""

    result = call_gemini(
        prompt,
        api_key,
        max_tokens=2000,
        json_mode=True
    )

    text_output = extract_gemini_text(result)

    try:
        plan = json.loads(text_output)

        if not isinstance(plan, dict):
            raise ValueError(
                "Gemini returned an invalid research plan. "
                "Expected a JSON object."
            )

    except json.JSONDecodeError:
        raise RuntimeError(
            "Gemini returned an invalid research plan."
        )

    complexity = str(
        plan.get("complexity", "")
    ).lower().strip()

    if complexity not in SEARCH_COUNTS:
        raise RuntimeError(
            "Gemini returned an invalid complexity level."
        )

    queries = plan.get("queries", [])

    if not isinstance(queries, list):
        raise RuntimeError(
            "Research queries were not returned as a list."
        )

    cleaned_queries = []
    seen_queries = set()

    for query in queries:
        if not isinstance(query, str):
            continue

        query = query.strip()

        if not query:
            continue

        normalized = query.lower()

        if normalized not in seen_queries:
            cleaned_queries.append(query)
            seen_queries.add(normalized)

    required_count = SEARCH_COUNTS[complexity]

    if len(cleaned_queries) != required_count:
        raise RuntimeError(
            f"Gemini returned {len(cleaned_queries)} distinct "
            f"queries, but {required_count} were required."
        )

    plan["complexity"] = complexity
    plan["queries"] = cleaned_queries

    return plan, result


#
