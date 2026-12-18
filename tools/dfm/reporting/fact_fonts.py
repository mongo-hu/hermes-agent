"""Offline static font subsets for one complete public report document."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

from ..errors import DFMError

FONT_DIR = Path(__file__).with_name("assets") / "report" / "fonts"
SYMBOLS = "".join(map(chr, range(32, 127))) + "\u00a0°±≤≥–—×−÷－～℃≠≈∈∞→←↔✓·…“”‘’（）【】《》：；，。？！、αβγΔμθπρσΦφØ"
_CMAP_MEM_CACHE: dict[str, frozenset[int]] = {}
_SUBSET_MEM_CACHE: dict[str, tuple[str, dict, frozenset[int]]] = {}


def _cache_dir() -> Path | None:
    if os.environ.get("HERMES_DFM_FONT_CACHE_DISABLE") == "1":
        return None
    override = os.environ.get("HERMES_DFM_FONT_CACHE_DIR")
    root = Path(override) if override else Path(tempfile.gettempdir()) / "hermes-dfm-font-cache-v1"
    try:
        root.mkdir(parents=True, exist_ok=True)
        return root
    except OSError:
        return None


def _text(value: object):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key not in ("data_uri", "data_uri_dark", "image_assets", "hover_layers"):
                yield from _text(item)
    elif isinstance(value, list):
        for item in value:
            yield from _text(item)


def _atomic_write_json(path: Path, payload: dict) -> None:
    tmp = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _load_or_subset_font(item: dict, raw: bytes, requested: set[int], cache_root: Path | None) -> tuple[str, dict, frozenset[int]]:
    from fontTools import subset
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.woff2 import WOFF2FlavorData

    src_sha = item["sha256"]
    # Step 1: resolve full source cmap (cached by verified source SHA-256).
    src_cmap = _CMAP_MEM_CACHE.get(src_sha)
    if src_cmap is None and cache_root is not None:
        cmap_file = cache_root / f"cmap-{src_sha}.json"
        if cmap_file.is_file():
            try:
                parsed = json.loads(cmap_file.read_text(encoding="utf-8"))
                if parsed.get("sha256") == src_sha and parsed.get("weight") == item["weight"]:
                    src_cmap = frozenset(parsed["cmap"])
                    _CMAP_MEM_CACHE[src_sha] = src_cmap
            except (OSError, ValueError, KeyError, TypeError):
                src_cmap = None

    font = None
    if src_cmap is None:
        font = TTFont(BytesIO(raw), recalcTimestamp=False)
        if "fvar" in font or font["OS/2"].usWeightClass != item["weight"]:
            raise ValueError("Invalid static font weight")
        src_cmap = frozenset(font.getBestCmap())
        _CMAP_MEM_CACHE[src_sha] = src_cmap
        if cache_root is not None:
            _atomic_write_json(
                cache_root / f"cmap-{src_sha}.json",
                {"sha256": src_sha, "weight": item["weight"], "cmap": sorted(src_cmap)},
            )

    target_unicodes = sorted(requested & src_cmap)
    subset_key = hashlib.sha256(
        (f"{src_sha}:{item['family']}:{item['weight']}:" + ",".join(map(str, target_unicodes))).encode("ascii")
    ).hexdigest()

    cached = _SUBSET_MEM_CACHE.get(subset_key)
    if cached is not None:
        return cached

    if cache_root is not None:
        meta_path = cache_root / f"subset-{subset_key}.json"
        woff_path = cache_root / f"subset-{subset_key}.woff2"
        if meta_path.is_file() and woff_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                data = woff_path.read_bytes()
                if (
                    meta.get("source_sha256") == src_sha
                    and meta.get("bytes") == len(data)
                    and hashlib.sha256(data).hexdigest() == meta.get("sha256")
                ):
                    encoded = base64.b64encode(data).decode("ascii")
                    css_rule = f'@font-face{{font-family:"{item["family"]}";font-style:normal;font-weight:{item["weight"]};font-display:block;src:url(data:font/woff2;base64,{encoded}) format("woff2")}}'
                    record = {
                        "file": item["file"], "family": item["family"], "weight": item["weight"],
                        "bytes": meta["bytes"], "sha256": meta["sha256"],
                        "glyphs": meta["glyphs"], "characters": meta["characters"], "variable_tables": [],
                    }
                    covered = frozenset(meta["covered"])
                    result = (css_rule, record, covered)
                    _SUBSET_MEM_CACHE[subset_key] = result
                    return result
            except (OSError, ValueError, KeyError, TypeError):
                pass

    if font is None:
        font = TTFont(BytesIO(raw), recalcTimestamp=False)
        if "fvar" in font or font["OS/2"].usWeightClass != item["weight"]:
            raise ValueError("Invalid static font weight")
    options = subset.Options()
    options.layout_features = ["*"]
    options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14, 16, 17]
    options.name_legacy = True
    options.name_languages = ["*"]
    sub = subset.Subsetter(options=options)
    sub.populate(unicodes=target_unicodes)
    sub.subset(font)
    covered = frozenset(font.getBestCmap())
    font.flavor = "woff2"
    font.flavorData = WOFF2FlavorData()
    buffer = BytesIO()
    font.save(buffer)
    data = buffer.getvalue()
    data_sha = hashlib.sha256(data).hexdigest()
    encoded = base64.b64encode(data).decode("ascii")
    css_rule = f'@font-face{{font-family:"{item["family"]}";font-style:normal;font-weight:{item["weight"]};font-display:block;src:url(data:font/woff2;base64,{encoded}) format("woff2")}}'
    record = {
        "file": item["file"], "family": item["family"], "weight": item["weight"], "bytes": len(data),
        "sha256": data_sha, "glyphs": font["maxp"].numGlyphs,
        "characters": len(covered), "variable_tables": [],
    }
    if cache_root is not None:
        woff_tmp = cache_root / f"subset-{subset_key}.{uuid4().hex}.tmp"
        try:
            woff_tmp.write_bytes(data)
            woff_tmp.replace(cache_root / f"subset-{subset_key}.woff2")
            _atomic_write_json(
                cache_root / f"subset-{subset_key}.json",
                {
                    "source_sha256": src_sha, "bytes": len(data), "sha256": data_sha,
                    "glyphs": record["glyphs"], "characters": record["characters"],
                    "covered": sorted(covered),
                },
            )
        except OSError:
            try:
                woff_tmp.unlink(missing_ok=True)
            except OSError:
                pass
    result = (css_rule, record, covered)
    _SUBSET_MEM_CACHE[subset_key] = result
    return result


def build_font_css(document: dict, labels: str = "") -> tuple[str, dict]:
    """Verify sources, then subset actual public text plus the official 3500.

    Deterministic static WOFF2 subsets are cached locally by verified source
    SHA-256 and exact requested codepoint set. Every call still verifies source
    fonts, charset and license SHA-256 hashes before reading or writing cache.
    """
    try:
        manifest = json.loads((FONT_DIR / "manifest.json").read_text(encoding="utf-8"))
        common = (FONT_DIR / manifest["charset"]["file"]).read_bytes()
        if hashlib.sha256(common).hexdigest() != manifest["charset"]["sha256"]:
            raise ValueError("Invalid common character set")
        text = "".join(_text(document)) + labels + SYMBOLS + common.decode("utf-8")
        requested = set(map(ord, text)) - {9, 10, 13}
        cache_root = _cache_dir()
        verified_items = []
        for item in manifest["files"]:
            raw = (FONT_DIR / item["file"]).read_bytes()
            if hashlib.sha256(raw).hexdigest() != item["sha256"]:
                raise ValueError("Invalid controlled font source")
            verified_items.append((item, raw))
        # WOFF2 brotli compression runs in C++ and releases the GIL, so parallelizing
        # cold misses cuts font subsetting time ~3x while preserving deterministic order.
        if len(verified_items) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(verified_items))) as pool:
                results = list(pool.map(
                    lambda pair: _load_or_subset_font(pair[0], pair[1], requested, cache_root),
                    verified_items,
                ))
        else:
            results = [_load_or_subset_font(item, raw, requested, cache_root) for item, raw in verified_items]
        css, records, union = [], [], set()
        for css_rule, record, covered in results:
            css.append(css_rule)
            records.append(record)
            union.update(covered)
        licenses = {}
        for name, expected in manifest["licenses"].items():
            raw = (FONT_DIR / name).read_bytes()
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError("Invalid font license")
            licenses[name] = raw.decode("utf-8")
        return "\n".join(css), {"files": records, "common_characters": 3500, "requested_characters": len(requested),
                                "fallback_characters": "".join(map(chr, sorted(requested - union))), "licenses": licenses}
    except (ImportError, OSError, ValueError, KeyError) as exc:
        raise DFMError("report_font_unavailable", "The controlled report fonts or fontTools/WOFF2 dependencies are unavailable.") from exc
