# Unreleased

- Optimize real-time XPBD bone physics with optional native C99 kernel (`bone_physics/_native/bp_kernel.c` + cross-platform `build_native.py`) and transparent vectorized NumPy fallback, self-verifying dual-buffer fast pose writeback, single-pass warm RAM cache replay with dynamic snapshot resume, `view_layer.depsgraph` pre-frame drag-during-playback fix, partial-group paused drag recoil, opt-in Preview Guard with `R·绑定 → 控制` quick toggle bar, and read-only `bone-physics-benchmark` CLI.
- Add the v003 background CLI source and the Windows Blender 5.3.0 companion skill guidance.
- Document selected-bone weight preservation and provide a build path for the optional CUDA kernel.

# Changelog

## 0.40.1 — 2026-11-19

- Verified isolated install, workbench activation, pose and weighted deformation after independent reopen in Windows Blender 5.2.1 and 5.3.0.
- Admitted Blender 5.3.0 to the explicit native simple-driver policy. Existing inventory, source hash, expression and auto-execution checks still apply.

## 0.40.0-r3 — 2026-11-12

- Current 183-file / 165-Python C94 runtime snapshot, preserved byte for byte from reviewed local-r3.
- Unified character workbench, retained operations, owned-data rollback, legacy compatibility, face/dynamics/retarget/queue fixes.
- Portable companion skill and current setup, validation, dependency and publication boundaries.
- Current exact package/manifest checks, binary resource attribution and source/skill/install archives.
- Historical SDK and v0.1.0-dev1 preserved; Windows/Blender5.2.1 prerelease, private template not included.

# Changes

## 0.1.0-dev1 — 2026-11-03

First public development baseline: original base add-on 0.22.0, selected later rigging components and one portable companion skill. Added explicit development path setup, source provenance, capability/quality boundaries and the planned next-stage integration outline. No third-party add-ons or character assets included.
