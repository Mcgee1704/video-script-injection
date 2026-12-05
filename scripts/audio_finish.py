"""Sample-aligned ambience replacement for the first audio stream of a clip."""

import math
import struct
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


SAMPLE_RATE = 48_000
CHANNELS = 2
SAMPLE_WIDTH = 2
FRAME_WIDTH = CHANNELS * SAMPLE_WIDTH
CHUNK_FRAMES = 16_384
MAX_WAV_FRAMES = (2 ** 32 - 1 - 36) // FRAME_WIDTH
TONE_CONTROLS = (
    ("highpass_hz", 20, 20_000, "highpass=f="),
    ("lowpass_hz", 20, 20_000, "lowpass=f="),
    ("gain_db", -30, 12, "volume="),
)


def source_clock_filter(rate):
    """Align source audio to packet time, tolerating millisecond timestamp rounding."""
    return f"aresample={rate}:async=1:min_hard_comp=0.002:first_pts=0"


@dataclass(frozen=True)
class Replacement:
    """Half-open destination and donor ranges in sample frames."""

    start: int
    end: int
    donor_start: int
    fade: int
    donor_gain_db: float = 0

    @property
    def donor_end(self):
        return self.donor_start + self.end - self.start


def _seconds(value, name):
    if type(value) not in (int, float):
        raise ValueError(f"{name} must be a finite number of seconds")
    seconds = Decimal(str(value))
    if not seconds.is_finite() or seconds < 0:
        raise ValueError(f"{name} must be a finite nonnegative number of seconds")
    return seconds


def _frame_count(duration):
    seconds = _seconds(duration, "duration")
    if seconds <= 0 or seconds * SAMPLE_RATE > MAX_WAV_FRAMES:
        raise ValueError("duration must be positive and fit in a PCM WAV")
    return math.ceil(seconds * SAMPLE_RATE)


def validate_replacements(duration, replacements):
    """Validate a JSON replacement list and return its sample-frame ranges in edit order."""
    frames = _frame_count(duration)
    if not isinstance(replacements, list):
        raise ValueError("replacements must be a list")
    duration = _seconds(duration, "duration")
    repairs = []
    occupied = []
    required = {"start", "end", "donor_start"}
    for index, entry in enumerate(replacements, 1):
        name = f"replacement {index}"
        if not isinstance(entry, dict) or not required <= entry.keys() <= required | {"fade", "donor_gain_db"}:
            raise ValueError(f"{name} requires start, end and donor_start, with optional fade and donor_gain_db")
        start = _seconds(entry["start"], f"{name} start")
        end = _seconds(entry["end"], f"{name} end")
        donor = _seconds(entry["donor_start"], f"{name} donor_start")
        fade = _seconds(entry.get("fade", 0), f"{name} fade")
        if not start < end <= duration or donor > duration or fade > duration:
            raise ValueError(f"{name} has an invalid time range")

        # Widen the removed span so partial sample frames at its edges are included.
        gain = entry.get("donor_gain_db", 0)
        tone_filters({"gain_db": gain})
        repair = Replacement(math.floor(start * SAMPLE_RATE), math.ceil(end * SAMPLE_RATE),
                             round(donor * SAMPLE_RATE), round(fade * SAMPLE_RATE), gain)
        for label, first, last in (
            ("destination", repair.start - repair.fade, repair.end + repair.fade),
            ("donor", repair.donor_start - repair.fade, repair.donor_end + repair.fade),
        ):
            if first < 0 or last > frames:
                raise ValueError(f"{name} {label} and fade must fit within the clip")
            occupied.append((first, last, label == "destination", f"{name} {label}"))
        repairs.append(repair)

    # Donors are read from the unmodified source. Overlapping reads are safe,
    # while every destination (including both fades) must remain exclusive.
    last_read_end = last_write_end = 0
    for first, last, destination, label in sorted(occupied):
        if first < last_write_end or (destination and first < last_read_end):
            raise ValueError(f"{label} would overlap another destination or its donor")
        if destination:
            last_write_end = last
        else:
            last_read_end = max(last_read_end, last)
    return tuple(sorted(repairs, key=lambda repair: repair.start))


def tone_filters(settings):
    """Convert bounded per-segment audio controls into FFmpeg filters."""
    if not isinstance(settings, dict) or settings.keys() - {name for name, *_ in TONE_CONTROLS}:
        raise ValueError("tone settings must be an object with highpass_hz, lowpass_hz or gain_db")
    filters = []
    for name, lower, upper, option in TONE_CONTROLS:
        if name not in settings:
            continue
        value = settings[name]
        if type(value) not in (int, float) or not lower <= value <= upper:
            raise ValueError(f"{name} must be a number from {lower} to {upper}")
        unit = "dB" if name == "gain_db" else ""
        filters.append(f"{option}{value}{unit}")
    if settings.get("highpass_hz", 0) >= settings.get("lowpass_hz", SAMPLE_RATE / 2):
        raise ValueError("highpass_hz must be lower than lowpass_hz")
    return tuple(filters)


