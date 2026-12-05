"""Build an installable Agent Skills ZIP without any project media or caches."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
SKILL = "in-camera-direction"
DOCUMENTS = (
    "assets/vom-blick-zum-bildausschnitt.png", "agents/direction-editor.md", "SKILL.md", "CREATOR-WORKFLOW.md", "EDITORIAL-WORKFLOW.md", "FIELD-TEST.md",
    "FRAMING-RESEARCH.md", "docs/agent-handoff.md", "docs/skill-installation.md",
    "docs/model-switch.md", "docs/first-cut.md", "docs/auto-reframing.md", "docs/render-plan.md", "docs/local-review.md",
)
RUNTIME = (
    "agent_edit", "ambience_candidates", "audio_comparison", "audio_finish", "audio_transitions", "auto_reframe",
    "direction_mcp", "dialogue_edges", "direction_audio_review", "edit_timeline", "editorial_cut", "export_quality", "first_cut",
    "folder_draft", "local_model_review", "picture_transitions", "render_storage", "review_context",
    "revise_cut", "source_evidence", "sphere_reframe", "video_script_injection",
    "track_interview", "visual_effects", "visual_masks",
)


def package(output, *, flat=False):
    paths = sorted((*DOCUMENTS, "examples/reframe_screw_contact.py", *(f"scripts/{module}.py" for module in RUNTIME)))
    files = [(entry, (ROOT / entry).read_bytes()) for entry in paths]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as target, ZipFile(target, "w") as archive:
        for path, content in files:
            name = path if flat else f"{SKILL}/{path}"
            entry = ZipInfo(name)
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, content, compress_type=ZIP_DEFLATED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--flat", action="store_true", help="Put SKILL.md at ZIP root for Gemini Apps upload")
    args = parser.parse_args()
    package(args.output, flat=args.flat)
    print(args.output)


if __name__ == "__main__":
    main()
