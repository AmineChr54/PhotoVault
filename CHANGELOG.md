# Changelog

All notable changes. Format: Added / Changed / Fixed. Versions follow semver; tags are `vX.Y.Z`.

## Unreleased
### Added
- Whenever something takes a moment, the shutter of the logo shows it: it opens as far as the work is done, with what is happening and how long it still takes. Click what is running in the top bar to see it large, and press the shutter while you wait.
- Photo Vault is much faster: pages you have seen are there at once as long as nothing changed, People and its questions need a fraction of the time, and learning runs beside the app instead of slowing it down.
- Who is this? and Is this them? go photo by photo and day by day, the newest first. Above the photo you see the trip or section of life, the date, the place and who is named in it already.
- Suggestions for faces know who was around at that time and in that country: a friend who was never in photos from there moves down.
- Photo Vault no longer asks about side faces that look like nobody you named. They wait in the background and come up if they look like somebody you name later. "I don't know these" (R) answers for everybody left in a photo at once.
- People: Photo Vault now trains on all the faces you named, only on this PC, and learns what sets each person apart from all the others. On photos from new days it names clearly more faces by itself, as reliably as before.
- Tidy up: "Keep" (or the key K, also in the large view) takes photos you are sure about off the list for good, "Keep all" a whole page, both with Undo.
- Tidy up: a black picture or a document can be set aside also if it was the last one of a near-identical series, and one changed photo no longer blocks the whole selection.
- "Is this them?" works the same quick way: the likely answer is marked and Enter takes it, every answer has a key, and the next face is there at once. Nobody is asked about a face any more if its photo is not in the library, and long names stay inside their button.
- Faces from the side: rest the pointer on the photo (or press Z) to see the face from close by, without the square and brighter if it is dark. Each answer has a key, the likely person is marked and Enter takes it, sure ones come first, five suggestions instead of three, and the next face is there at once.
- One backup for all your drives: "Back up now" brings three things to each drive you chose for the originals: the originals that are missing there, a copy of your sorted folders just like on this PC, and all names, faces and dates. Care shows each drive with its last backup. A drive that is not connected or full is named and never stops the other one. Without such drives the backup works as before, and now also saves the names of people.
- A drive only gets a new "last backup" when every original is on it in full, also the originals of all lighter copies. They are brought over from the other drive, otherwise Care says how many are missing and why. The backup looks for new and moved files first, so files you renamed in Explorer count too.
- After sorting, the backup moves files to their new place on the drive, once their contents are compared, instead of copying them again. If only upper and lower case of a name changed, it is renamed there too.
- If far fewer names, faces or photos are known than at the last backup, the copy from before stays on the drive for good under its date, and the app says so when the backup is done.
- "Is this the same person?" no longer asks about strangers, and compares only faces seen from the front. Side faces are not put into groups of strangers any more.
- People are recognised more surely: besides the face, it counts how clear it is, who else was in the photos of that hour and day, and who is often together. Only faces it is almost certain about get a name, and that can be undone. Who is this? shows only groups that look like somebody you named, with the name to click; all others are under one quiet line.
- Who is this? shows the whole photo: rest the mouse on a face to see it, or click for a large one with the name below and arrows through the other photos of that person.
- "Add a person" in a photo: mark a face the app did not find, and say who it is.
- Pets: after about 30 answers Photo Vault adds the sure pictures by itself and asks only about the closest calls, at most a tenth of what is open. "Added by itself" shows them, and your answers always count more.
- Import of a Google Photos export (#70), still without a page in the app: new pictures and videos go from the Takeout zips to the external drives in full and as lighter copies into the library, with the date and place Google knows if the file has none, and your favourites. Photos that were here already get these too. The notes of Google (JSON files) can be kept in one zip on each drive. A check then says for every file in the zips whether it is on two external drives. The zips are never changed or deleted.
- A back button in the top bar (also Alt+Left and the back button of the mouse) that returns to the exact place. On People, opened lists stay open after a change, and empty groups are gone.
- Sorting and lighter copies can be undone in any order. Before sorting, whatever a crash left half done is repaired first.
- Clearer folders when sorting: years at the top, a trip in its own folder (2026-04 Berlin), chats by app, own folders keep their name. Zip files are never moved.
- Better pictures on Life (#70): a period named after a place shows photos from there, and blurry, dark and accidental pictures, screens and documents stay away. The pictures are spread over the whole time and change each time. Each one has a menu, also with a right click: "Use as cover", "Don't show here" (with Undo, the photo itself stays) and "Open photo". A button next to the name brings up other pictures.
- Faces from the side (#70), on People: side views no longer end up in groups of different people. Photo Vault shows them one by one in the whole photo and suggests who it may be, also by who else was in your photos at that time.
- Family and Friends at the top of People (#68). Friends are circles such as school or university: Photo Vault suggests who belongs together, you name them, and a circle shows the photos they are in together. Right click or the ... button on a person renames, joins, hides or adds them to a circle. Faces you cannot name have more answers under "Other", such as "Ask me later" and "These are different people". All of it has Undo.
- Childhood photos, from Life and Care (#68): Photo Vault finds pictures of old prints and old photos your family sent you. Pick them, say how old you were, and they move to the right time in Life with a rough date ("About 2009"). Only the library remembers it, and Undo brings the old date back. Life no longer fills periods with screenshots, wallpapers and pictures from the web; a button in each period still shows them.
- Pets, on the People page: add a cat, a dog or another animal, click the right pictures, and the app puts the ones most like them first. "Add to a pet" is also in the More menu of a photo, and search knows the name.
- The top of the window is now one slim bar (#68): a menu under the logo, search that works from every page, what is running with Stop, and window buttons in the same style as the rest. Ctrl+Z undoes the last step.
- The people in a photo are shown next to it as round faces: one click opens all photos of them, and Back returns to the photo (#68).
- Faces (#65): Photo Vault learns from every face you name or take out, only on this PC. It finds more of the people you know, takes back matches that look wrong, and asks "Is this them?" about the rest. It also asks when two people may be one.
- People (#65): select photos of a person and press "Not ..." to move them to somebody else, also under Faces. New answer: "I can't tell from the picture".
- Family tree (#63), from People: drag people to their place, add parents, partners, children, brothers and sisters, also without photos. Undo takes the last step back.
- People (#63): instead of a name you can say "I forgot the name", "I don't know this person" or "Not a real person, or too blurry". "Ask me again" takes it back, also for all hidden people at once.
- Faces in a photo (#61): the details of a photo show every face in it. Click one to name or hide that person, or to say that it is somebody else. Faces that look the same come along.
- Map (#59): countries and towns where you took photos have their own colour, with a count of places and countries.
- People (#59): type nicknames after a comma when you name somebody. "Forgot" keeps a group as its own person until the name comes back to you.
- People (#54): click a group to see all its faces and take out the ones that are somebody else, also later under Faces. Matching does not put them back; only joining people in an older version forgets that. "Show more" brings up every group, not only the largest.
- Other names for people (#52): give a person nicknames or a last name under People, Names. Search understands all of them, and also the first or last name alone. Typing a nickname for a new face group adds it to the same person.
- Life shows different pictures each time you open it (#52). "Use as cover" keeps one, and Edit period goes back to changing ones. Photos of hidden people, receipts and documents are avoided.
- Phone (#35): Care, Phone gets new photos and videos from an Android phone over USB. Every file is compared with the phone by checksum, originals go to the external drives you chose, this PC gets lighter copies, and screenshots and the like can be left out. Afterwards you can make room on the phone: only files whose original was just read again on a drive are offered, and they go to the phone's trash after you confirm.
- Lighter copies (#49): replace photos and videos on this PC with smaller versions, only after the original on an external drive has been compared byte for byte. The replaced files wait in quarantine and Undo brings them back. Names, faces, favourites, captions and dates stay. The backup never replaces an original with a lighter copy, and an original only leaves the quarantine after another one on a different disk has been compared. Update every installed copy of Photo Vault before using this: older versions do not know these rules.
- Search (#47): type what you remember, such as a person, a place, a time ("last summer", "May 2023") or what is in the picture. Everything runs on this PC. `/` or Ctrl+F opens it. Finding by what a picture shows needs the AI features.
- Map (#47): photos with a location on a world map that works offline, and the place in the details of each photo. City names from GeoNames, outlines from Natural Earth.
- Tidy up (#47): suggestions for near-identical photos (with the best one marked), screenshots, documents, blurry or blank pictures, forwarded pictures and very short videos. Nothing is moved until you choose, and what you keep is not suggested again.
- Simple edits (#47): light, contrast, warmth, colour, turn, mirror, straighten and crop with a live preview. The result is a second photo, the original stays as it is.
- Spoken captions (#47): say it instead of typing, turned into text on this PC if speech to text is set up.
- New look (#45): dark olive, pictures from edge to edge, controls that float above them and a new shutter icon. A photo grows out of its place and shrinks back, zooming moves every photo to its new spot, photos lean towards the pointer and glow in their own colour. Windows' setting for less motion is respected.
- On this day (#45): the start page opens with photos from this day in earlier years. Hidden photos and photos of hidden people are left out.
- Every photo has a details panel (#45) with date and where it comes from, camera, size, folder and people, a caption, and feedback about exactly this photo.
- Timeline tools (#42): zoom with Ctrl and the mouse wheel, the slider or + and -; select with ticks, Shift, dragging, whole months or Ctrl+A; then favourite, hide, change the date (also moving a whole series from a camera with a wrong clock), copy to a folder or set aside. Photos zoom with the wheel or a double click. None of this edits a photo file.
- Feedback button on every page (#36): write, paste screenshots or record a voice message. Notes stay on this PC until they are done.
- People page in the new interface (#34): the largest unnamed face groups on one page, to name or hide. Hiding removes the name and the face group, never the photos.
- New interface (#31): a fast web-style window with four pages. Periods (your life as one timeline, chapters with their trips beside them), Photos (one timeline of everything, with year scrubber, full-screen viewer and camera filter), People, and Care (backup, new photos, undo). The classic window opens from Care or with `--classic` and still has import, duplicates, sorting and settings.
- Update check and one-click update (#8): the app checks GitHub Releases at most once a day (Settings > Updates turns it off) and shows an "Update to vX available" button; Update now downloads the release zip, verifies its SHA-256, restarts the app and swaps the install folder (old copy kept until the new one starts, rolled back on failure). Photos, settings and the index are never touched. Release builds now publish a `.sha256` next to the zip; `build.ps1 -InstallDir` and the `/update-local` skill install a local build.
- In-app Help page (#28): the user guide and a What's new section render inside the app (sidebar > Help, or F1 anywhere). New About dialog (sidebar footer or Help page) with version, GitHub link, privacy note and AI model credits (including InsightFace's non-commercial licence). The first-run notice links to Help. The guide and changelog are bundled into the exe.

### Changed
- Life shows you in your childhood: a chapter from the time up to about 15 shows photos with you in them, also as the cover. Only if there are fewer than four, others fill up: first photos with people who have no name, then those without people, then your brothers and friends. At other times photos with you come up a little more often. Everything still is in the chapter when you open it, and a cover you chose stays. For this, Photo Vault has to know who you are (Family tree) and best also when you were born (Childhood photos).
- Making lighter copies is several times faster (#70): the next few photos and videos are made ready at the same time, while each swap is still checked and done one by one.
- "Is this them?" (#68): instead of a plain No, say who it really is: one click on one of the three most likely others, or type a name, also a new one.
- Sorting into folders (#68): a photo with a rough date goes into the folder of the year, not of a month that is only a guess, and a folder with an own name keeps the date of its surely dated photos.
- Tidy up (#63): the suggestions are still there after closing the app, and the first search shows how far it is. "What the app did" in Care is folded, and Lighter copies has far less text.
- Life (#63): every chapter shows several small pictures instead of one huge one, and On this day is one row.
- Feedback (#59): the buttons are easier to see, and notes waiting for Claude are folded up.
- Phone (#58): when the phone drops off in the middle, copying waits for it and goes on by itself once it is plugged in again.
- Hiding, setting aside, changing dates and Undo no longer reload the page (#56): the photo leaves at once, the others close up, and you stay where you were. In full screen the next photo follows. Up to 20 photos are set aside without a question, with Undo in the message.
- Faces are grouped better (#54): one person is no longer spread over many small groups, and two faces from the same photo never end up in one group. Run "Find groups" in the classic window to group the unnamed faces again. Names stay.
- The window and the taskbar show the shutter icon instead of the one of Python (#52).
- The window now opens sized to fit your screen (it was larger than a 1440px-wide screen) and remembers its size and position (#14). The Duplicates page no longer forces a minimum window width wider than the screen.
- Open-source release: MIT licence, no hard-coded personal paths (dialogs start in your Pictures folder, restores go to `Pictures\_Restored`, no extra AI index roots), README screenshots removed.
- New app icon: an indigo camera aperture on a near-black tile (#26). README refreshed with screenshots, shortcuts and credits.
- New Umbra-style look (#27): black/indigo dark theme and matching light theme, hairline borders, Segoe UI Variable, outline line icons and an accent-bar active item in the sidebar, brand block with the app icon and version. Status colours and charts follow the theme.
- First run no longer uses hard-coded folders: fresh installs default to the user's Pictures folder with no backup target, and show a first-run notice on Dashboard and Settings until Settings is saved. Existing settings.json files are untouched. Backup refuses to run until a backup folder is chosen.
- Added docs/USER_GUIDE.md (linked from the README).

### Fixed
- A photo keeps its people, tags and search results when its file is moved, also after Undo and for thousands at once, and is not read again by the AI. Photos of people you have hidden no longer come up on Life after a move (#73).
- Backup (#33): folders that overlap the backup are refused, however their path is written, so no original can end up in the archive. Photo Vault asks before a large part of a backup goes to the archive. A folder listed twice is backed up once, the system folders of a whole drive are left out, links in the backup are never followed, an empty folder no longer counts as backed up, Preview lists the problems it found, and the message after a backup is right again (it spoke of lighter copies).
- Family tree: when two people become partners, one click makes the children of one the children of both, and the line starts in the middle of them. A new child asks with which partner. Somebody unknown can be deleted, and the father's and the mother's families stand side by side instead of running into each other (#68).
- A selection is never lost any more (#67): not by an error, Escape, a filter or another page, and not by closing Photo Vault. While lighter copies are made, what you do goes first.
- Pressing Delete right after a photo was opened while the list was reloading could set aside a neighbouring photo (it could be brought back). Such a click now does nothing (#47).
- Similar photos: an edited copy is no longer preferred over its original (#47).
- Jobs that finish at once now always report their result (#47).
- The AI setup installs two packages that were missing (#47).
- Dates (#41): random numbers in Snapchat names are no longer read as dates, video times are local instead of UTC, World of Warcraft screenshots get the date from their name, and file times count in folders where they proved reliable. Re-reading dates keeps hashes, health results and dates set by hand.
- Grouping faces takes seconds instead of minutes on a library with thousands of faces.
- Backup no longer reports "ok" when a source folder is missing (#30): the run is marked "incomplete", names the folder and does not count as the last backup; with no usable source it refuses to run. The Backup page and verify also name missing folders and library folders the backup does not cover. The same holds for a folder that drops out during the run, is suddenly empty or can't be read: its existing backup is left alone.
- Only one job runs at a time across all Photo Vault windows. Every move is journaled before it happens, moves between drives are verified before the original is removed, and an undo that could not move some files can be pressed again (#31).
- Backup refuses two source folders with the same name (they shared one mirror) and a target inside a source, gives a whole drive its own folder, and always archives a target file before replacing it.
- "Enable AI features" did nothing when clicked (#1); it now starts the AI setup, and a start failure is shown instead of leaving the button stuck.
- AI Index page crashed on open when the AI environment was already set up (#35).
- CI: UI smoke no longer hangs headless (Search page shows an inline "AI not set up" message instead of a modal dialog).

### Added
- UI zoom (#27): Ctrl+= / Ctrl+- / Ctrl+0 scale the whole interface from 70% to 200%; saved as `ui_zoom` in settings.
- AI: Tags page (tags by kind with counts, accept/reject auto tags with scores, bulk "accept all above", manual add/remove, rename and compute events, group-by-event list) and tag filter chips in Search (AND semantics; tag names in the query also match).
- AI: automatic 'thing' tags (beach, dog, food, ...). A curated vocabulary (`photovault/ai/vocab.py`) is scored against the SigLIP image embedding during indexing (per-label threshold, top 5); `python -m photovault.ai.worker retag` re-scores existing photos. Manual tags and rejections are never overwritten.
- AI auto events: photos are grouped into events by time gaps (>7 h) and GPS jumps (>50 km), named by date range plus top tag or rounded place; new `events` worker command. Renamed events are kept on recompute.
- AI index: `tag` / `photo_tag` tables, photo GPS (`lat`/`lon`) and `taken_ts` (best date, so photos without EXIF dates still have one); existing `ai.db` files are upgraded in place. Re-index to fill GPS/date for old photos.
- First-run AI setup (#4): AI pages show an "Enable AI features" button that creates the worker venv (needs an installed Python 3.13), installs `requirements-ai.txt` with `constraints.txt` and downloads the models with progress, cancel and resume. The exe ships without AI dependencies and stores AI data in `%LOCALAPPDATA%\PhotoVault\ai`.
- `constraints.txt` pins dependency versions for CI and release builds.
- Project framework: CI, auto-merge, release workflow, issue/PR templates, Claude agents and skills, docs.
- Tests for the AI subsystem (store, search ranking, people clustering, indexer with fake models) and AI worker / data layout documentation.

## 0.1.0
- Initial tracked version of Photo Vault (scan, duplicates, organize, backup, import, health, quarantine, AI search/people).
