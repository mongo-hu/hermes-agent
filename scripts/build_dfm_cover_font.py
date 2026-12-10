"""Reproduce the licensed full-glyph static font used only for cover preflight.

Run with isolated fontTools 4.60.1 / brotli 1.1.0 build dependencies. The
upstream source is intentionally not downloaded or installed by this script.
The resulting WOFF2 is a measurement source, never a complete embedded report
font: final report generation subsets static fonts to its actual characters.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


SOURCE_SHA256 = "a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da"
SOURCE_URL = "https://raw.githubusercontent.com/google/fonts/83c62e30d87daa70216dab6b984d00d20d96d585/ofl/notosanssc/NotoSansSC%5Bwght%5D.ttf"


def build(source: Path, output: Path, body_charset: Path | None = None, barlow_source: Path | None = None) -> None:
    import fontTools
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import instantiateVariableFont
    from fontTools import subset

    if fontTools.__version__ != "4.60.1":
        raise ValueError("The reproducible cover font build requires fontTools 4.60.1.")
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_SHA256:
        raise ValueError("The cover font source does not match the approved upstream release.")
    output.mkdir(parents=True, exist_ok=True)
    font = TTFont(source, recalcTimestamp=False)
    instantiateVariableFont(font, {"wght": 700}, inplace=True, optimize=True, updateFontNames=True)
    assert not {"fvar", "gvar", "avar", "HVAR", "VVAR", "MVAR", "cvar"}.intersection(font.keys())
    font.flavor = "woff2"
    target = output / "noto-sans-sc-700.woff2"
    font.save(target)
    # A compact cmap allows runtime missing-glyph validation without fontTools.
    ranges: list[list[int]] = []
    for codepoint in sorted(font.getBestCmap()):
        if ranges and codepoint == ranges[-1][1] + 1:
            ranges[-1][1] = codepoint
        else:
            ranges.append([codepoint, codepoint])
    manifest = {
        "family": "Noto Sans SC", "weight": 700,
        "source_url": SOURCE_URL, "source_sha256": SOURCE_SHA256,
        "source_version": font["name"].getDebugName(5),
        "fonttools_version": fontTools.__version__,
        "filename": target.name, "bytes": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "codepoint_ranges": ranges,
        "purpose": "Controlled cover preflight source; subset before embedding in a final report.",
    }
    if body_charset is not None and barlow_source is not None:
        targets = set(map(ord, body_charset.read_text(encoding="utf-8"))) - {9, 10, 13}
        if hashlib.sha256(barlow_source.read_bytes()).hexdigest() != "95aa02c7c43096e0dd44d787ba6216864a67157e402adab59b35572e0c1577ea":
            raise ValueError("The Barlow source does not match the approved release.")
        manifest["auxiliary_fonts"] = []
        for source_path, filename in ((source, "noto-sans-sc-400.woff2"), (barlow_source, "barlow-400.woff2")):
            body = TTFont(source_path, recalcTimestamp=False)
            if "fvar" in body:
                instantiateVariableFont(body, {"wght": 400}, inplace=True, optimize=True, updateFontNames=True)
            options = subset.Options()
            options.layout_features = ["*"]
            options.name_IDs = [0, 1, 2, 3, 4, 5, 6, 13, 14, 16, 17]
            options.name_legacy = True
            options.name_languages = ["*"]
            sub = subset.Subsetter(options=options)
            sub.populate(unicodes=sorted(targets & set(body.getBestCmap())))
            sub.subset(body)
            body.flavor = "woff2"
            body.save(output / filename)
            manifest["auxiliary_fonts"].append({
                "filename": filename, "weight": 400,
                "sha256": hashlib.sha256((output / filename).read_bytes()).hexdigest(),
                "bytes": (output / filename).stat().st_size,
                "source_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest(),
                "codepoints": sorted(body.getBestCmap()),
            })
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--body-charset", type=Path)
    parser.add_argument("--barlow-source", type=Path)
    args = parser.parse_args()
    build(args.source, args.output, args.body_charset, args.barlow_source)
