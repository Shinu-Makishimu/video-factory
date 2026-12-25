# Dependency and distribution review

This inventory records installed package metadata from the Windows test environment. It is a partial audit. No project license has been selected and distribution is pending.

| Direct dependency | Observed version | Metadata declaration |
|---|---|---|
| jsonschema | 4.26.0 | MIT |
| mcp | 1.30.0 | MIT |
| Pillow | 13.0.0 | MIT-CMU |
| fonttools | 4.69.1 | MIT |
| NumPy | 2.4.6 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| opencv-python-headless | 5.1.0.95 | Apache 2.0, inspect bundled library notices |
| Hatchling, pytest, Ruff | build and test tools | MIT |

The client uses the MCP 1.x transport. The 2.x import differs, so the major version is bounded. Inspect the actual resolved wheels and their included notices for each release platform. The built application wheel contained the project modules, schemas, profile and packaging metadata only.

Before release, establish provenance and rights for inherited source including subtitle helpers. Generate a transitive dependency and license inventory, review native libraries and notices, examine the exact FFmpeg build and codecs, and review WanGP, its optional components, model terms, fonts, reference images, voices and sample media separately. Keep external binaries and private fixtures out of distribution. The metadata inventory alone does not resolve redistribution terms.
