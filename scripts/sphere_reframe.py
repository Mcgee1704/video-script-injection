"""Compile a rectilinear view from explicitly declared equirectangular video."""

import math
from dataclasses import dataclass, replace


_MAX_KEYFRAMES = 16
_MAX_MOVING_FRAMES = 240
_TARGET = "v360@vsi_sphere"
_ANGLE_BOUNDS = {
    "yaw": (-180, 180),
    "pitch": (-85, 85),
    "roll": (-180, 180),
    "hfov": (8, 120),
}


@dataclass(frozen=True)
class _View:
    yaw: float = 0
    pitch: float = 0
    roll: float = 0
    hfov: float = 90


def _number(value: object, field: str, minimum: float, maximum: float) -> float:
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be a number from {minimum} to {maximum}")
    return float(value)


def _with_angles(view: _View, values: dict[str, object]) -> _View:
    return replace(view, **{
        field: _number(values[field], field, *bounds)
        for field, bounds in _ANGLE_BOUNDS.items() if field in values
    })


def field_of_view_shift_range(views):
    """Bounds for one lens adjustment shared by every view and keyframe in a shot."""
    minimum, maximum = _ANGLE_BOUNDS["hfov"]
    angles = []
    for view in views:
        angles.append(view.get("hfov", _View().hfov))
        angles.extend(frame["hfov"] for frame in view.get("keyframes", []) if "hfov" in frame)
    if not angles:
        raise ValueError("A camera shot must have at least one view.")
    return [minimum - min(angles), maximum - max(angles)]


def shift_field_of_view(view, delta):
    """Shift the opening lens and any explicit lens keyframes, preserving inherited values."""
    minimum, maximum = _ANGLE_BOUNDS["hfov"]
    delta = _number(delta, "hfov_delta", minimum - maximum, maximum - minimum)
    if delta == 0:
        raise ValueError("A field-of-view adjustment must change the lens angle.")

    def shifted(value):
        return _number(value + delta, "revised hfov", *_ANGLE_BOUNDS["hfov"])

    result = {**view, "hfov": shifted(view.get("hfov", _View().hfov))}
    if "keyframes" in view:
        result["keyframes"] = [{**frame, "hfov": shifted(frame["hfov"])} if "hfov" in frame
                               else dict(frame) for frame in view["keyframes"]]
    return result


def _interpolate(start: _View, end: _View, progress: float) -> _View:
    """Ease between poses and take the short path around yaw and roll seams."""
    weight = progress * progress * (3 - 2 * progress)
    angles = {}
    for field in _ANGLE_BOUNDS:
        first, last = getattr(start, field), getattr(end, field)
        if field in ("yaw", "roll"):
            delta = (last - first + 180) % 360 - 180
            if delta == -180 and last > first:
                delta = 180
            angles[field] = (first + weight * delta + 180) % 360 - 180
        else:
            angles[field] = first + weight * (last - first)
    return _View(**angles)


def _camera_options(view: _View, width: int, height: int) -> dict[str, str]:
    vfov = math.degrees(2 * math.atan(math.tan(math.radians(view.hfov) / 2)
                                     * height / width))
    return {
        "yaw": f"{view.yaw:.6f}",
        "pitch": f"{view.pitch:.6f}",
        "roll": f"{view.roll:.6f}",
        "h_fov": f"{view.hfov:.6f}",
        "v_fov": f"{vfov:.6f}",
    }


def _commands(keyframes: list[tuple[int, _View]], *, width: int, height: int,
              fps: int, target: str) -> list[str]:
    previous = _camera_options(keyframes[0][1], width, height)
    commands = []
    moving_frames = 0
    for (first, start), (last, end) in zip(keyframes, keyframes[1:]):
        if start == end:
            continue
        moving_frames += last - first
        if moving_frames > _MAX_MOVING_FRAMES:
            raise ValueError(f"reframe supports at most {_MAX_MOVING_FRAMES} moving frames")
        for frame in range(first + 1, last + 1):
            view = end if frame == last else _interpolate(
                start, end, (frame - first) / (last - first))
            options = _camera_options(view, width, height)
            updates = [
                f"{target} {name} {value}" for name, value in options.items()
                if value != previous[name]
            ]
            if updates:
                # The command starts between consecutive CFR frame timestamps.
                # A missing/delayed input frame still receives all earlier updates.
                trigger = (frame - 0.25) / fps
                commands.append(f"{trigger:.6f} {','.join(updates)}")
            previous = options
    return commands


