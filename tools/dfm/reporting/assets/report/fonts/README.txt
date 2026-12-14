Controlled report font sources

These complete static WOFF2 sources are runtime inputs, not the fonts copied
into an HTML report. Noto Sans SC uses weights 400/500/700, Outfit uses
300/400/500/600 and Barlow uses 400/500/600. They contain no variable axes.

Google Fonts source commit: 83c62e30d87daa70216dab6b984d00d20d96d585
Noto Sans SC version 2.004-H2; Outfit 1.100; Barlow 1.408.
All three families use the SIL Open Font License 1.1, preserved alongside them.
Source, license and generated-file SHA-256 values are in manifest.json.

Rebuild offline using scripts/build_dfm_report_fonts.py with the verified font
source export and the verified 2013 official level-one 3500-character file.
The builder pins fontTools 4.60.1 and Brotli 1.1.0; it downloads nothing.
Complete source WOFF2 files intentionally disable glyf transformations to avoid
reconstructing all CJK outlines in Python for every report. This changes source
compression only, not glyph metrics, text coverage or static weight instances.

fact_fonts.py verifies the sources and subsets every generated report to its
actual public text, UI text, necessary symbols and those 3500 common characters.
The resulting HTML contains normally compressed WOFF2 subsets and the licenses.
Characters absent from the controlled fonts retain system fallback and are
reported in the internal rendering evidence. They are never deleted or fetched
from the network. The static source assets must not be replaced with a subset
from one acceptance sample; later reports may contain different characters.
