# Anonymous editing tasks

Short-source preliminary materials using one 113.381-second original. These are not materials for a formal five-minute-source experiment.

## Exact task instructions

- Task01: 剪一段10秒静音短片，突出从观景台眺望远处群山的开阔全景。
- Task02: 剪一段10秒静音短片，突出绿色森林覆盖山坡的画面。
- Task03: 剪一段10秒静音短片，突出草坡与远处山峰同框的自然景色。

Each task has X and Y starting versions. Follow the organizer's order to preview, rate and edit each separately. Do not copy clips between versions. No change is required if you are satisfied with a starting draft. Use only the supplied source; do not add external footage, music, narration, filters or generated frames.

Submit a silent 1280 × 720, 30 fps MP4 of 5–15 seconds (target 10 seconds), plus a saved editable project with online media. The timer starts when editing is first permitted and stops when the export is on disk and submission is confirmed. Installation and advance reading are excluded. Each condition has a ten-minute limit; immediately report technical problems and preserve incomplete outcomes.

Rate initial and submitted versions independently. Relevance ranges from 1 (unrelated) to 5 (fully expresses the task); coherence ranges from 1 (hard to follow) to 5 (consistently natural). Describe specific problems without guessing the generation method.

## Files and Jianying installation

Previews are under `anonymous/Task01/X/video.mp4` and equivalent paths. Each `timeline.json` is the QuickCut timeline and each `editor/` directory is a portable Jianying package containing the complete source, allowing replacement and retrimming.

Use the repository's installer while Jianying is fully closed so local media paths are rebuilt. Do not directly double-click the portable draft. From the repository root, for example:

```powershell
python scripts/install_jianying_draft.py deliveries/qc-mf-001-study-20261212/participant/anonymous/Task01/X/editor --name QC-MF-001-P01-Task01-X --draft-root "$env:LOCALAPPDATA/JianyingPro/User Data/Projects/com.lveditor.draft"
```

This PowerShell example explicitly supplies the standard Windows draft directory. Confirm the configured directory in Jianying if it differs. On macOS, omit `--draft-root` to use the repository installer's default. The packages target the Jianying 6.1.0 adapter format; confirm compatibility with the installed editor version. Use a fresh unique name for every session. Confirm opening, editing, saving and reopening on the intended machine before timing. Structural export checks alone do not establish editor compatibility.

## Media attribution

Author: Yangmingshan National Park (ymsnpinfo).
Work: 《陽明山國家公園 冷水坑觀景台》.
Source: https://commons.wikimedia.org/wiki/File:陽明山國家公園_冷水坑觀景台.webm
License: Creative Commons Attribution 3.0, https://creativecommons.org/licenses/by/3.0/.

The previews are excerpts that have been reordered, resized and muted. The complete source packaged with the editor projects is unchanged. Retain this attribution, source, license and modification notice when redistributing the adapted videos. The license does not imply the original author's endorsement of this experiment.