def compile_reframe(
    reframe: object, *, width: int, height: int, fps: int, duration: float,
    target: str = _TARGET,
) -> list[str]:
    """Return single-input filters for a full stitched mono equirectangular segment.

    Apply after CFR normalization, with timestamps in seconds relative to the
    segment origin. Output is rectilinear at the requested dimensions and SAR 1.
    """
    if any(type(axis) is not int or not 2 <= axis <= 32766 or axis % 2
           for axis in (width, height)):
        raise ValueError("reframe requires even output dimensions from 2 to 32766")
    if type(fps) is not int or not 1 <= fps <= 2**31 - 1:
        raise ValueError("reframe requires a positive integer frame rate")
    if type(duration) not in (int, float) or not 0 < duration <= 2**53 / fps:
        raise ValueError("reframe requires a positive finite duration")
    if not isinstance(reframe, dict) or reframe.get("projection") != "equirectangular":
        raise ValueError("reframe requires an explicit equirectangular projection")
    if reframe.keys() - {"projection", "keyframes"} - _ANGLE_BOUNDS.keys():
        raise ValueError("unexpected field on reframe")

    view = _with_angles(_View(), reframe)
    last_frame = max(0, math.ceil(duration * fps - 1e-9) - 1)
    raw_keyframes = reframe.get("keyframes", [])
    if not isinstance(raw_keyframes, list) or len(raw_keyframes) > _MAX_KEYFRAMES:
        raise ValueError(f"reframe.keyframes must be a list of at most {_MAX_KEYFRAMES} views")
    if raw_keyframes and fps > 240:
        raise ValueError("reframe.keyframes support output frame rates up to 240 fps")

    keyframes = [(0, view)]
    previous_time = 0.0
    for index, keyframe in enumerate(raw_keyframes):
        try:
            if not isinstance(keyframe, dict) or keyframe.keys() - {"time"} - _ANGLE_BOUNDS.keys():
                raise ValueError("expected a view with time and camera angles")
            time = _number(keyframe.get("time"), "time", 0, duration)
            frame = min(last_frame, math.ceil(time * fps - 1e-9))
            if time <= previous_time or frame <= keyframes[-1][0]:
                raise ValueError("time must increase across distinct rendered frames")
            keyframes.append((frame, _with_angles(keyframes[-1][1], keyframe)))
            previous_time = time
        except ValueError as exc:
            raise ValueError(f"reframe.keyframes[{index}]: {exc}") from exc

    options = _camera_options(view, width, height)
    projection = (
        f"{target}=input=equirect:output=flat:w={width}:h={height}:"
        + ":".join(f"{name}={value}" for name, value in options.items())
    )
    filters = []
    commands = _commands(keyframes, width=width, height=height, fps=fps, target=target)
    if commands:
        # Keep runtime orientation updates absolute.
        projection += ":reset_rot=1"
        filters.append("sendcmd=c='" + ";".join(commands) + "'")
    filters += [projection, "setsar=1", "sidedata=mode=delete:type=SPHERICAL"]
    return filters


def compile_layout(layout, *, width, height, fps, duration, normalized=False):
    """Compile concurrent views from one timestamp-normalized panorama stream."""
    kind = layout["kind"]
    if kind == "split":
        left = width // 4 * 2
        dimensions = ((left, height), (width - left, height))
        combine = "hstack=inputs=2"
    elif kind == "stacked":
        top = height // 4 * 2
        dimensions = ((width, top), (width, height - top))
        combine = "vstack=inputs=2"
    elif kind == "inset":
        dimensions = ((width, height), (width // 6 * 2, height // 6 * 2))
        corner = layout["corner"]
        if corner not in ("top-left", "top-right", "bottom-left", "bottom-right"):
            raise ValueError("Invalid inset corner")
        x = "12" if corner.endswith("left") else "W-w-12"
        y = "12" if corner.startswith("top") else "H-h-12"
        combine = f"overlay=x={x}:y={y}:shortest=1"
    else:
        raise ValueError("Invalid spherical layout")
    views = layout["views"]
    if len(views) != 2:
        raise ValueError("Spherical layouts require two virtual cameras")
    branches = []
    for index, (view, (w, h)) in enumerate(zip(views, dimensions)):
        filters = compile_reframe(view, width=w, height=h, fps=fps, duration=duration,
                                  target=f"v360@vsi_sphere_{index}")
        branches.append(f"[p{index}]" + ",".join(filters) + f"[view{index}]")
    clock = "" if normalized else f"fps={fps},"
    return ";".join([clock + "split=2[p0][p1]", *branches, "[view0][view1]" + combine])
