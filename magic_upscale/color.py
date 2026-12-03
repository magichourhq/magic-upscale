"""Explicit 8-bit SDR matrix/range conversion shared by inference and playback.

PyAV 16 can skip sws_setColorspaceDetails when both matrix and range arguments
are equal. The RGB side therefore uses a different, mathematically irrelevant
matrix argument so the declared YUV coefficients/range are actually applied.
See https://github.com/PyAV-Org/PyAV/issues/2149.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import av
import numpy as np
from av.video.reformatter import ColorRange, Colorspace, VideoReformatter


class ColorError(ValueError):
    """A declared matrix/range is outside this build's supported SDR path."""


@dataclass(frozen=True)
class ColorSpec:
    declared: dict[str, int]
    matrix_code: int
    range_code: int
    matrix: Colorspace
    assumptions: tuple[str, ...]

    @property
    def output_tags(self) -> dict[str, int]:
        return {**self.declared, "colorspace": self.matrix_code, "color_range": self.range_code}

    @property
    def range(self) -> ColorRange:
        return ColorRange.JPEG if self.range_code == 2 else ColorRange.MPEG

    @property
    def rgb_side_matrix(self) -> Colorspace:
        # RGB has no YUV luma/chroma matrix. Making this argument different
        # forces PyAV16 to configure swscale even for full→full range.
        return Colorspace.ITU601 if self.matrix == Colorspace.ITU709 else Colorspace.ITU709

    @property
    def signature(self) -> tuple[int, ...]:
        tags = self.output_tags
        return tuple(tags[key] for key in ("colorspace", "color_range", "color_primaries", "color_trc"))

    def receipt(self) -> dict[str, Any]:
        return {"source_declared": self.declared, "resolved_output_tags": self.output_tags,
                "matrix": "BT.709" if self.matrix == Colorspace.ITU709 else "BT.601",
                "range": "full" if self.range_code == 2 else "limited",
                "inference_rgb": "Full-range RGB uint8",
                "assumptions": list(self.assumptions),
                "unknown_metadata_policy": "Unspecified YUV matrix uses BT.601. Unspecified range uses full for RGB/gray/yuvj formats and limited for other YUV. Resolved matrix/range are explicitly tagged on output.",
                "scope": "8-bit SDR matrix/range conversion only. No HDR tone mapping, transfer-function conversion, ICC processing or gamut conversion.",
                "supported_yuv_matrix_codes": [1, 5, 6],
                "pyav16_workaround": "Use distinct matrix arguments on the RGB side so swscale applies the actual YUV matrix/range."}


def resolve_color(source: Any, fallback: Any = None) -> ColorSpec:
    defaults = {"colorspace": 2, "color_range": 0, "color_primaries": 2, "color_trc": 2}
    declared = {}
    for key, unknown in defaults.items():
        value = getattr(source, key, unknown)
        if value is None or int(value) == unknown:
            value = getattr(fallback, key, unknown) if fallback is not None else unknown
        declared[key] = int(value) if value is not None else unknown
    format_name = getattr(getattr(source, "format", None), "name", "")
    rgb_format = format_name in {"rgb24", "bgr24"}
    matrix_code, range_code = declared["colorspace"], declared["color_range"]
    assumptions = []
    if matrix_code == 2:
        matrix_code = 5
        assumptions.append("Source matrix is unspecified; assume BT.601 YUV coefficients and tag the output as BT.470BG/BT.601.")
    elif matrix_code == 0 and rgb_format:
        matrix_code = 1
        assumptions.append("Source is RGB with identity/GBR matrix; encode its full RGB samples using BT.709 YUV coefficients.")
    elif matrix_code not in {1, 5, 6}:
        raise ColorError(f"Unsupported SDR YUV matrix code {matrix_code}. This build supports BT.709 and BT.601; convert a separate, explicitly tagged SDR copy first.")
    if range_code == 0:
        range_code = 2 if rgb_format or format_name.startswith("yuvj") or format_name in {"gray", "gray8"} else 1
        assumptions.append(f"Source range is unspecified; assume {'full' if range_code == 2 else 'limited'} range for {format_name or 'YUV'} and tag the output explicitly.")
    elif range_code not in {1, 2}:
        raise ColorError(f"Unsupported color range code {range_code}; use an explicitly tagged full- or limited-range SDR copy.")
    return ColorSpec(declared, matrix_code, range_code,
                     Colorspace.ITU709 if matrix_code == 1 else Colorspace.ITU601, tuple(assumptions))


def apply_output_color(target: Any, spec: ColorSpec) -> None:
    for attribute, value in spec.output_tags.items():
        setattr(target, attribute, value)


def frame_to_rgb(frame: Any, fallback: Any = None, *, spec: ColorSpec | None = None,
                 reformatter: VideoReformatter | None = None) -> np.ndarray:
    spec = spec or resolve_color(frame, fallback)
    source_range = ColorRange.JPEG if frame.format.name in {"rgb24", "bgr24"} else spec.range
    converted = (reformatter or VideoReformatter()).reformat(
        frame, format="rgb24", src_colorspace=spec.matrix, dst_colorspace=spec.rgb_side_matrix,
        src_color_range=source_range, dst_color_range=ColorRange.JPEG,
    )
    return converted.to_ndarray()


def rgb_to_yuv420(rgb: np.ndarray, spec: ColorSpec,
                  reformatter: VideoReformatter | None = None) -> Any:
    full_rgb = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgb), format="rgb24")
    converted = (reformatter or VideoReformatter()).reformat(
        full_rgb, format="yuv420p", src_colorspace=spec.rgb_side_matrix, dst_colorspace=spec.matrix,
        src_color_range=ColorRange.JPEG, dst_color_range=spec.range,
    )
    converted.colorspace = spec.matrix_code
    converted.color_range = spec.range_code
    return converted
