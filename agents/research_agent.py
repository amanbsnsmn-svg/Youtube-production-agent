
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

MODEL = "gemini-3.8-flash"

def research_topic(topic):
    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is missing.")

    prompt = f"""
You are a professional financial research analyst
creating research for a US personal finance YouTube channel.

Research this topic: {topic}

Requirements:
1. Explain the subject accurately and clearly.
2. Include relevant statistics and dates.
3. Explain important economic and financial concepts.
4. Identify surprising facts and useful insights.
5. Distinguish verified facts from estimates.
6. Include source names and URLs for factual claims.
7. Never invent statistics, sources, or URLs.
8. If a fact cannot be verified, say so.

Organize the report into:
- Executive summary
- Key facts and statistics
- Detailed explanation
- Important dates and events
- Surprising insights
- Sources and URLs
- Facts requiring further verification
"""

    url = (
        "https://generativelanguage.googleapis.com/v1beta/"
        f"models/{MODEL}:generateContent"
    )

    payload = {
        "contents": [
            {"parts": [{"text": prompt}]}
        ],
        "tools": [{"google_search": {}}],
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
        with urllib.request.urlopen(request, timeout=180) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Gemini API error {error.code}: {details}"
        )

    parts = (
        result.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [])
    )

    report = "\n".join(
        part.get("text", "")
        for part in parts
        if "text" in part
    ).strip()

    if not report:
        raise RuntimeError("Gemini returned no research text.")

    return report, result


def main():
    if len(sys.argv) < 2:
        print("Usage: python agents/research_agent.py <topic>")
        sys.exit(1)

    topic = " ".join(sys.argv[1:])

    report, raw_result = research_topic(topic)

    project_folder = (
        Path("projects")
        / "".join(
            c.lower() if c.isalnum() else "-"
            for c in topic
        ).strip("-")
    )

    research_folder = project_folder / "research"
    research_folder.mkdir(parents=True, exist_ok=True)

    (research_folder / "research_report.md").write_text(
        report,
        encoding="utf-8"
    )

    (research_folder / "research_response.json").write_text(
        json.dumps(raw_result, indent=2),
        encoding="utf-8"
    )

    print("Research completed.")
    print(f"Report saved in: {research_folder}")


if __name__ == "__main__":
    main()
  
