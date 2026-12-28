"""Everything that was measured in a recording, as text for the Details panel. check.py says what it means."""

from __future__ import annotations

from soccervideo import check


def _time(seconds: float) -> str:
    """With tenths, to find the place in a player: 3:17.8 or 1:05:17.8"""
    tenths = round(seconds * 10)
    minutes, rest = divmod(tenths, 600)
    text = f"{minutes // 60}:{minutes % 60:02}" if minutes >= 60 else f"{minutes}"
    return f"{text}:{rest // 10:02}.{rest % 10}"


def _share(part: float, whole: float) -> str:
    return f"{100 * part / max(0.001, whole):.2f}%"


def _skips(skips: list, whole: float, before: int | None) -> list:
    """One line for each, in time order. before: see check.judge(). None if there's nothing to say about stitching."""
    if not skips:
        return ["  None"]
    total, longest = sum(skip[1] for skip in skips), max(skip[1] for skip in skips)
    lines = [
        f"  Number: {len(skips)}, of which {sum(1 for skip in skips if skip[1] > check.NOTICED_S)} longer than {check.NOTICED_S} s",
        f"  In all: {total:.2f} s ({_share(total, whole)} of the length)",
        f"  Longest: {longest:.2f} s, average: {total / len(skips):.2f} s",
        f"  {'At':>10}  {'Seconds':>7}" + (f"  {'When stitched':>13}" if before is not None else ""),
    ]
    for skip in skips:
        line = f"  {_time(skip[0]):>10}  {skip[1]:7.2f}"
        lines.append(line if before is None else f"{line}  {_time((before + skip[2]) / check.PICTURES_PER_SECOND):>13}")
    return lines


def _part(part: check.Part) -> list:
    found = part.found
    if found.pictures < 2:
        return ["There's no readable picture in this file."]
    lines = [
        "Picture",
        f"  Length: {_time(found.seconds)}",
        f"  Pictures: {found.pictures}",
        f"  Frame rate: {found.rate:.3f} per second (should be {check.PICTURES_PER_SECOND})",
        f"  Damaged places: {found.damaged}",
    ]
    if part.clock_part:
        lines.append("  The camera probably corrected its clock at the end of this short first part, so these times may be off.")
    lines += ["Skips in the picture", *_skips(found.skips, found.seconds, part.before)]
    if not part.clock_part:
        single = found.thinned_s * check.PICTURES_PER_SECOND
        lines.append(f"  Single pictures missing besides those: about {single:.0f}")
    lines.append("Sound")
    if found.sound_seconds is None:
        lines.append("  None")
    else:
        lines += [
            f"  Length: {_time(found.sound_seconds)}",
            f"  Starts {abs(found.sound_late):.2f} s {'before' if found.sound_late < 0 else 'after'} the picture",
            f"  Loudest: {'not measured' if found.loudest is None else f'{found.loudest:.1f} dB'} (0 is the maximum)",
            "Gaps in the sound", *_skips(found.holes, found.sound_seconds, None),
        ]
    for lens, name in zip(found.lenses, ("left", "right")):
        lines += [
            f"Picture on the {name}",
            f"  Brightness: {lens.brightness:.0f} (0 is black, 255 is white)",
            f"  Contrast: {lens.contrast:.0f} (under 4: nothing to see)",
            f"  Longest time without any change: {lens.frozen_s:.0f} s",
        ]
    return lines


def text(title: str, parts: list) -> str:
    """parts: what check.recording() measured."""
    lines = ["", f"===== {title}"]
    if len(parts) > 1:
        skips = [skip for part in parts for skip in part.found.skips]
        holes = [hole for part in parts for hole in part.found.holes]
        lines += [
            f"All {len(parts)} parts",
            f"  Length: {_time(sum(part.found.seconds for part in parts))}, without what's missing between the parts",
            f"  Pictures: {sum(part.found.pictures for part in parts)}",
            f"  Skips in the picture: {len(skips)}, {sum(skip[1] for skip in skips):.2f} s in all",
            f"  Gaps in the sound: {len(holes)}, {sum(hole[1] for hole in holes):.2f} s in all",
            f"  Damaged places: {sum(part.found.damaged for part in parts)}",
        ]
    for part in parts:
        lines += ["", f"--- {part.name}", *_part(part)]
    return "\n".join(lines) + "\n"
