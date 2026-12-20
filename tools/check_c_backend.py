#!/usr/bin/env python3
"""G12: Differential conformance gate — CLI backend vs C libav* backend (SPEC P2).

Builds `build/libffir.a`, `build/ffir`, and `build/test_ffir`, runs the pure C unit
tests, and executes the same IR pipelines through BOTH backends (`ffmpeg` CLI vs
C `libav*`), asserting bit-exact decoded video and audio MD5 parity on lossless
pipelines (remux, filtered transcode, and deeply nested multi-input `.ff` DAGs) plus
RGB24 frame extraction and `EscapeHatchUnsupported` enforcement.

    python3 tools/check_c_backend.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ffmpeg_sdk

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")
    if not ok:
        FAILS.append(name)


def decoded_md5(path: Path, stream: str) -> str:
    res = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-map",
            f"0:{stream}",
            "-f",
            "md5",
            "-",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def make_clip(path: Path, src: str, freq: int, duration: int = 2) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"{src}=size=320x180:rate=25:duration={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-y",
            str(path),
        ],
        check=True,
    )


def check_native_outputs(src: Path, reference: Path, td: Path) -> None:
    names = [f"copy-{i}.mkv" for i in range(9)]
    ir = ffmpeg_sdk.remux(src, names[0]).to_ir()
    ir["outputs"] = [
        {**ir["outputs"][0], "id": f"out{i}", "url": name} for i, name in enumerate(names)
    ]
    job = ffmpeg_sdk.from_ir(ir)
    copies = [(td / name).resolve() for name in names]
    receipt = job.run(backend="libav", workdir=td, overwrite=False)
    check(
        "native remux reports all nine destinations",
        receipt.ok and receipt.files == [str(path) for path in copies] and not receipt.partial,
        f"files={receipt.files} error={receipt.report}",
    )
    if receipt.ok and reference.is_file():
        for stream in ("v:0", "a:0"):
            expected = decoded_md5(reference, stream)
            mismatches = [
                path.name
                for path in copies
                if not path.is_file() or decoded_md5(path, stream) != expected
            ]
            check(
                f"all nine native copies match the CLI remux on {stream}",
                not mismatches,
                f"missing or different: {mismatches}",
            )

    # Exercise the worker's own checks even if Python validation catches these cases.
    blocked = td / "blocked"
    blocked.mkdir()
    sentinel = blocked / names[-1]
    sentinel.write_bytes(b"keep")
    failed = job.run(backend="libav", workdir=blocked, overwrite=False, check=False)
    check(
        "native remux checks the ninth destination before writing any files",
        not failed.ok
        and "already exists" in str(failed.report)
        and sentinel.name in str(failed.report)
        and list(blocked.iterdir()) == [sentinel]
        and sentinel.read_bytes() == b"keep",
        f"files={failed.files} error={failed.report}",
    )

    first, second = td / "first.mkv", td / "second.mkv"
    ir = ffmpeg_sdk.transcode(
        src, first, scale=(160, 90), video_codec="ffv1", crf=None, audio_codec=None
    ).to_ir()
    ir["outputs"].append({**ir["outputs"][0], "id": "out1", "url": str(second)})
    failed = ffmpeg_sdk.from_ir(ir).run(backend="libav", overwrite=False, check=False)
    check(
        "native graph rejects a reused output pad before writing and suggests split",
        not failed.ok
        and "split" in str(failed.report)
        and not first.exists()
        and not second.exists(),
        f"files={failed.files} error={failed.report}",
    )

    # An implicit audio conversion adds a graph with no corresponding IR entry.
    # The explicit video pad must still resolve to the correct later output.
    audio = {"select": {"kind": "media", "file": "in0", "media": "audio"}}
    ir["outputs"][0] = {
        "id": "out0",
        "url": str(first),
        "streams": [{"source": audio, "codec": "pcm_s16le"}],
    }
    mixed = ffmpeg_sdk.from_ir(ir).run(backend="libav", overwrite=False)
    check(
        "native conversion and explicit video graph route to separate outputs",
        mixed.ok
        and decoded_md5(first, "a:0") == decoded_md5(src, "a:0")
        and ffmpeg_sdk.verify_output(second, frames=50, layout=["video"]).ok,
        str(mixed.report),
    )


def check_route_limits(a: Path, td: Path) -> None:
    # Use the C worker directly, including for plans a front end would reject.
    def run(plan: dict) -> dict:
        proc = subprocess.run(
            [ROOT / "build/ffir", "run", "-", "--json"],
            input=json.dumps(plan),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        return json.loads(proc.stdout)

    def timing(path: Path, index: int) -> dict:
        return json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    f"v:{index}",
                    "-show_entries",
                    "stream=time_base,sample_aspect_ratio:packet=pts,dts,duration",
                    "-of",
                    "json",
                    path,
                ]
            )
        )

    # FFV1 in Matroska carries the aspect ratio and default duration in the container.
    b = td / "anamorphic.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=24:duration=0.5,setsar=4/3",
            "-c:v",
            "ffv1",
            b,
        ],
        check=True,
    )
    explicit, implicit = td / "explicit.mkv", td / "implicit.mkv"
    inputs = [{"id": f"clip{i}", "url": str(a if i < 16 else b)} for i in range(17)]
    source = {"select": {"kind": "media", "file": "clip16", "media": "video"}}
    stream = {"source": source, "codec": "copy"}
    output = {"id": "out0", "url": str(explicit), "streams": [stream] * 33}
    plan = {"ir_version": "1.0.0", "inputs": inputs, "outputs": [output]}
    result = run(plan)
    check(
        "stream 33 selects named input 17",
        result["ok"]
        and decoded_md5(explicit, "v:32") == decoded_md5(b, "v:0")
        and timing(explicit, 32) == timing(b, 0),
        result["error"],
    )
    if result["ok"]:
        result = run(ffmpeg_sdk.remux(explicit, implicit).to_ir())
        check(
            "implicit copy preserves stream 33",
            result["ok"]
            and decoded_md5(implicit, "v:32") == decoded_md5(b, "v:0")
            and timing(implicit, 32) == timing(b, 0),
            result["error"],
        )

    blocked = td / "unsupported.mkv"
    output.update(
        url=str(blocked), streams=[dict(stream, bitstream_filters=[{"filter": "null"}] * 9)]
    )
    result = run(plan)
    check(
        "excess bitstream filters fail before output I/O",
        not result["ok"] and "bitstream filters" in result["error"] and not blocked.exists(),
        result["error"],
    )
    plan = ffmpeg_sdk.transcode(a, blocked, scale=(160, 90)).to_ir()
    plan["graphs"] = [dict(plan["graphs"][0], id=f"g{i}") for i in range(33)]
    result = run(plan)
    check(
        "excess graphs fail before output I/O",
        not result["ok"] and "graphs" in result["error"] and not blocked.exists(),
        result["error"],
    )
    plan["graphs"] = plan["graphs"][:1]
    label = next(n for n in plan["graphs"][0]["nodes"] if n["kind"] == "label")
    label["as"] = plan["outputs"][0]["streams"][0]["source"]["pad"] = "v" * 64
    result = run(plan)
    check(
        "graph rendering refuses to shorten pad labels",
        not result["ok"] and "label" in result["error"] and not blocked.exists(),
        result["error"],
    )


def main() -> int:
    build = subprocess.run(
        [str(ROOT / "c" / "build.sh")], cwd=str(ROOT), capture_output=True, text=True, check=False
    )
    check("c/build.sh builds libffir.a, ffir, and test_ffir", build.returncode == 0, build.stderr)
    if build.returncode != 0:
        print("c backend: RED")
        return 1

    with tempfile.TemporaryDirectory(prefix="ffir-diff-") as td_s:
        td = Path(td_s)
        a = td / "a.mp4"
        b = td / "b.mp4"
        make_clip(a, "testsrc", 440)
        make_clip(b, "testsrc2", 660)

        t_out = td / "c_unit.mkv"
        c_test = subprocess.run(
            [str(ROOT / "build" / "test_ffir"), str(a), str(t_out)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        check(
            "pure C unit suite (build/test_ffir) passes",
            c_test.returncode == 0,
            c_test.stdout[-300:] + c_test.stderr[-300:],
        )

        cli_rmx, c_rmx = td / "cli_remux.mkv", td / "c_remux.mkv"
        r1a = ffmpeg_sdk.remux(a, cli_rmx).run(backend="cli")
        r1b = ffmpeg_sdk.remux(a, c_rmx).run(backend="libav")
        check("remux: both backends succeed", r1a.ok and r1b.ok, f"cli={r1a.report} c={r1b.report}")
        if r1a.ok and r1b.ok:
            check(
                "remux: bit-exact decoded video + audio parity (CLI == C libav*)",
                decoded_md5(cli_rmx, "v:0") == decoded_md5(c_rmx, "v:0")
                and decoded_md5(cli_rmx, "a:0") == decoded_md5(c_rmx, "a:0"),
                f"v={decoded_md5(cli_rmx, 'v:0')} vs {decoded_md5(c_rmx, 'v:0')}",
            )
        check_native_outputs(a, cli_rmx, td)
        check_route_limits(a, td)

        cli_tr, c_tr = td / "cli_tr.mkv", td / "c_tr.mkv"
        r2a = ffmpeg_sdk.transcode(
            a,
            cli_tr,
            video_codec="ffv1",
            audio_codec="pcm_s16le",
            crf=None,
            audio_bitrate=None,
            scale=(160, 90),
        ).run(backend="cli")
        r2b = ffmpeg_sdk.transcode(
            a,
            c_tr,
            video_codec="ffv1",
            audio_codec="pcm_s16le",
            crf=None,
            audio_bitrate=None,
            scale=(160, 90),
        ).run(backend="libav")
        check(
            "filtered transcode: both backends succeed",
            r2a.ok and r2b.ok,
            f"cli={r2a.report} c={r2b.report}",
        )
        if r2a.ok and r2b.ok:
            check(
                "filtered transcode: bit-exact decoded video + audio parity (CLI == C libav*)",
                decoded_md5(cli_tr, "v:0") == decoded_md5(c_tr, "v:0")
                and decoded_md5(cli_tr, "a:0") == decoded_md5(c_tr, "a:0"),
                f"v={decoded_md5(cli_tr, 'v:0')} vs {decoded_md5(c_tr, 'v:0')} | "
                f"a={decoded_md5(cli_tr, 'a:0')} vs {decoded_md5(c_tr, 'a:0')}",
            )

        script = f"""
        import "{ROOT / "examples" / "helpers.ff"}"
        main = open($a)
        cam  = open($b)
        intro = main[0s..0.5s] |> scale(320x180) |> fade_in(0.25s)
        body  = main[0.5s..1.5s]
        cam_b = cam[0s..1s]
        mosaic = grid(2x2, [body.v, cam_b.v, body.v |> hflip, cam_b.v |> vflip], cell: 160x90)
        master = clip(video: pip(mosaic, body.v, width: 80), audio: body.a * -2dB & cam_b.a * -6dB)
        (intro ++ master) -> $out {{ codec("ffv1", media: "video"), pcm }}
        """
        cli_g, c_g = td / "cli_grid.mkv", td / "c_grid.mkv"
        r3a = ffmpeg_sdk.from_dsl(script, params={"a": str(a), "b": str(b), "out": str(cli_g)}).run(
            backend="cli"
        )
        r3b = ffmpeg_sdk.from_dsl(script, params={"a": str(a), "b": str(b), "out": str(c_g)}).run(
            backend="libav"
        )
        check(
            "complex .ff DAG: both backends succeed",
            r3a.ok and r3b.ok,
            f"cli={r3a.report} c={r3b.report}",
        )
        if r3a.ok and r3b.ok:
            v_match = decoded_md5(cli_g, "v:0") == decoded_md5(c_g, "v:0")
            a_match = decoded_md5(cli_g, "a:0") == decoded_md5(c_g, "a:0")
            check(
                "complex .ff DAG: bit-exact decoded video + audio parity (CLI == C libav*)",
                v_match and a_match,
                f"v_match={v_match} a_match={a_match}",
            )

        frames = list(
            ffmpeg_sdk.transcode(a, td / "unused.mp4", scale=(160, 90)).iter_frames(max_frames=5)
        )
        check(
            "iter_frames streams exact RGB24 frames via C libav* worker",
            len(frames) == 5
            and all(w == 160 and h == 90 and len(rgb) == 160 * 90 * 3 for w, h, rgb in frames),
            f"got {len(frames)} frames",
        )

    print(f"c backend: {len(FAILS)} failure(s)")
    print("c backend: " + ("RED" if FAILS else "GREEN"))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
