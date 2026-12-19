"""Scalar animation shared by graph construction, inspection and edits."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import isfinite


@dataclass(frozen=True)
class Keyframes:
    """Local seconds and scalar values. Cubic controls are normalized ordinates."""

    points: tuple[tuple[Fraction, float], ...]
    easing: str = "linear"
    controls: tuple[float, float] = (0, 1)

    def __post_init__(self):
        points = tuple((Fraction(str(getattr(t, "seconds", t))), float(v)) for t, v in self.points)
        if not points or any(t < 0 or not isfinite(v) for t, v in points):
            raise ValueError("Expected finite values at nonnegative times")
        if any(float(a[0]) >= float(b[0]) for a, b in zip(points, points[1:])):
            raise ValueError("Key times must increase strictly")
        if self.easing not in ("hold", "linear", "ease_in", "ease_out", "ease_in_out", "cubic"):
            raise ValueError("Unknown keyframe easing")
        controls = tuple(map(float, self.controls))
        if len(controls) != 2 or not all(0 <= x <= 1 for x in controls):
            raise ValueError("Cubic controls require two values between 0 and 1")
        object.__setattr__(self, "points", points)
        object.__setattr__(self, "controls", controls)

    def coefficients(self):
        # Horner coefficients for the same normalized cubic in Python and FFmpeg.
        if self.easing == "cubic":
            a, b = self.controls
            return 1 - 3 * b + 3 * a, 3 * b - 6 * a, 3 * a
        return {
            "linear": (0, 0, 1),
            "hold": (0, 0, 0),
            "ease_in": (0, 1, 0),
            "ease_out": (0, -1, 2),
            "ease_in_out": (-2, 3, 0),
        }[self.easing]

    def at(self, seconds):
        t = Fraction(str(seconds))
        if t <= self.points[0][0]:
            return self.points[0][1]
        a, b, c = self.coefficients()
        for (start, y), (end, z) in zip(self.points, self.points[1:]):
            if t < end:
                u = float((t - start) / (end - start))
                return y + (z - y) * ((a * u + b) * u + c) * u
        return self.points[-1][1]

    def expression(self, clock):
        a, b, c = self.coefficients()
        result = str(self.points[-1][1])
        for (start, y), (end, z) in reversed(list(zip(self.points, self.points[1:]))):
            u = f"(({clock}-{float(start)})/{float(end - start)})"
            value = f"{y}+({z - y})*((({a})*{u}+({b}))*{u}+({c}))*{u}"
            result = f"if(lt({clock},{float(end)}),{value},{result})"
        start, y = self.points[0]
        return f"if(lt({clock},{float(start)}),{y},{result})"

    def spec(self):
        return {
            "points": [[str(t), v] for t, v in self.points],
            "easing": self.easing,
            "controls": list(self.controls),
        }


def bind(node, prop, curve):
    """Record editable keys alongside executable filter options."""
    if node["filter"] == "overlay" and prop in ("x", "y"):
        option, expr = prop, curve.expression("t")
    elif node["filter"] == "geq" and prop == "opacity":
        if any(not 0 <= v <= 1 for _, v in curve.points):
            raise ValueError("Opacity must be between 0 and 1")
        option, expr = "a", "alpha(X,Y)*(" + curve.expression("T") + ")"
    else:
        raise ValueError(f"Cannot animate {node['filter']}.{prop}")
    node.setdefault("keyframes", {})[prop] = curve.spec()
    node.setdefault("options", {})[option] = expr


def edited(ir, target, at, value):
    """Apply one validated key to a private IR copy."""
    node_id, prop = target.rsplit(".", 1)
    matches = [n for g in ir.get("graphs", []) for n in g["nodes"] if n["id"] == node_id]
    if len(matches) != 1 or prop not in matches[0].get("keyframes", {}):
        raise ValueError("Expected one existing animated node.property")
    node = matches[0]
    spec = node["keyframes"][prop]
    points = dict(Keyframes(**spec).points)
    from ffmpeg_sdk.timeline import _time

    points[_time(at)] = float(value)
    bind(node, prop, Keyframes(**{**spec, "points": sorted(points.items())}))
    return ir
