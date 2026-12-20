"""Decoded picture checks must detect incorrect content even when all PTS match."""

import subprocess

from intercut import assert_output, verify_output


def render(path, graph, *options):
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            graph,
            "-map",
            "0",
            *options,
            "-c:v",
            "ffv1",
            path,
        ],
        check=True,
        timeout=15,
    )
    return path


def test_missing_overlay_on_second_video_and_odd_crop(tmp_path):
    base = "color=black:s=16x12:r=4:d=1,split[out0][base];"
    plain = render(tmp_path / "plain.nut", base + "[base]null[out1]")
    inset = render(
        tmp_path / "inset.nut",
        base + "color=white:s=2x2:r=4:d=1[inset];[base][inset]overlay=x=6:y=4[out1]",
    )
    assert_output(plain, reference=inset, pixel_frames=[0])
    options = {"reference": inset, "pixel_frames": [0], "video_stream": 1}
    assert_output(plain, region=(0, 0, 6, 12), **options)
    # RGB cropping must preserve odd coordinates on a subsampled source.
    (error,) = verify_output(plain, region=(5, 3, 3, 3), **options).errors
    assert error["code"] == "pixels"
    assert error["location"] == "output.v:1.frame[0].pixel[6,4].r"
    assert (error["time"], error["actual"], error["expected"]) == ("0", 0, 255)


def test_frozen_picture_on_irregular_clock(tmp_path):
    def sequence(name, red):
        return render(
            tmp_path / name,
            f"color=s=16x12:r=4:d=1,format=rgb24,geq=r='10*({red})':g=24:b=42",
            "-vf",
            r"settb=1/100,setpts=PTS+gte(N\,2)*7",
            "-fps_mode",
            "passthrough",
            "-enc_time_base",
            "filter",
        )

    source = sequence("source.nut", "N")
    frozen = sequence("frozen.nut", "N-eq(N,2)")
    assert_output(frozen, reference=source, pixel_frames=[0, 1, 3])
    report = assert_output(frozen, reference=source, pixel_frames=[0, 2], pixel_tolerance=10)
    assert report.actual["pixel_frames"] == [0, 2]
    (error,) = verify_output(
        frozen, reference=source, pixel_frames=[1, 2, 3], pixel_tolerance=9
    ).errors
    assert error["code"] == "pixels"
    assert error["location"] == "output.v:0.frame[2].pixel[0,0].r"
    assert (error["time"], error["actual"], error["expected"]) == ("57/100", 10, 20)


def test_no_silent_resize_crop_or_missing_picture(tmp_path):
    small = render(tmp_path / "small.nut", "color=s=16x12:r=4:d=1")
    large = render(tmp_path / "large.nut", "color=s=32x24:r=4:d=1")
    (error,) = verify_output(small, reference=large, pixel_frames=[0]).errors
    assert error["code"] == "pixel_size"
    (error,) = verify_output(small, reference=small, pixel_frames=[1], region=(15, 0, 2, 1)).errors
    assert error["code"] == "pixel_region"
    (error,) = verify_output(small, reference=small, pixel_frames=[4]).errors
    assert error["code"] == "pixel_frame"
    assert error["location"] == "output.v:0.frame[4]"
