# Changes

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