def _scaled_pcm(samples, gain):
    if gain == 1:
        return samples
    result = bytearray(len(samples))
    for index, (value,) in enumerate(struct.iter_unpack("<h", samples)):
        struct.pack_into("<h", result, 2 * index, max(-32768, min(32767, round(value * gain))))
    return result


def _copy_range(source, output, start, end, gain=1):
    source.seek(start * FRAME_WIDTH)
    for position in range(start, end, CHUNK_FRAMES):
        frames = min(CHUNK_FRAMES, end - position)
        samples = source.read(frames * FRAME_WIDTH)
        output.writeframesraw(_scaled_pcm(samples, gain).ljust(frames * FRAME_WIDTH, b"\0"))


def _require_donor_signal(donor, repair):
    donor.seek(repair.donor_start * FRAME_WIDTH)
    for position in range(repair.donor_start, repair.donor_end, CHUNK_FRAMES):
        samples = donor.read(min(CHUNK_FRAMES, repair.donor_end - position) * FRAME_WIDTH)
        if samples.strip(b"\0"):
            return
    raise ValueError(f"replacement donor at {repair.donor_start / SAMPLE_RATE:g}s is silent")


def _blend(source, donor, output, start, donor_start, frames, toward_donor, gain):
    source.seek(start * FRAME_WIDTH)
    donor.seek(donor_start * FRAME_WIDTH)
    for position in range(0, frames, CHUNK_FRAMES):
        count = min(CHUNK_FRAMES, frames - position)
        original = source.read(count * FRAME_WIDTH).ljust(count * FRAME_WIDTH, b"\0")
        replacement = _scaled_pcm(donor.read(count * FRAME_WIDTH), gain)
        mixed = bytearray(count * FRAME_WIDTH)
        pairs = zip(struct.iter_unpack("<hh", original), struct.iter_unpack("<hh", replacement))
        for offset, (original_frame, donor_frame) in enumerate(pairs):
            weight = (position + offset + 1) / (frames + 1)
            if not toward_donor:
                weight = 1 - weight
            left, right = (round(a * (1 - weight) + b * weight)
                           for a, b in zip(original_frame, donor_frame))
            struct.pack_into("<hh", mixed, offset * FRAME_WIDTH, left, right)
        output.writeframesraw(mixed)


def repair_track(source: Path, duration: float, replacements: list, output: Path, *, storage=None) -> None:
    """Write an aligned 48 kHz stereo WAV, with fades outside each removed span."""
    repairs = validate_replacements(duration, replacements)
    frames = _frame_count(duration)
    if source.resolve() == output.resolve():
        raise ValueError("repair output must be separate from the source")
    if storage:
        storage.check(2 * frames * FRAME_WIDTH + 44)
    with tempfile.TemporaryDirectory(prefix=".audio-repair-", dir=output.parent) as directory:
        decoded = Path(directory) / "source.pcm"
        result = Path(directory) / "result.wav"
        command = [
            "ffmpeg", "-v", "error", "-nostdin", "-xerror",
            "-protocol_whitelist", "file", "-i", str(source),
            "-map", "0:a:0", "-af",
            f"{source_clock_filter(SAMPLE_RATE)},atrim=end_sample={frames}",
            "-ac", str(CHANNELS), "-c:a", "pcm_s16le", "-f", "s16le", str(decoded),
        ]
        if storage:
            storage.run(command)
            storage.check(frames * FRAME_WIDTH + 44)
        else:
            subprocess.run(command, check=True)
        decoded_frames = decoded.stat().st_size // FRAME_WIDTH
        if any(repair.donor_end + repair.fade > decoded_frames for repair in repairs):
            raise ValueError("replacement donor and fade must fit within the decoded audio")

        with decoded.open("rb") as original, decoded.open("rb") as donor, \
                wave.open(str(result), "wb") as track:
            track.setnchannels(CHANNELS)
            track.setsampwidth(SAMPLE_WIDTH)
            track.setframerate(SAMPLE_RATE)
            position = 0
            for repair in repairs:
                _require_donor_signal(donor, repair)
                gain = 10 ** (repair.donor_gain_db / 20)
                fade = repair.fade
                _copy_range(original, track, position, repair.start - fade)
                _blend(original, donor, track, repair.start - fade,
                       repair.donor_start - fade, fade, toward_donor=True, gain=gain)
                _copy_range(donor, track, repair.donor_start, repair.donor_end, gain)
                _blend(original, donor, track, repair.end, repair.donor_end,
                       fade, toward_donor=False, gain=gain)
                position = repair.end + fade
            _copy_range(original, track, position, frames)
        result.replace(output)
