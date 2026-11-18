
import argparse
import json

from main import check_project_files, create_project, STAGES
from agents.research_agent import research_topic


def main():
    parser = argparse.ArgumentParser(
        description="AI YouTube Production Agent"
    )

    parser.add_argument(
        "--topic",
        required=True,
        help="YouTube video topic"
    )

    args = parser.parse_args()
    topic = args.topic.strip()

    if not topic:
        raise SystemExit("A video topic is required.")

    print("\nAI YOUTUBE PRODUCTION AGENT")
    print("=" * 35)

    if not check_project_files():
        raise SystemExit(
            "Required project files are missing."
        )

    # Step 1: Create project
    project_path, project_file = create_project(topic)

    print("\nProject initialized successfully!")
    print(f"Topic: {topic}")
    print(f"Workspace: {project_path}")

    # Step 2: Start Gemini research
    print("\nStarting Gemini 3.1 Flash-Lite research...")

    report, raw_result = research_topic(topic)

    # Step 3: Save research files
    research_folder = project_path / "research"
    research_folder.mkdir(
        parents=True,
        exist_ok=True
    )

    report_file = research_folder / "research_report.md"

    report_file.write_text(
        report,
        encoding="utf-8"
    )

    response_file = research_folder / "research_response.json"

    response_file.write_text(
        json.dumps(raw_result, indent=2),
        encoding="utf-8"
    )

    print("\nResearch completed successfully!")
    print(f"Research report: {report_file}")
    print(f"Raw response: {response_file}")

    # Step 4: Display production stages
    print("\nProduction stages:")

    for number, stage in enumerate(STAGES, start=1):
        status = "Completed" if number == 1 else "Pending"
        print(f"{number}. {stage} - {status}")

    print("\nHuman approval is required at every stage.")


if __name__ == "__main__":
    main()
    
