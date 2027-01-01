# Changes

## 0.4.0

New web interface.

- Library by category, show and season, with search, status filters, pictures and a timeline per recording.
- Editor with playback. Breaks are skipped as they would be in Jellyfin. Timeline with filmstrip, sound and
  detection signal, zoom, scrubbing, trimming, splitting, snapping to detected cuts, undo and redo.
- Reviewed breaks can be deleted from the recording file. This needs write access to the recordings folder,
  which the sample compose file does not give. The new file is verified before it replaces the original.
- Three themes: Clear, Graphite and Silver.
- A simpler layout for phones.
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
