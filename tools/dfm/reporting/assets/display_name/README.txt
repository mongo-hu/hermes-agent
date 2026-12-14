Report-cover preflight assets

These are immutable offline MEASUREMENT resources. They are not copied in full
into the final report. The v2 renderer must subset static fonts to the actual
report text, the 3500 level-one common Chinese characters and needed symbols.

Noto Sans SC: Google Fonts commit 83c62e30d87daa70216dab6b984d00d20d96d585,
Version 2.004-H2. Full source SHA-256 is recorded in manifest.json. The complete
700-weight WOFF2 retains supported rare glyphs for real cover-name measurement.
The 400-weight subset and Barlow 400 subset are the acceptance-A body resources.
Their exact characters are in layout-characters.txt; codepoints and hashes are
recorded in manifest.json. Missing glyphs use the local system-font fallback;
the completed fallback layout is measured normally, without a network request.
OFL.txt and Barlow-OFL.txt are the original SIL Open Font Licenses.

Reproduction uses scripts/build_dfm_cover_font.py with isolated fontTools 4.60.1
and brotli 1.1.0, the pinned original Noto variable source and Barlow Regular TTF.
Pass --body-charset pointing to layout-characters.txt and --barlow-source to the
pinned Barlow TTF. The source URLs/hashes are recorded; the build script performs
no network access or shared-environment installation.

The cover name is measured with Noto Sans SC 700 at 48px / at most 6 lines, then
36px / at most 8 lines, at 501.28px content width and 1.18 line height. The full
cover column, including actual visible metadata, must fit before a Plan is saved.
BudouX supplies semantic word boundaries. The measurement worker blocks network
requests and loads only these packaged fonts. New analysis uses a neutral default
display name when omitted; explicit invalid or overlong input is not replaced.

The controlled browser is Playwright Chromium, not desktop Electron. It uses
Playwright's installed browser cache (or PLAYWRIGHT_BROWSERS_PATH) in headless
mode. The total process budget is 8 seconds. Browser/package unavailable,
launch failure or timeout uses a deterministic conservative limit: at most 60
visible characters at 48px, otherwise at most 100 at 36px. Longer names ask for
a display-name change. The decision method, fallback reason and timing are
fixed in report_metadata.display_name.preflight; reopening a Plan never launches
a browser to measure again. Invalid or changed packaged assets remain errors.
The measurement subprocess and its browser descendants belong to a private
Windows Job (or POSIX process group) and are cleaned up without killing any
other browser. Final report/PDF layout is measured again with its actual fonts.

report_number in a Plan's cover_fields is only a width reservation. Report input
creation allocates the real public identity; never render this placeholder.
