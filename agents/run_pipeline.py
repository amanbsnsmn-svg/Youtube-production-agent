"""Research -> evidence verification -> approved claims.

Usage: python run_pipeline.py "your topic"
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "agents"))

from research_agent import research_topic


def main():
    topic = " ".join(sys.argv[1:]).strip()
    if not topic:
        sys.exit('Usage: python run_pipeline.py "your topic"')

    report, raw = research_topic(topic)

    run_dir = ROOT / "runs" / raw["research_id"]
    run_dir.mkdir(parents=True, exist_ok=True)
    research_path = run_dir / "research_response.json"
    research_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")
    (run_dir / "research_report.md").write_text(report, encoding="utf-8")

    print("\nVerifying evidence...")
    result = subprocess.run([
        sys.executable, str(ROOT / "agents" / "evidence_verification_agent.py"),
        "--input", str(research_path),
        "--schema", str(ROOT / "schemas" / "evidence_verification.schema.json"),
    ])
    if result.returncode != 0:
        sys.exit("Verification failed. Script generation is blocked.")

    verification = json.loads((run_dir / "evidence_verification.json").read_text(encoding="utf-8"))
    approved = [
        {
            "claim_id": c["claim_id"],
            "claim_text": c["claim_text"],
            "required_qualification": c["required_qualification"],
            "source_ids": [a["source_id"] for a in c["source_assessments"]],
        }
        for c in verification["claims"] if c["approved_for_scriptwriting"]
    ]
    if not approved:
        sys.exit("No claims were approved. Script generation is blocked.")

    handoff = {"research_id": raw["research_id"], "topic": raw["topic"], "claims": approved}
    handoff_path = run_dir / "approved_claims.json"
    handoff_path.write_text(json.dumps(handoff, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Approved claims: {len(approved)} of {len(verification['claims'])}")
    for item in verification["human_review_items"]:
        print("REVIEW:", item)
    print("Give the script agent only this file:", handoff_path)


if __name__ == "__main__":
    main()
