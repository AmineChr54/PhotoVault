# Human test checklist

Things the AI cannot verify. Tick only after trying it yourself on a real machine. `/release-checklist` adds per-release sections above the standing list.

## Standing checks
- [ ] Updater: install release N from the zip, publish N+1, the sidebar button appears, Update now restarts into N+1 with settings and library intact; a corrupted zip is refused; a failed swap (install folder read-only) leaves the old version working
- [ ] Scan a real library (10k+ photos, mixed formats, network/external drive) - speed, no freezes, counts look right
- [ ] Duplicates: review exact + similar groups on real photos; quarantine; restore via Activity log undo
- [ ] Organize: preview then apply on a copy of a library; undo restores every file to its original path
- [ ] Backup to an external disk: first run, incremental run, change/delete files on source, confirm `_Deleted_Archive\<date>` holds them; unplug mid-copy and re-run
- [ ] Backup to two drives: "Back up now" with both connected, then browse the folder Photos on each drive without the app. Unplug one and back up again: the app names it and finishes the other. Connect it under another letter: it goes on there. Change only upper and lower case of a folder name in the library, also with an exFAT drive: the next backup renames it there and copies nothing
- [ ] Backup on real hardware (#33): a drive with exFAT and a folder on a NAS: the second run copies nothing and asks nothing. Pull the drive out while it copies: the app says so, and the next run finishes the backup
- [ ] "Send to Recycle Bin" really lands in the Windows Recycle Bin
- [ ] Health check flags a genuinely corrupt photo
- [ ] Import from a camera card / phone folder
- [ ] Phone page with a real Android phone (#35): count matches the phone, copying works with one drive, two drives and none, pulling the cable half way and starting again loses and doubles nothing
- [ ] Phone, make room (#35): try it with one throwaway photo first. It has to show up in the phone's trash (Files or Photos app) and can be restored there
- [ ] AI: first-time model download, search quality, people/face clustering on real faces, GPU (DirectML) vs CPU
- [ ] Look and feel: high-DPI / 150% scaling, dark mode, window resize, every page visually
- [ ] Release exe: unzip `PhotoVault-vX.Y.Z-win64.zip` on a clean Windows machine, launches without Python installed
- [ ] AI auto tags: after indexing a real library (or `worker retag`), judge tag quality: wrong/missing labels, too many/few per photo; tune thresholds in `photovault/ai/vocab.py` (cosine, default 0.10 is a guess)
- [ ] AI first-run setup (#4): on a clean Windows machine with Python 3.13 installed, unzip the exe, click "Enable AI features" (progress, cancel, re-click resumes), then index a few photos and search; also confirm the message when Python 3.13 is missing, and that the model URLs in `photovault/ai/setup_env.py` resolve
- [ ] AI events: run the `events` command on a real library and judge the grouping (days/trips split sensibly, 7 h gap and 50 km thresholds feel right, names readable, a renamed event survives a recompute)
- [ ] AI Tags page (#17): on a real indexed library, browse tags/events, accept/reject auto tags, "Accept all above", rename an event, Compute events, open an event from the Events tab, use tag chips in Search; check layout, readability and responsiveness with thousands of tags
- [ ] Umbra theme + zoom (#27): on a real machine check the look at 70%, 100% and 200% zoom (Ctrl+-, Ctrl+=, Ctrl+0; no clipped text, sidebar aligned, thumbnails sharp), at 125/150% Windows scaling on a high-DPI screen, and in the light theme (Settings > Theme); confirm the zoom survives a restart and the exe shows the sidebar icons (QtSvg bundled)
- [ ] Help page (#28): in the built exe (clean machine) press F1: the guide and What's new render (not the 'file was not found' text), section index jumps work, About dialog shows icon/version/credits, both themes and 70%/200% zoom look right
- [ ] New look (#45): on a real library check that scrolling stays smooth, the opening and closing of photos feels right (large photos and videos too), the start page covers are sharp at the screen's scaling, and the shutter icon shows on the desktop and taskbar
- [ ] Search, map, tidy up, edits (#47): on a real library judge the search results for your own words, check a few places on the map, look through some near-identical series (is the suggested one really the best?), save an edited copy of a phone photo and compare the colours with the preview, and speak a caption
- [ ] Lighter copies (#49): with a real external drive make lighter copies of a few photos, a motion photo and videos; compare the look, play the videos in the app and in Windows, pull the drive out in the middle, undo, then run a backup and check that the originals on the drive are unchanged

## Title bar, people, pets, childhood photos (#68)
- [ ] Drag the window by the free part of the top bar, double click it, and drag it to the edge of the screen: it moves, grows and snaps like every other window.
- [ ] Hold the mouse over the maximise button: the layouts of Windows 11 appear. Minimise, maximise and close work.
- [ ] Make the window smaller and larger at every edge, also at the top. Move it to a second screen with another scaling, if there is one.
- [ ] The suggested circles of friends are people who really belong together.
- [ ] Childhood photos: the first pages really show old pictures. After an age was chosen they stand in the right period of Life, and Undo brings the old date back.
- [ ] No real photo is missing in a period of Life. "Show other pictures" there shows what was left out.
- [ ] Pets: after about 20 answers most suggestions are the right animal.
- [ ] Faces next to a photo: one click opens all photos of that person, Back returns to the photo.

## Pictures on Life, faces from the side, faster lighter copies (#70)
- [ ] Life: the pictures of a period named after a place are from there, and none is blurry, dark or a screen. "Other pictures" brings good ones too.
- [ ] Life: the chapters of your childhood show you, also on the cover. With only a few photos of you, others fill up, your brothers and friends last. High school and later look as before.
- [ ] "Don't show here" takes the picture away at once, and Undo brings it back.
- [ ] Faces from the side: the ring is around the right face, and the right person is usually among the three suggestions.
- [ ] While lighter copies are made, the PC still feels quick, also when a video plays or a photo is set aside.

## Window buttons, whole photos, marking faces, pets
- [ ] Minimise, maximise and close look like part of the bar and work with the real mouse. Resting on maximise shows the snap layouts of Windows 11. Double click on the bar, dragging it to an edge and Alt+F4 work.
- [ ] People, Who is this?: resting on a face shows the whole photo with the ring around the right face.
- [ ] "Add a person" on a small or blurry old photo: the name is saved, and search finds the photo.
- [ ] Pets, "Added by itself": none of them is another animal.
