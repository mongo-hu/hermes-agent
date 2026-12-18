"""Validate and freeze a report-only cover name before creating an analysis.

The preferred decision uses bundled static fonts and system fallback in Chromium.
A bounded browser failure uses the approved conservative 60/100-character limit.
No model input identity, engineering fact or existing plan is mutated here.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Mapping
import unicodedata

from ..errors import DFMError
from .bounded_process import run_bounded as _run_worker
from .report_text_audit import scan_visible_text


LAYOUT_VERSION = "dfm.report-cover/v1"
PREFLIGHT_VERSION = "dfm.report-cover-preflight/v1"
PREFLIGHT_BUDGET_SECONDS = 8.0
ASSET_DIR = Path(__file__).with_name("assets") / "display_name"
_FONT_NAME = "noto-sans-sc-700.woff2"
_FONT_SHA256 = "e05b7a6efbe996c96bd6488d99b586f1fb5bcb237caba867a3b6457566d95584"
_MANIFEST_SHA256 = "f23c520820de329091789037bd52b922092e1c2edde27255758363a4c36584ed"
_AUXILIARY_FONTS = {
    "noto-sans-sc-400.woff2": "aa9b8f74a68a060f6530b1671419fb12895f7a0c0e01324fc09095a9d878c389",
    "barlow-400.woff2": "ef1bcb6e89be949d1692dad5ae7b1dc3229ad8bc7591d5b807c893569d10efef",
}
_DEFAULT_NAME = "零件分析"
_DEFAULT_FIELDS = {
    "subtitle": "注塑件可制造性检查",
    "process": "注塑",
    "analysis_date": "2000-01-01",
    "ruleset": "规则集",
    # Width reservation only. The actual random public identity belongs to the
    # first report input, not to this cover validation or an internal run ID.
    "report_number": "DFM-" + "W" * 24,
}


def _error(code: str, message: str, **details: Any) -> DFMError:
    return DFMError(code, message, {
        "field": "report_display_name", "next_action": "plan", **details,
    })


def _normalise_name(raw: Any) -> str:
    if raw is None:
        return _DEFAULT_NAME
    if not isinstance(raw, str) or not raw.strip():
        raise _error("report_display_name_invalid", "请输入用于报告的零件名称；名称不能为空。")
    # Tabs/newlines are plain-text word spacing, not page-layout directives.
    if any(unicodedata.category(char) in {"Cc", "Cs", "Cf"}
           and char not in "\t\r\n" for char in raw):
        raise _error("report_display_name_invalid", "报告显示名含不可显示的控制字符，请调整后重新创建分析。")
    name = " ".join(raw.split())
    forbidden = (re.match(r"^(?:[a-zA-Z]:[\\/]|\\\\|file://|/)", name)
                 or re.search(r"\.(?:step|stp|stpz|x_t|x_b|iges|igs|stl|obj)$", name, re.I))
    if forbidden:
        raise _error("report_display_name_invalid",
                     f"报告显示名包含路径或文件名标记“{forbidden.group()}”，请只写零件名称。")
    # An input resource bound, distinct from the approved conservative layout
    # limits used only when the browser cannot measure a name.
    if len(name.encode("utf-8")) > 32768:
        raise _error("report_display_name_too_long", "报告显示名超出可处理长度，请缩短后重新创建分析。")
    return name


def _fields(raw: Mapping[str, Any] | None) -> dict[str, str]:
    if raw is not None and (not isinstance(raw, Mapping) or set(raw) - set(_DEFAULT_FIELDS)):
        raise _error("report_display_name_invalid", "封面字段结构无效。")
    result = {**_DEFAULT_FIELDS, **(dict(raw) if raw else {})}
    for value in result.values():
        if (not isinstance(value, str) or not value.strip() or len(value.encode("utf-8")) > 8192
                or any(unicodedata.category(char) in {"Cc", "Cs", "Cf"} for char in value)):
            raise _error("report_display_name_invalid", "封面字段必须是有效的纯文本。")
    return result


@lru_cache(maxsize=1)
def _font_manifest() -> dict[str, Any]:
    try:
        manifest_bytes = (ASSET_DIR / "manifest.json").read_bytes().replace(b"\r\n", b"\n")
        if hashlib.sha256(manifest_bytes).hexdigest() != _MANIFEST_SHA256:
            raise ValueError("Font manifest identity mismatch")
        manifest = json.loads(manifest_bytes)
        font = (ASSET_DIR / _FONT_NAME).read_bytes()
        if (manifest["sha256"] != _FONT_SHA256
                or hashlib.sha256(font).hexdigest() != _FONT_SHA256
                or manifest["weight"] != 700):
            raise ValueError("Font identity mismatch")
        auxiliary = {entry["filename"]: entry for entry in manifest["auxiliary_fonts"]}
        for filename, digest in _AUXILIARY_FONTS.items():
            if auxiliary[filename]["sha256"] != digest or hashlib.sha256((ASSET_DIR / filename).read_bytes()).hexdigest() != digest:
                raise ValueError("Auxiliary font identity mismatch")
        return manifest
    except (OSError, ValueError, KeyError) as exc:
        raise _error("report_display_name_unavailable", "报告封面受控字体缺失或损坏，暂不能创建新版分析。") from exc


def _font_fallback(text: str, fields: Mapping[str, str]) -> dict[str, Any]:
    ranges = _font_manifest()["codepoint_ranges"]
    missing = sorted({char for char in text if not any(start <= ord(char) <= end for start, end in ranges)})
    field_codepoints = set().union(*(set(font["codepoints"]) for font in _font_manifest()["auxiliary_fonts"]))
    field_missing = sorted({char for value in fields.values() for char in value if ord(char) not in field_codepoints})
    return {"name_characters": missing, "field_characters": field_missing,
            "system_families": [], "coverage_status": "not_measured" if missing or field_missing else "not_required",
            # A platform font name alone cannot prove that its fallback glyph is
            # not .notdef. Preserve this limitation instead of claiming coverage.
            "possible_missing_characters": sorted(set(missing + field_missing))}


def _conservative_layout(name: str) -> dict[str, Any]:
    # Count every Unicode code point, including Latin and combining marks. This
    # intentionally avoids optimistic width weights when fonts cannot be measured.
    units = len(name)
    size, per_line, limit = (48, 10, 60) if units <= 60 else (36, 12.5, 100)
    if units > limit:
        raise _error("report_display_name_too_long",
                     "暂不能实测封面；名称超过保守上限100字。请调整报告显示名后重新创建分析；名称不会截断，封面不会续页。",
                     method="conservative", maximum_characters=100)
    lines = math.ceil(units / per_line)
    return {"font_size": size, "line_count": lines, "title_margin_top": 8,
            "title_height": size * 1.18 * lines, "conservative_units": units, "limit": limit}


def _preflight(reason: str | None, started: float, fallback: dict[str, Any]) -> dict[str, Any]:
    return {"contract_version": PREFLIGHT_VERSION, "method": "conservative" if reason else "chromium",
            "reasons": [reason] if reason else [], "budget_ms": int(PREFLIGHT_BUDGET_SECONDS * 1000),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
            "estimated": bool(reason), "font_fallback": fallback}



@lru_cache(maxsize=64)
def _measure(name: str, fields_json: str) -> dict[str, Any]:
    started = time.perf_counter()
    fields = json.loads(fields_json)
    fallback = _font_fallback(name, fields)
    payload = {"text": name, "cover_fields": fields, "fallback_characters": fallback["possible_missing_characters"]}
    reason = None
    cleanup = None
    result: dict[str, Any] = {}
    try:
        # Segmentation, imports, browser startup and layout all run inside this
        # one deadline. Inherit this process's validated dependency search path,
        # including isolated test targets, without installing into shared envs.
        remaining = max(0.001, PREFLIGHT_BUDGET_SECONDS - (time.perf_counter() - started))
        completed = _run_worker(
            [sys.executable, str(Path(__file__).with_name("display_name_layout.py"))],
            input=json.dumps(payload, ensure_ascii=False), capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=remaining,
            env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if completed.returncode:
            reason = "measurement_process_failed"
        else:
            result = json.loads(completed.stdout)
            if not isinstance(result, dict):
                reason = "measurement_result_invalid"
                result = {}
            elif result.get("error"):
                known = {"chromium_missing", "chromium_launch_failed", "chromium_timeout",
                         "layout_failed", "word_break_unavailable", "word_break_failed"}
                reason = result["error"] if result["error"] in known else "measurement_process_failed"
            elif type(result.get("valid")) is not bool:
                reason = "measurement_result_invalid"
    except subprocess.TimeoutExpired as exc:
        reason = "measurement_timeout"
        cleanup = getattr(exc, "cleanup", None)
    except OSError:
        reason = "measurement_process_unavailable"
    except (ValueError, TypeError):
        reason = "measurement_result_invalid"
    if reason is None and result.get("valid") is False:
        raise _error("report_display_name_too_long",
                     "名称超出封面可用高度。请调整报告显示名后重新创建分析；名称不会截断，封面不会续页。",
                     font_sizes=[48, 36], maximum_lines=[6, 8])
    if reason is None:
        tokens = result.get("tokens")
        version = result.get("word_break_version")
        if (not isinstance(tokens, list) or not tokens or not all(isinstance(token, str) and token for token in tokens)
                or "".join(tokens) != name or not isinstance(version, str) or not version.startswith("budoux/")):
            reason = "measurement_result_invalid"
        else:
            families = result.get("system_families", [])
            if isinstance(families, list) and all(isinstance(value, str) for value in families):
                fallback["system_families"] = families
            if fallback["possible_missing_characters"]:
                fallback["coverage_status"] = "system_fonts_observed_coverage_unverified" if families else "system_coverage_unverified"
    if reason:
        result = _conservative_layout(name)
        tokens, version = [name], "conservative/v1"
    preflight = _preflight(reason, started, fallback)
    if cleanup is not None:
        preflight["cleanup"] = cleanup
    if reason:
        preflight.update({key: result[key] for key in ("conservative_units", "limit")})
    else:
        preflight["worker_timings_ms"] = result.get("timings_ms", {})
    frozen = {
        "layout_version": LAYOUT_VERSION, "text": name, "tokens": tokens,
        "font_sha256": _FONT_SHA256, "word_break_version": version,
        "cover_fields": fields, "preflight": preflight,
    }
    try:
        frozen.update({key: result[key] for key in ("font_size", "line_count", "title_margin_top", "title_height")})
        validate_frozen_display_name(frozen)
    except (KeyError, DFMError):
        # Malformed browser output is an environment failure, not a new user
        # requirement. The deterministic fallback remains independently valid.
        estimate = _conservative_layout(name)
        frozen.update({key: estimate[key] for key in ("font_size", "line_count", "title_margin_top", "title_height")})
        frozen.update(tokens=[name], word_break_version="conservative/v1",
                      preflight={**_preflight("measurement_result_invalid", started, fallback),
                                 "conservative_units": estimate["conservative_units"], "limit": estimate["limit"]})
        validate_frozen_display_name(frozen)
    return frozen


def validate_report_display_name(
    raw_name: Any = None, *, cover_fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Freeze real layout or a recorded bounded estimate before saving a Plan.

    ``cover_fields`` contains optional subtitle, process, analysis_date,
    ruleset and report_number strings. Omitted report_number reserves the
    width of the public format; it is not an allocated report identity.
    """
    name = _normalise_name(raw_name)
    # Only the new, user-supplied title is subject to this preflight. Frozen
    # plans and the renderer's public label exemptions keep their own contracts.
    findings = scan_visible_text(name)
    if findings:
        fragment = findings[0]["match"]
        raise _error("report_display_name_invalid",
                     f"报告显示名中不能包含“{fragment}”，请只写零件名称。")
    fields = _fields(cover_fields)
    # Layout and parsed-manifest caches must not turn a later resource deletion
    # or corruption into an accepted environment fallback, even for one name.
    _font_manifest.cache_clear()
    _font_manifest()
    measured = deepcopy(_measure(name, json.dumps(fields, ensure_ascii=False, sort_keys=True)))
    if measured["preflight"]["estimated"]:
        # A temporary environment failure must not poison later independent
        # analyses after the browser is restored. Saved Plans remain unchanged.
        _measure.cache_clear()
    return measured


