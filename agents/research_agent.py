
import json
import os
import urllib.error
import urllib.request


MODEL = "gemini-3.1-flash-lite"


def research_topic(topic):
    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing.")

    prompt = f"""
You are a professional financial research analyst
for a US-focused finance YouTube channel.

Research this topic: {topic}

RESEARCH REQUIREMENTS:

1. Explain the subject accurately.
2. Include relevant statistics and dates.
3. Explain important financial concepts.
4. Identify surprising and interesting facts.
5. Separate verified facts from estimates.
6. Never invent statistics or sources.
7. Identify claims requiring external verification.
8. Focus on information useful for a US audience.
9. Explain complex financial topics in simple language.

STRUCTURE:

# Executive Summary

# Key Facts and Statistics

# Detailed Explanation

# Important Dates

# Surprising Insights

# Further Verification Required
"""

    url = (
        "https://generativelanguage.googleapis.com/"
        "v1beta/models/"
        f"{MODEL}:generateContent"
    )

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt}
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.3,
            "maxOutputTokens": 8000
        }
    }

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key
        },
        method="POST"
    )

    try:
        with urllib.request.urlopen(
            request,
            timeout=180
        ) as response:
            result = json.loads(
                response.read().decode("utf-8")
            )

    except urllib.error.HTTPError as error:
        details = error.read().decode(
            "utf-8",
            errors="replace"
        )

        raise RuntimeError(
            f"Gemini API error {error.code}: {details}"
        )

    except urllib.error.URLError as error:
        raise RuntimeError(
            f"Network error: {error}"
        )

    candidates = result.get("candidates", [])

    if not candidates:
        raise RuntimeError(
            "Gemini returned no candidates."
        )

    parts = candidates[0].get(
        "content", {}
    ).get("parts", [])

    report = "\n".join(
        part["text"]
        for part in parts
        if "text" in part
    ).strip()

    if not report:
        raise RuntimeError(
            "Gemini returned an empty research report."
        )

    return report, result
    
