"""Apply a provider-neutral source-time editorial plan."""

import math


def check_pinned_sources(plan, rows_by_file):
    choices = plan.get("choices")
    if not isinstance(choices, list):
        raise ValueError("Expected a list of editorial choices.")
    for index, choice in enumerate(choices, 1):
        if not isinstance(choice, dict) or "source_hash" not in choice:
            continue
        filename = choice.get("file")
        row = rows_by_file.get(filename) if isinstance(filename, str) else None
        if not row or not isinstance(row.get("sha256"), str) or choice["source_hash"] != row["sha256"]:
            raise ValueError(f"Editorial choice {index} source_hash does not match the footage: {filename}")


def static_view(camera, index):
    if not isinstance(camera, dict) or camera.keys() - {"yaw", "pitch", "roll", "hfov"}:
        raise ValueError(f"Editorial choice {index} needs static virtual-camera settings.")
    return {**camera, "projection": "equirectangular"}


def camera_override(choice, index):
    if "spherical_layout" not in choice:
        if "reframe" in choice:
            return {"reframe": static_view(choice["reframe"], index)}
        return None
    if "reframe" in choice:
        raise ValueError(f"Editorial choice {index} specifies two camera layouts.")
    layout = choice["spherical_layout"]
    if not isinstance(layout, dict) or layout.get("kind") not in ("split", "stacked", "inset"):
        raise ValueError(f"Editorial choice {index} needs a supported spherical layout.")
    fields = {"kind", "views", "corner"} if layout["kind"] == "inset" else {"kind", "views"}
    if layout.keys() != fields or not isinstance(layout["views"], list) or len(layout["views"]) != 2:
        raise ValueError(f"Editorial choice {index} needs two views and the fields for its layout.")
    if "corner" in layout and layout["corner"] not in ("top-left", "top-right", "bottom-left", "bottom-right"):
        raise ValueError(f"Editorial choice {index} needs a valid inset corner.")
    return {"spherical_layout": {**layout, "views": [static_view(v, index) for v in layout["views"]]}}


def apply_agent_plan(edit, rows, plan, fps):
    if (not isinstance(plan, dict) or type(plan.get("version")) is not int or plan["version"] != 1
            or plan.keys() - {"version", "summary", "choices", "unused_takes"}):
        raise ValueError("Expected a version 1 agent editorial plan.")
    summary, choices = plan.get("summary"), plan.get("choices")
    if not isinstance(summary, str) or not summary.strip() or not isinstance(choices, list) or not choices:
        raise ValueError("An agent editorial plan needs a summary and at least one choice.")

    check_pinned_sources(plan, {row["file"]: row for row in rows.values()})
    by_file = {row["file"]: ident for ident, row in rows.items() if ident in edit["clips"]}
    output, audit = [], []
    for index, choice in enumerate(choices, 1):
        if (not isinstance(choice, dict) or not {"file", "start", "end", "reason"} <= choice.keys()
                or choice.keys() - {"file", "start", "end", "reason", "source_hash", "reframe", "spherical_layout", "match_action"}):
            raise ValueError(f"Editorial choice {index} needs a file, source times and reason.")
        filename, first, last, reason = (choice[key] for key in ("file", "start", "end", "reason"))
        if not isinstance(filename, str) or filename not in by_file:
            raise ValueError(f"Editorial choice {index} needs a source file from the footage inventory.")
        if (any(type(v) not in (int, float) or not math.isfinite(v) for v in (first, last))
                or not isinstance(reason, str) or not reason.strip()):
            raise ValueError(f"Editorial choice {index} has invalid source times or reason.")
        ident = by_file[filename]
        sources = [item for item in edit["segments"] if item["clip"] == ident]
        if not (sources and sources[0]["start"] <= first < last <= sources[-1]["end"] + 1e-6):
            raise ValueError(f"Editorial choice {index} falls outside its original source.")
        last = min(last, sources[-1]["end"])
        camera = camera_override(choice, index)
        sync = None
        if "match_action" in choice:
            cue = choice["match_action"]
            if not output or output[-1]["clip"] == ident or not isinstance(cue, str) or not cue.strip():
                raise ValueError("Describe the same observed action at the cut between two camera sources.")
            sync = {"previous_clip": output[-1]["clip"], "previous_source_seconds": output[-1]["end"],
                    "source_seconds": first, "cue": cue.strip()}
        for source in sources:
            if source["end"] <= first or last <= source["start"]:
                continue
            start, end = max(first, source["start"]), min(last, source["end"])
            if end - start < 1 / fps - 1e-8:
                raise ValueError(f"Editorial choice {index} leaves less than a frame in a source segment.")
            views = [source.get("reframe", {}), *source.get("spherical_layout", {}).get("views", [])]
            if (start, end) != (source["start"], source["end"]) and camera is None and any(
                    view.get("keyframes") for view in views):
                raise ValueError(f"Editorial choice {index} cuts an animated view. Use its existing bounds or a static view.")
            segment = {**source, "start": start, "end": end,
                       "editorial": {"choice": index, "reason": reason.strip()}}
            if sync is not None:
                segment["editorial"]["sync"] = sync
                sync = None
            if camera is not None:
                if "reframe" not in source and "spherical_layout" not in source:
                    raise ValueError(f"Editorial choice {index} needs stitched 360 footage for a virtual camera.")
                segment.pop("reframe", None)
                segment.pop("spherical_layout", None)
                segment["editorial"]["camera_override"] = True
                segment.update(camera)
                kind = camera["spherical_layout"]["kind"] if "spherical_layout" in camera else "single"
                segment["framing_diagnostics"] = {"layout": kind, "reason": reason.strip()}
            output.append(segment)
        audit.append({**choice, "clip": ident, "start": first, "end": last})

    active = {segment["clip"] for segment in output}
    clips = {ident: clip for ident, clip in edit["clips"].items() if ident in active}
    editorial = {
        "version": 1, "source": "agent_plan", "summary": summary.strip(), "selected": audit,
    }
    if "unused_takes" in plan:
        unused = plan["unused_takes"]
        if not isinstance(unused, list):
            raise ValueError("Supply unused takes as a list of files and reasons.")
        available = {name: ident for name, ident in by_file.items() if ident not in active}
        editorial["unused_takes"] = []
        for entry in unused:
            if not isinstance(entry, dict) or entry.keys() != {"file", "reason"}:
                raise ValueError("An unused take needs its file and editorial reason.")
            name, reason = entry["file"], entry["reason"]
            if not isinstance(name, str) or name not in available:
                raise ValueError("Identify each unused take once, using a source omitted from the cut.")
            if not isinstance(reason, str) or not reason.strip():
                raise ValueError("Explain why the take was omitted.")
            ident = available.pop(name)
            item = {"file": name, "clip": ident, "reason": reason.strip()}
            if "sha256" in rows[ident]:
                item["source_hash"] = rows[ident]["sha256"]
            editorial["unused_takes"].append(item)
    return {**edit, "clips": clips, "segments": output}, editorial