def validate_frozen_display_name(payload: Any) -> None:
    """Validate saved data without rerunning a browser or changing old plans.

    Call only when executing a report format that requires a measured name;
    generic Plan deserialization must preserve unknown future nested data.
    """
    try:
        if not isinstance(payload, dict) or payload.get("layout_version") != LAYOUT_VERSION:
            raise ValueError("Unsupported cover layout")
        text = payload["text"]
        if text != _normalise_name(text):
            raise ValueError("Name is not canonical")
        tokens = payload["tokens"]
        if (not isinstance(tokens, list) or not tokens or not all(isinstance(token, str) and token for token in tokens)
                or "".join(tokens) != text or payload.get("font_sha256") != _FONT_SHA256):
            raise ValueError("Name tokens or font differ")
        size, lines = payload["font_size"], payload["line_count"]
        if (type(size) is not int or size not in (48, 36) or type(lines) is not int
                or not 1 <= lines <= (6 if size == 48 else 8)):
            raise ValueError("Invalid cover size or lines")
        top, height = payload["title_margin_top"], payload["title_height"]
        if (isinstance(top, bool) or not isinstance(top, (float, int)) or not math.isfinite(top) or not 8 <= top <= 68
                or isinstance(height, bool) or not isinstance(height, (float, int)) or not math.isfinite(height)
                or abs(height - size * 1.18 * lines) > 1):
            raise ValueError("Invalid cover measured bounds")
        preflight = payload.get("preflight")
        version = payload.get("word_break_version")
        if not isinstance(version, str) or not (version.startswith("budoux/") or
                (isinstance(preflight, dict) and preflight.get("method") == "conservative" and version == "conservative/v1")):
            raise ValueError("Missing word-boundary provenance")
        if payload["cover_fields"] != _fields(payload["cover_fields"]):
            raise ValueError("Incomplete cover fields")
        if preflight is not None:
            if (not isinstance(preflight, dict) or preflight.get("contract_version") != PREFLIGHT_VERSION
                    or preflight.get("method") not in ("chromium", "conservative")
                    or type(preflight.get("estimated")) is not bool
                    or preflight["estimated"] != (preflight["method"] == "conservative")
                    or not isinstance(preflight.get("reasons"), list)
                    or not all(isinstance(reason, str) and reason for reason in preflight["reasons"])
                    or bool(preflight["reasons"]) != preflight["estimated"]):
                raise ValueError("Invalid preflight provenance")
            for key in ("budget_ms", "elapsed_ms"):
                value = preflight.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                    raise ValueError("Invalid preflight timing")
            fallback = preflight.get("font_fallback")
            if not isinstance(fallback, dict):
                raise ValueError("Missing font fallback provenance")
            for key in ("name_characters", "field_characters", "possible_missing_characters", "system_families"):
                if not isinstance(fallback.get(key), list) or not all(isinstance(item, str) and item for item in fallback[key]):
                    raise ValueError("Invalid font fallback provenance")
            if fallback.get("coverage_status") not in ("not_required", "not_measured", "system_coverage_unverified", "system_fonts_observed_coverage_unverified"):
                raise ValueError("Invalid font coverage status")
            if preflight["estimated"]:
                expected = _conservative_layout(text)
                if any(payload[key] != expected[key] for key in ("font_size", "line_count", "title_margin_top", "title_height")) or any(preflight.get(key) != expected[key] for key in ("conservative_units", "limit")):
                    raise ValueError("Invalid conservative estimate")
    except (KeyError, ValueError, TypeError, DFMError) as exc:
        raise _error("report_display_name_invalid", "分析计划中的报告显示名或布局依据无效。") from exc
