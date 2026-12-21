"""Intercut provides a typed Python interface to FFmpeg.

Quick start:
    import ffmpeg_sdk

    job = ffmpeg_sdk.transcode("in.mp4", "out.mp4", scale=(1280, 720), crf=24)
    job = ffmpeg_sdk.from_cli("ffmpeg -i in.mp4 -vf scale=1280:720 -c:v libx264 -crf 24 out.mp4")
    job.check()
    receipt = job.run(on_progress=lambda p: print(p.frame, p.speed))
"""

from __future__ import annotations

from ffmpeg_sdk import color
from ffmpeg_sdk.application import ApplicationResult, MediaSample
from ffmpeg_sdk.color import ColorSpec, HDR10Metadata, Signal
from ffmpeg_sdk.decompile import decompile_ir, to_dsl
from ffmpeg_sdk.dsl import (
    Bitrate,
    Clip,
    DSLEvalError,
    DSLSyntaxError,
    DSLTypeError,
    Gain,
    Rate,
    Size,
    Time,
    load_dsl,
    parse_dsl,
)
from ffmpeg_sdk.graph import Graph, InputHandle, Stream
from ffmpeg_sdk.lsp import FFAnalysisService
from ffmpeg_sdk.pipeline import (
    CheckReport,
    Pipeline,
    RunError,
    ValidationError,
    capabilities,
    probe_media,
)
from ffmpeg_sdk.probe import MediaInfo, check_inputs, probe_info
from ffmpeg_sdk.timeline import Timeline
from ffmpeg_sdk.keyframes import Keyframes
from ffmpeg_sdk.verbs import clip, extract_frames, remux, thumbnail, transcode
from ffmpeg_sdk.verify import VerificationError, VerifyReport, assert_output, verify_output
from ffmpeg_sdk.video import Frame, VideoDevice, VideoReader, VideoWriter, device_types
from ffmpeg_sdk.async_video import AsyncVideoReader
from ffmpeg_sdk.batch import BatchError, run_batch
from ffmpeg_sdk.viz import render_ascii, render_dot, render_mermaid

from_cli = Pipeline.from_cli
from_dsl = parse_dsl
from_file = load_dsl
from_ir = Pipeline.from_ir
from_json = Pipeline.from_json
decompile = to_dsl

__all__ = [
    "ApplicationResult",
    "AsyncVideoReader",
    "BatchError",
    "run_batch",
    "MediaSample",
    "color",
    "ColorSpec",
    "HDR10Metadata",
    "Signal",
    "Frame",
    "VideoDevice",
    "device_types",
    "VideoReader",
    "VideoWriter",
    "Bitrate",
    "CheckReport",
    "Clip",
    "DSLEvalError",
    "DSLSyntaxError",
    "DSLTypeError",
    "FFAnalysisService",
    "Gain",
    "Graph",
    "InputHandle",
    "MediaInfo",
    "Pipeline",
    "Timeline",
    "Keyframes",
    "Rate",
    "RunError",
    "Size",
    "Stream",
    "Time",
    "ValidationError",
    "VerificationError",
    "VerifyReport",
    "assert_output",
    "verify_output",
    "capabilities",
    "check_inputs",
    "clip",
    "decompile",
    "decompile_ir",
    "extract_frames",
    "from_cli",
    "from_dsl",
    "from_file",
    "from_ir",
    "from_json",
    "load_dsl",
    "parse_dsl",
    "probe_info",
    "probe_media",
    "remux",
    "render_ascii",
    "render_dot",
    "render_mermaid",
    "thumbnail",
    "to_dsl",
    "transcode",
]
__version__ = "0.5.2"
