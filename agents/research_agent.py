import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from main import make_slug

MODEL = "gemini-3.1-flash-lite"


def research_topic(topic):
    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing.")

    prompt = f"""
You are a professional financial research analyst
for a US-focused finance YouTube channel.

Research this topic: {topic}

Requirements:
1. Explain the subject accurately.
2. Include relevant statistics and dates.
3. Explain important financial concepts.
4. Identify surprising facts.
5. Separate verified facts from estimates.
6. Never invent statistics or sources.
7. Identify claims requiring external verification.

Structure:
- Executive Summary
- Key Facts and Statistics
- Detailed Explanation
- Important Dates
- Surprising Insights
- Further Verification Required
"""

    url = (
        "https://generativelanguage.googleapis.com/"
        "v1beta/models/"
        f"{MODEL}:generateContent"
    )

    payload = {
        "contents": [{
            "parts": [{"text": prompt}]
        }],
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
            request, timeout=180
        ) as response:
            result = json.loads(
                response.read().decode("utf-8")
            )

    except urllib.error.HTTPError as error:
        details = error.read().decode(
            "utf-8", errors="replace"
        )
        raise RuntimeError(
            f"Gemini API error {error.code}: {details}"
        )

    candidates = result.get("candidates", [])

    if not candidates:
        raise RuntimeError("Gemini returned no candidates.")

    parts = candidates[0].get(
        "content", {}
    ).get("parts", [])

    report = "\n".join(
        part["text"]
        for part in parts
        if "text" in part
    ).strip()

    if not report:
        raise RuntimeError("Research report is empty.")

    return report, result


def main():
    if len(sys.argv) < 2:
        raise SystemExit(
            "Usage: python agents/research_agent.py <topic>"
        )

    topic = " ".join(sys.argv[1:]).strip()

    if not topic:
        raise SystemExit("Topic cannot be empty.")

    report, raw_result = research_topic(topic)

    project_path = (
        Path("projects") / make_slug(topic)
    )

    if not project_path.exists():
        raise RuntimeError(
            f"Project not found: {project_path}"
        )

    research_folder = project_path / "research"
    research_folder.mkdir(parents=True, exist_ok=True)

    (research_folder / "research_report.md").write_text(
        report, encoding="utf-8"
    )

    (research_folder / "research_response.json").write_text(
        json.dumps(raw_result, indent=2),
        encoding="utf-8"
    )

    print("Research completed successfully.")
    print(f"Report saved: {research_folder}")


if __name__ == "__main__":
    main()
        
