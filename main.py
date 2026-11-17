
from pathlib import Path
from datetime import datetime, timezone
import json
import re

ROOT = Path(__file__).resolve().parent

AGENTS = [
    "research_agent",
    "scriptwriting_agent",
    "voiceover_agent",
    "visual_planning_agent",
    "image_generation_agent",
    "animation_agent",
    "video_editing_agent",
    "thumbnail_agent",
    "seo_agent",
]

STAGES = [
    "Research",
    "Scriptwriting",
    "Voiceover",
    "Visual Planning",
    "Image Generation",
    "Animation",
    "Video Editing",
    "Thumbnail Creation",
    "SEO Optimization",
]

PROJECT_FOLDERS = [
    "research",
    "scripts",
    "voiceovers",
    "visual_plans",
    "images",
    "animations",
    "videos",
    "thumbnails",
    "seo",
    "final_output",
]


def check_project_files():
    required = [
        ROOT / "config" / "workflow.md"
    ]

    required.extend(
        ROOT / "agents" / f"{agent}.md"
        for agent in AGENTS
    )

    missing = [str(path) for path in required if not path.is_file()]

    if missing:
        print("\nMissing project files:")
        for file in missing:
            print(f"- {file}")
        return False

    print("All agent instruction files found.")
    return True


def make_slug(topic):
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", topic.lower())
    return slug.strip("-")[:60] or "new-video"


def create_project(topic):
    timestamp = datetime.now(timezone.utc).isoformat()
    project_id = make_slug(topic)

    project_path = ROOT / "projects" / project_id

    if project_path.exists():
        suffix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        project_id = f"{project_id}-{suffix}"
        project_path = ROOT / "projects" / project_id

    for folder in PROJECT_FOLDERS:
        (project_path / folder).mkdir(parents=True, exist_ok=True)

    project_data = {
        "project_id": project_id,
        "topic": topic,
        "created_at": timestamp,
        "status": "initialized",
        "human_approval_required": True,
        "stages": [
            {
                "name": stage,
                "status": "pending",
                "approved": False
            }
            for stage in STAGES
        ]
    }

    project_file = project_path / "project.json"

    project_file.write_text(
        json.dumps(project_data, indent=4),
        encoding="utf-8"
    )

    return project_path, project_file


def main():
    print("\nAI YOUTUBE PRODUCTION AGENT")
    print("=" * 35)

    if not check_project_files():
        print("\nFix missing files before starting.")
        return

    topic = input("\nEnter your YouTube video topic: ").strip()

    if not topic:
        print("No topic entered. Exiting.")
        return

    project_path, project_file = create_project(topic)

    print("\nProject initialized successfully!")
    print(f"\nTopic: {topic}")
    print(f"Workspace: {project_path}")
    print(f"Project data: {project_file}")

    print("\nProduction stages:")
    for number, stage in enumerate(STAGES, start=1):
        print(f"{number}. {stage} - Pending approval")

    print("\nHuman approval is required at every stage.")
    print("AI service integrations will be added next.")


if __name__ == "__main__":
    main()
