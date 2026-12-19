"""Structured companions to the validators' existing human-readable messages."""

from __future__ import annotations

from typing import Any


def diagnostic(
    code: str,
    stage: str,
    location: str,
    message: str,
    hint: str,
    actual: Any = None,
    expected: Any = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "stage": stage,
        "location": location,
        "message": message,
        "hint": hint,
        "actual": actual,
        "expected": expected,
    }


def schema_errors(messages: list[str]) -> list[dict]:
    return [
        diagnostic(
            "invalid_ir",
            "schema",
            message.partition(": ")[0],
            message,
            "Check the referenced field or graph link against the pipeline IR schema.",
        )
        for message in messages
    ]


def surface_errors(messages: list[str], missing: dict[int, tuple[str, str, str]]) -> list[dict]:
    result = []
    for index, message in enumerate(messages):
        if index in missing:
            location, kind, name = missing[index]
            result.append(
                diagnostic(
                    f"unknown_{kind}",
                    "surface",
                    location,
                    message,
                    f"Choose an available {kind} from intercut caps --kind {kind} --json.",
                    name,
                    f"installed {kind}",
                )
            )
        else:
            location, sep, _ = message.partition(": ")
            result.append(
                diagnostic(
                    "invalid_option",
                    "surface",
                    location if sep else "argv",
                    message,
                    "Check the option name and value against the installed FFmpeg build.",
                )
            )
    return result


# These identifiers come from the native av_probe protocol, independent of libav's wording.
_PREFLIGHT = {
    "format": "Choose an available muxer from intercut caps --kind muxer --json.",
    "codec": "Choose an available encoder from intercut caps --kind encoder --json.",
    "container": "Choose a container that supports this codec or change the output codec.",
    "pix_fmt": "Check the selected encoder's supported pixel formats.",
    "filter": "Check filter availability, pad types and arguments in the filter graph.",
}


def preflight_error(component: str, message: str) -> dict:
    return diagnostic(
        f"preflight_{component}" if component in _PREFLIGHT else "preflight_failed",
        "preflight",
        component,
        message,
        _PREFLIGHT.get(component, "Run intercut doctor --json and inspect the libav error."),
    )
