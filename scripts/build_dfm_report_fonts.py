"""Build pinned static report font sources; never downloads or edits data.

Pass an already verified Google Fonts checkout/export and the official 2013
level-one character file. Runtime subsetting uses these complete static faces,
not the characters that happened to occur in an acceptance prototype.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

SOURCE_COMMIT = "83c62e30d87daa70216dab6b984d00d20d96d585"
SOURCES = {
    "notosanssc-NotoSansSC[wght].ttf": "a3041811a78c361b1de50f953c805e0244951c21c5bd412f7232ef0d899af0da",
    "outfit-Outfit[wght].ttf": "fc7287273e66929776e2ba54f144fe699080bec29f61bf649d70d871468aeade",
    "barlow-Barlow-Regular.ttf": "95aa02c7c43096e0dd44d787ba6216864a67157e402adab59b35572e0c1577ea",
    "barlow-Barlow-Medium.ttf": "f8906f762cb73dca441da034bc363b2d8e2e68bc10d5c05e58717646c20cc4b4",
    "barlow-Barlow-SemiBold.ttf": "86577cb32f8abe3673db53ca0f4221e6856751a4f6730c867e00f720f8bb1fc5",
}
LICENSES = {
    "notosanssc-OFL.txt": "1c05c68c34f9708415aada51f17e1b0092d2cea709bf4a94cd38114f9e73d7d9",
    "outfit-OFL.txt": "c676351bf8576b9aba743cd5eaa8c0e7ee0d51f805d720447b4df4ddb6a2e416",
    "barlow-OFL.txt": "186d750eb496a4c17a76385f82be6aea2ac1cf2de074a811d63786cf374ea73f",
}
CHARSET_SHA = "be6a1aa43b1cf5234b42c8187ca6d568c54ff5cda9c44600ce653a4b20d8dc9d"


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(source: Path, charset: Path, output: Path) -> None:
    import fontTools
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.woff2 import WOFF2FlavorData
    from fontTools.varLib.instancer import instantiateVariableFont

    if fontTools.__version__ != "4.60.1":
        raise ValueError("Build report sources with the pinned fontTools 4.60.1")
    for name, expected in {**SOURCES, **LICENSES}.items():
        if digest(source / name) != expected:
            raise ValueError(f"Untrusted font source: {name}")
    if digest(charset) != CHARSET_SHA or len(set(charset.read_text(encoding="utf-8"))) != 3500:
        raise ValueError("Expected the verified 2013 level-one 3500 characters")
    output.mkdir(parents=True, exist_ok=True)
    specs = [("Noto Sans SC", "notosanssc-NotoSansSC[wght].ttf", w, f"noto-sans-sc-{w}.woff2") for w in (400, 500, 700)]
    specs += [("Outfit", "outfit-Outfit[wght].ttf", w, f"outfit-{w}.woff2") for w in (300, 400, 500, 600)]
    specs += [("Barlow", f"barlow-Barlow-{style}.ttf", w, f"barlow-{w}.woff2") for w, style in ((400, "Regular"), (500, "Medium"), (600, "SemiBold"))]
    rows = []
    for family, source_name, weight, name in specs:
        font = TTFont(source / source_name, recalcTimestamp=False)
        if "fvar" in font:
            instantiateVariableFont(font, {"wght": weight}, inplace=True, optimize=True, updateFontNames=True)
        if "fvar" in font or font["OS/2"].usWeightClass != weight:
            raise ValueError("Font instance is not static")
        font.flavor = "woff2"
        # These are runtime source assets, not the downloaded report. Avoid the
        # expensive Python reconstruction of every full-CJK glyph on each run.
        # The per-report subset is still exported with normal WOFF2 transforms.
        font.flavorData = WOFF2FlavorData(transformedTables=[])
        font.save(output / name)
        rows.append({"family": family, "weight": weight, "file": name, "bytes": (output / name).stat().st_size,
                     "sha256": digest(output / name), "source_sha256": SOURCES[source_name],
                     "version": font["name"].getDebugName(5), "postscript_name": font["name"].getDebugName(6)})
    for name in LICENSES:
        shutil.copyfile(source / name, output / name)
    shutil.copyfile(charset, output / "level1-3500.txt")
    manifest = {"format": "dfm-report-static-fonts/v1", "source_commit": SOURCE_COMMIT,
                "fonttools": "4.60.1", "brotli": "1.1.0", "source_transformed_tables": [], "charset": {"file": "level1-3500.txt", "sha256": CHARSET_SHA},
                "licenses": LICENSES, "files": rows}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("charset", type=Path)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "tools/dfm/reporting/assets/report/fonts")
    args = parser.parse_args()
    build(args.source, args.charset, args.output)
