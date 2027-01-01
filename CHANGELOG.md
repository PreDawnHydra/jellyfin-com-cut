# Changes

## 0.6.0

- The playhead snaps to breaks and, zoomed in, to detected cuts. Hold Alt to move it freely.
- Break edges follow the pointer. With Snap on, they used to stick to where they had just been.
- Dragging over an empty part of the Breaks row draws a new break.
- Right-click on the timeline, the video or the list of breaks for the actions that apply there.
- Set start and Set end change the break at the playhead, or the nearest one.
- A new break is played, not skipped, until its end is set.
- Save shows its result right away. On a recording that was reviewed before, it seemed to do nothing.
- Signing in and saving no longer wait for a slow disk.

Only the scanner changed. The plugin is the same as in 0.5.1.

## 0.5.1

- With Skip breaks on, the editor no longer plays a break when playback starts inside it. This affected every
  recording that begins with the end of the previous program.
- At the last break, pressing play starts over from the beginning.

Only the scanner changed. The plugin is the same as in 0.5.0.

## 0.5.0

New web interface, user accounts, and deleting breaks from recordings. (0.4.0 was not published.)

- Library by category, show and season, with search, status filters, pictures and a timeline per recording.
- Editor with playback. Breaks are skipped as they would be in Jellyfin. Timeline with filmstrip, sound and
  detection signal, zoom, scrubbing, trimming, splitting, snapping to detected cuts, undo and redo.
- Users sign in, as administrator, editor or viewer. **After the update, open the web interface and create the
  administrator account.**
- Administrators can delete reviewed breaks from the recording file. The new file is verified before it
  replaces the original. This needs write access to the recordings, which the sample compose file now gives.
  Existing installations keep the access they have: to allow it, take over the lines `volumes`, `user` and
  `cap_add`.
- Three themes: Clear, Graphite and Silver. A simpler layout for phones.
- Shorter, consistent terms in the web interface, the alerts and the plugin's settings page.
- The plugin has Jellyfin update the length of a recording after its file changed.

Detection is unchanged. Update the scanner and the plugin together.

## 0.3.0

Setting up is much easier.

- The scanner is a ready-made image for Intel, AMD and ARM: nothing to build.
- The plugin installs from Jellyfin's own catalog, and updates there too.
- The plugin finds a scanner on the same computer by itself. Its settings page shows whether the two are
  connected, how many recordings the scanner sees and whether Jellyfin has them in a library.
- The time that recordings start early and stop late is read from Jellyfin. Recordings keep the values
  that applied when they were made.
- If the scanner may not read a recording or write its data, it says so and what to do about it.
- Without a scanner, Jellyfin's scans no longer wait for it on every video.

## 0.2.0

The first version that was tried on channels it had never seen.
