"""Exercise the documented recipes with real media, without network access."""

import json
import subprocess
import wave

import pytest

import ffmpeg_sdk as ff

np = pytest.importorskip("numpy")

from examples import montage, use_cases


def streams(path):
    return [s["codec_type"] for s in ff.probe_media(path)["streams"]]


def audio(path):
    return subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a", "-f", "s16le", "-"]
    )


def test_demo(tmp_path):
    out = tmp_path / "review files"
    use_cases.main(["--output", str(out)])
    report = json.loads((out / "report.json").read_text())
    assert set(report) == {
        "audit",
        "proxy",
        "gif",
        "speech",
        "storyboard",
        "cuts",
        "mask",
        "lossless",
    }
    assert report["audit"]["streams"] == ["h264", "pcm_s16le"]
    audit = json.loads((out / "audit.json").read_text())
    assert audit["first_frame"]["bit_depth"] == 8
    assert streams(out / "proxy.mp4") == ["video", "audio"]
    with ff.VideoReader(out / "proxy.mp4") as reader:
        assert (reader.width, reader.height) == (160, 90)
        assert len(reader.build_index()) == 72
    with ff.VideoReader(out / "palette.png") as palette:
        assert (palette.width, palette.height) == (16, 16)
    gif = out / "preview.gif"
    assert streams(gif) == ["video"]
    # The Netscape extension uses a zero repeat count for infinite looping.
    assert b"NETSCAPE2.0\x03\x01\x00\x00\x00" in gif.read_bytes()
    with ff.VideoReader(gif) as animation:
        assert (animation.width, animation.height) == (320, 180)
        assert animation.fps == 10
        frames = list(animation)
        assert len(frames) == 30
        assert frames[0].to_bytes() != frames[-1].to_bytes()
    with wave.open(str(out / "speech.wav")) as track:
        assert track.getnchannels() == 1 and track.getframerate() == 16000
        assert track.getsampwidth() == 2 and track.getnframes() == 48000
    job = ff.from_json((out / "proxy.json").read_text())
    assert job.to_ir()["outputs"][0]["url"] == str(out / "proxy.mp4")
    with ff.VideoReader(out / "storyboard.png") as reader:
        sheet = reader.read().numpy()
        assert sheet.shape == (180, 640, 3)
        assert np.abs(sheet[:90].astype(float) - sheet[90:]).mean() > 100
    hits = json.loads((out / "cuts-cpu.json").read_text())
    assert [(hit["frame"], hit["pts"]) for hit in hits] == [(36, "3/2")]
    src = out / "source.mkv"
    masked = out / "masked.mkv"
    assert audio(src) == audio(masked)
    with ff.VideoReader(src) as original, ff.VideoReader(masked) as edited:
        assert original.build_index() == edited.build_index()
        pixels = edited[36].numpy()
        assert pixels[125:].max() < 10 and pixels[:110].max() > 200
    assert report["mask"]["bytes"] == masked.stat().st_size
    assert report["lossless"]["frames"] == 72
    assert streams(out / "rgb.mkv") == ["video"]
    with ff.VideoReader(src) as original, ff.VideoReader(out / "rgb.mkv") as restored:
        for a, b in zip(original, restored, strict=True):
            assert a.to_bytes() == b.to_bytes()


def test_silent_input_and_existing_directory(tmp_path):
    src = tmp_path / "silent.mkv"
    with ff.VideoWriter(src, width=64, height=48, fps=25) as writer:
        for value in (50, 120):
            writer.write(bytes([value]) * (64 * 48 * 3))
    out = tmp_path / "selected"
    args = [
        "--input",
        str(src),
        "--output",
        str(out),
        "--case",
        "proxy",
        "--case",
        "mask",
        "--case",
        "speech",
    ]
    use_cases.main(args)
    assert streams(out / "proxy.mp4") == streams(out / "masked.mkv") == ["video"]
    assert not (out / "source.mkv").exists()
    assert not (out / "speech.wav").exists()
    assert "skipped" in json.loads((out / "report.json").read_text())["speech"]
    before = (out / "report.json").read_bytes()
    with pytest.raises(SystemExit):
        use_cases.main(args)
    assert (out / "report.json").read_bytes() == before


def test_montage(tmp_path):
    dest = montage.render(tmp_path / "highlight reel")
    video, music = ff.probe_media(dest)["streams"]
    assert (video["codec_name"], music["codec_name"]) == ("h264", "aac")
    assert float(video["duration"]) == pytest.approx(5, abs=0.04)
    assert float(music["duration"]) == pytest.approx(5, abs=0.04)

    # Sample the static sky on each side, away from the moving ridgelines.
    def sky(frame):
        band = frame.numpy()[15:50]
        return np.array([band[:, 30:180].mean((0, 1)), band[:, 460:600].mean((0, 1))])

    with ff.VideoReader(dest) as reader:
        assert (reader.width, reader.height, reader.fps) == (640, 360, 24)
        assert len(reader.build_index()) == 120
        dawn, blend, day, wipe, night = (sky(reader[i]) for i in (12, 42, 60, 78, 108))
    assert dawn[0, 0] > day[0, 0] + 70
    assert day[0, 1] > night[0, 1] + 70
    np.testing.assert_allclose(blend, (dawn + day) / 2, atol=10)
    np.testing.assert_allclose(wipe[0], day[0], atol=10)
    np.testing.assert_allclose(wipe[1], night[1], atol=10)

    samples = np.frombuffer(audio(dest), dtype="<i2")
    assert music["channels"] == 1 and int(music["sample_rate"]) == 48000
    # Compare 20 ms windows inside the program, excluding any AAC padding.
    level = samples[120000:120960].std()
    assert level > 1000
    assert samples[:960].std() < level / 4
    assert samples[239040:240000].std() < level / 4
