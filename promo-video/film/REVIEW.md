# Review — Chiptachi promo (2026-12-10)

Renders: `renders/chiptachi-promo-yangi-yil.mp4` (newYear=true), `renders/chiptachi-promo.mp4` (newYear=false).
1080x1920, 30 fps, 58.5 s, H.264 + AAC, ~5.4 MB each.

Checked
- `hyperframes check`: 0 errors. Remaining warnings: TikTok-only safe-zone edges (not a target), transient overlaps during scene hand-offs, a few 23-27 px UI micro-labels (the app's own captions at 1.9x), fast wizard steps under the read floor (montage, voice carries it).
- Every tap moment snapshotted: the finger lands on the control it changes (s03 x5, s04, s06, s07 x3, s08, s09).
- Safe band for Telegram/Reels/Shorts: text and UI inside x 65-888, y 288-1248.
- Both endings verified on the rendered files at 55 s: gift badge vs evergreen line.
- Audio measured, not heard: -17.1 LUFS integrated, true peak -1 dBTP, no clipping; effects placed to peak one frame after their picture.

Known gaps
- No music bed (no source on this machine); slot is free on tracks 14+.
- Voice is uz-UZ-SardorNeural (Microsoft neural TTS); pronunciation not human-checked.
- UI is rebuilt from the real mini-app screens and copy; sample passenger names (Aziz/Malika Karimov) are invented.
