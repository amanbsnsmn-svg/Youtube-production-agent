import argparse

from main import check_project_files, create_project, STAGES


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
        raise SystemExit("Required project files are missing.")

    project_path, project_file = create_project(topic)

    print("\nProject initialized successfully!")
    print(f"Topic: {topic}")
    print(f"Workspace: {project_path}")
    print(f"Project data: {project_file}")

    print("\nProduction stages:")

    for number, stage in enumerate(STAGES, start=1):
        print(f"{number}. {stage} - Pending")

    print("\nHuman approval is required.")
    print("AI integrations will be connected in later stages.")


if __name__ == "__main__":
    main()
  
