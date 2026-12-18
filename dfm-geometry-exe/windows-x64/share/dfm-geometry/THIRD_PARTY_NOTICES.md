# Third-Party Notices

This project incorporates components from the projects listed below.

---

## Open CASCADE Technology (OCCT 7.9.3)

- **License**: LGPL-2.1-or-later with OCCT LGPL exception
- **Copyright**: Open CASCADE S.A.S.
- **Source**: <https://dev.opencascade.org/>
- **Source revision used by the locked vcpkg baseline**:
  `5bd1466f08e98422f72901d1fb36d308854e0367`
- **License text**: [licenses/LGPL-2.1-or-later.txt](licenses/LGPL-2.1-or-later.txt),
  [licenses/OCCT_LGPL_EXCEPTION.txt](licenses/OCCT_LGPL_EXCEPTION.txt)

## Algorithm references

Feature recognition and wall analysis use OCCT topology, triangulation and
bounding volume hierarchies. The project implements feature validation,
ray queries and the shrinking-sphere thickness calculation.

The DFM metric implementations are clean-room C++ ports whose algorithmic
provenance was reviewed against the project references `draft_analyzer.py`,
`ray_thickness_analyzer.py`, `sphere_thickness_analyzer.py`,
`undercut_analyzer.py`, and `sharp_corners.py`. These filenames identify the
reviewed upstream reference material. The worker runs the measurements in
native C++ without a Python or PythonOCC runtime.

## nlohmann/json

- **License**: MIT
- **Copyright**: Niels Lohmann
- **Source**: <https://github.com/nlohmann/json>

## Catch2

- **License**: BSL-1.0
- **Source**: <https://github.com/catchorg/Catch2>

## Three.js (Web viewer, 0.183.1)

- **License**: MIT
- **Copyright**: 2010-2026 three.js authors
- **Source**: <https://github.com/mrdoob/three.js>
- **License text**: [licenses/Three.js-MIT.txt](licenses/Three.js-MIT.txt)

The Web viewer resolves Three.js through the version pinned in
`web/package-lock.json`; its generated `node_modules/` directory is not committed.
