# README Patcher Steering — GitGazer

When writing or reviewing any code that touches `README.md` files in this workspace:

1. **Only ever modify content between the markers:**
   ```
   <!-- GITGAZER:START -->
   <!-- GITGAZER:END -->
   ```
2. If the markers are absent, **append** the new block at the end of the file — never overwrite content.
3. If only **one** marker is present, **raise `ValueError`** with a clear message. Do not write.
4. All content before `<!-- GITGAZER:START -->` and after `<!-- GITGAZER:END -->` is **read-only** — treat it as immutable.
5. The function that performs the patch (`patch_readme`) must remain **I/O-pure** — it reads the file but does not write it. The caller writes.
6. The Hypothesis property test `test_property_marker_preservation` in `tests/test_gitgazer.py` is the canonical invariant check — it must always pass.
