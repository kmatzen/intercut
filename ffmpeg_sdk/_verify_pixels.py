"""Compare selected pictures in presentation order, in decoded RGB24 units."""

from ffmpeg_sdk._verify_decode import decode


def check_pixels(
    report,
    path,
    reference,
    video_stream,
    frames,
    region,
    tolerance,
    output_stream,
    reference_stream,
    times,
):
    selector = f"v:{video_stream}"
    location = f"output.{selector}"
    size = [output_stream["width"], output_stream["height"]]
    expected_size = [reference_stream["width"], reference_stream["height"]]
    if size != expected_size:
        report._fail(
            "pixel_size", location, size, expected_size, "Compare pictures at the same resolution."
        )
        return
    x, y, width, height = region or (0, 0, *size)
    if x + width > size[0] or y + height > size[1]:
        report._fail(
            "pixel_region",
            location,
            list(region),
            f"within {size[0]}x{size[1]}",
            "Choose a region inside the decoded picture.",
        )
        return
    for index in frames:
        if index not in times:
            report._fail(
                "pixel_frame",
                f"{location}.frame[{index}]",
                None,
                "decoded frame",
                "Check the zero-based frame index against the output frame count.",
            )
            return

    # Convert before cropping so odd coordinates on subsampled video are exact.
    # Do not seek by time or let FFmpeg synthesize frames for irregular clocks.
    select = "+".join(f"eq(n,{index})" for index in frames)
    filters = f"select='{select}',format=rgb24,crop={width}:{height}:{x}:{y}"
    args = [
        "-vf",
        filters,
        "-fps_mode",
        "passthrough",
        "-frames:v",
        str(len(frames)),
        "-f",
        "rawvideo",
    ]
    length = width * height * 3
    with decode(path, selector, args) as output, decode(reference, selector, args) as ref:
        for index in frames:
            actual, expected = output.read(length), ref.read(length)
            if len(actual) != length or len(expected) != length:
                raise RuntimeError(f"Incomplete RGB24 frame at {selector}.frame[{index}]")
            if actual == expected:
                continue
            for offset, (value, wanted) in enumerate(zip(actual, expected, strict=True)):
                if abs(value - wanted) > tolerance:
                    row, col = divmod(offset // 3, width)
                    channel = "rgb"[offset % 3]
                    report._fail(
                        "pixels",
                        f"{location}.frame[{index}].pixel[{x + col},{y + row}].{channel}",
                        value,
                        wanted,
                        f"Check layers and colors. Allowed RGB channel error is {tolerance}.",
                        time=times[index],
                    )
                    return
        if output.read(1) or ref.read(1):
            raise RuntimeError(f"Unexpected RGB24 data after {len(frames)} selected frames")
    report.actual["pixel_frames"] = list(frames)
