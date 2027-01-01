# Com-Cut

Detects commercials in TV recordings and lets [Jellyfin](https://jellyfin.org) skip them.

![The editor](docs/images/editor.jpg)

- **Detection.** Uses the station logo, captions, black frames, silence, ad lengths and ads heard in other
  recordings. No per-channel configuration. Tolerates signal loss.
- **Review.** Every break has a confidence value and the evidence for it. Breaks below the threshold are
  listed but not skipped.
- **Editor.** Play a recording with its breaks skipped, scrub the timeline, trim, split, add or remove
  breaks, undo and redo. Manual changes are never overwritten.
- **Delete breaks.** Removes reviewed breaks from the recording file itself, after a confirmation. See
  [Delete breaks](#delete-breaks-from-recordings).
- **Users.** Sign-in with three roles: administrator, editor and viewer.
- **Alerts.** Reports channels whose results change, such as a logo that is no longer detected.
- **Low priority.** Runs in its own container, one recording at a time. If it stops, Jellyfin keeps the
  markers it has.

Com-Cut consists of a scanner with a web interface (Python, in Docker) and a small Jellyfin plugin.

## Install

You need Docker, and Jellyfin 12.4 or newer. Nothing has to be built.

### 1. Start the scanner

Save this as `docker-compose.yml` in a folder of its own, put your recordings folder in the marked line,
and run `docker compose up -d` there. Tools such as Portainer and Container Station take the same text.

```yaml
services:
  comcut:
    image: ghcr.io/predawnhydra/com-cut:latest
    container_name: comcut
    restart: unless-stopped
    ports:
      - "8099:8099"
    volumes:
      - /path/to/recordings:/recordings   # CHANGE the part before :/recordings
      - comcut-data:/data
    user: "0:0"
    cap_drop: [ALL]
    cap_add: [CHOWN, DAC_OVERRIDE, FOWNER]
    cpus: 2
    mem_limit: 1g
    security_opt: ["no-new-privileges:true"]

volumes:
  comcut-data:
```

The same file [with more comments](docker-compose.yml) is in this repository. If you do not have Jellyfin
yet, [this one](examples/jellyfin-and-com-cut.yml) starts both.

Open `http://<your server>:8099` and create the administrator account. Do this right away: until then,
anyone on your network can.

### 2. Add the plugin to Jellyfin

1. Open Dashboard, Plugins, Manage Repositories, New Repository. Name it Com-Cut and enter this address:

   ```
   https://github.com/PreDawnHydra/jellyfin-com-cut/releases/latest/download/manifest.json
   ```

2. Go back to Plugins, choose Available, open Com-Cut and install it.
3. Restart Jellyfin.
4. Open Dashboard, Plugins, Com-Cut, Settings. It should say "Connected". If the scanner runs on another
   computer than Jellyfin, enter its address there.

### 3. Turn on the Skip button

Jellyfin ignores commercial markers until a viewer asks for them. In each player: Settings, Playback, Media
Segment Actions, Commercial Segments. Choose "Ask To Skip" or "Skip". Not every Jellyfin app supports this
yet.

New recordings are analyzed about two minutes after they finish. The markers show up in
Jellyfin within a minute of that, once the recording is in a library.

### If something is wrong

| What you see | What to do |
|---|---|
| "Scanner not found" or "Not connected" | Check that the container runs (`docker ps`) and that its port is 8099. If the scanner is on another computer, or a firewall is in between, enter `http://<its address>:8099`. |
| "No recordings found" | The path in the compose file is not the folder Jellyfin records to. Look it up in Jellyfin under Dashboard, Live TV, DVR. If Jellyfin runs in Docker, that is the path inside its container; the compose file needs the one on the server. |
| "No read permission…" | Use the `user:` and `cap_add:` lines of the compose file above. On network storage that maps root to another user, set `user:` to the owner of the recordings (`ls -n` shows the numbers). |
| "The scanner has no write permission…" | The same. |
| Password forgotten | See [Users](#users). |
| "No analyzed recordings are in a Jellyfin library" | Add the recordings folder to a library in Jellyfin. |
| No Skip button | See step 3, and try the browser: not every app has it. |

## Web interface

![The library](docs/images/library.jpg)

The library groups recordings by category, show and season. The folders `Shows`, `Movies`, `Sports`, `News`,
`Kids` and `Other` become categories. The editor opens when you select a recording. Menu, Theme offers Clear,
Graphite and Silver. Menu, Keyboard shortcuts lists all keys.

| Status | Meaning |
|---|---|
| Queued, Analyzing | Not finished yet |
| Needs review | Analyzed. Breaks at or above the threshold are skipped |
| Low confidence | Some breaks are below the threshold and not skipped |
| Reviewed | Confirmed or changed by you. Later analyses do not change it |
| Breaks deleted | The breaks were removed from the file |

To add a break, drag over an empty part of the Breaks row, or right-click where it starts. Right-click also
offers the other actions for a break or a position. With **Snap** on, the playhead and the edges of breaks snap to
breaks and detected cuts; hold Alt to move them freely.

With **Skip breaks** on, playback passes over every break, as Jellyfin does. Turn it off to play the breaks.

On a phone the interface is reduced to the library, playback and switching breaks on and off.

### Users

| Role | Can |
|---|---|
| Viewer | Browse and play recordings |
| Editor | Also change breaks, mark recordings as reviewed and analyze them again |
| Administrator | Also delete breaks from files and manage users |

Administrators add users, change roles and set passwords under Menu, Users. A session ends 30 days after its
last use.

To set a password without signing in, run this on the server. A name that does not exist becomes a new
administrator:

```bash
docker exec -it comcut comcut password NAME
```

Passwords are sent unencrypted over plain HTTP. To use Com-Cut from outside your home network, put it
behind a VPN or a reverse proxy with HTTPS.

The Jellyfin plugin does not sign in. The addresses it uses stay open on your network: they give out the
file names of the recordings and the times of the breaks, and accept the padding set in Jellyfin. See
[How it works](docs/how-it-works.md#accounts).

### Delete breaks from recordings

Once a recording is reviewed, **Delete breaks** removes everything marked as a break from the recording file:
commercials, breaks you added, and the parts of the previous and next program. **This cannot be undone.**

Only administrators can do this, and not on a phone. To rule it out altogether, mount the recordings read-only:
write `:/recordings:ro` in the compose file and remove the lines `user` and `cap_add`.

- Only MPEG transport streams (`.ts`, `.m2ts`, `.mts`) are supported.
- Nothing is re-encoded. Cuts are made at keyframes, and up to about half a second of a break can remain at
  each cut. Program content is never removed to get a cleaner cut.
- The result is written to a new file and compared with the original from start to end. The original is
  replaced only if every remaining part matches. This takes about as long as the first analysis and needs
  free space for a second copy.
- Jellyfin then updates the length and removes the markers.

## Settings

None of these are needed. They are environment variables of the scanner.

| Name | Default | Meaning |
|---|---|---|
| `COMCUT_PRE_PADDING` | from Jellyfin | Seconds that recordings start early. Only needed without the plugin |
| `COMCUT_POST_PADDING` | from Jellyfin | Seconds that recordings stop late. If either is set, Jellyfin's are not used |
| `COMCUT_MARK_PADDING` | `1` | Also skip the neighboring programs caught by the padding |
| `COMCUT_MIN_CONFIDENCE` | `0.6` | Breaks below this are shown for review but not skipped |
| `COMCUT_THREADS` | `2` | Threads for decoding |
| `COMCUT_SETTLE` | `120` | Seconds a file must stay unchanged before it counts as finished |

## Command line

```bash
comcut scan recording.ts
```

prints the breaks of a file.

```bash
comcut cut recording.ts -o copy.ts
```

writes a **copy** without them. It does not re-encode, so each part starts at the nearest keyframe, up to
about half a second off. An existing file is never overwritten.

## Updating

Jellyfin updates the plugin from its catalog. For the scanner:

```bash
docker compose pull && docker compose up -d
```

Coming from 0.3.0 or older, also take over the `volumes`, `user` and `cap_add` lines of the
[compose file](docker-compose.yml) if you want to delete breaks, and create the administrator account right after
the update.

Update the scanner and the plugin together. Recordings are evaluated again from their stored measurements, or
decoded again if the new version measures something new. Reviewed recordings stay as they are.

To test a new version on your reviewed recordings before you switch to it, run this after the pull. It
changes nothing, and fails if the new version does worse:

```bash
docker compose run --rm comcut exam
```

Otherwise the web interface shows an alert when an update did worse.

The plugin is tested every week against the current and the unreleased Jellyfin
([workflow](.github/workflows/jellyfin.yml)).

## Accuracy

Measured against breaks marked by eye, in seconds. "Skipped" is program that would have been skipped
by mistake, "missed" is ads left in. [Comskip](https://github.com/erikkaashoek/Comskip) ran on the
same files for comparison.

### The exams

Twice, a frozen version was scored once on channels it had never seen, with the breaks marked by eye
beforehand. It failed both times. The causes were fixed afterwards, so the "Now" column is not a blind
test.

**First exam**, five channels, half an hour each. Com-Cut trusted a missing station logo too much.

| Recording | Ads | Exam, skipped / missed | Comskip | Now |
|---|---|---|---|---|
| Court talk, SD | 510 | 4.9 / 0.1 | 4.4 / 0 | 0 / 0.1 |
| Two 1970s sitcoms, SD | 572 | 28 / 0.3 | 58 / 0.1 | 8.9 / 0.3 |
| Live football, HD | 350 | 127 / 0.2 | 19 / 1.3 | 94 / 0.2 |
| Public television, HD, no ads at all | 0 | 298 / 0 | 165 / 0 | 195 / 0 |
| Entertainment news, then a quiz, HD, no logo | 824 | 0 / 824 | 356 / 21 | 0 / 824 |

**Second exam**, six other channels, recorded more like a recorder does it. Only the program itself
counts. The mark to reach was set before recording: at most 60 seconds skipped in all, at most 30 in any
one, and at most 10% of the ads missed. Four of the six came out nearly perfect, but the live show
alone lost 60 seconds, because it came back from a break without its logo.

| Recording | Ads | Exam, skipped / missed | Comskip | Now |
|---|---|---|---|---|
| Live holiday show, HD | 413 | 60 / 0 | 2.6 / 0.5 | 2.1 / 0 |
| Sketch comedy, SD | 581 | 0.8 / 0.1 | 13 / 136 | 0.8 / 0.1 |
| Western film, SD | 586 | 1.1 / 0.1 | 0.2 / 270 | 1.1 / 0.1 |
| Crime drama, SD | 375 | 0.2 / 0 | 0.2 / 0 | 0.2 / 0 |
| Children's public television, no ads at all | 0 | 0.2 / 0 | 73 / 0 | 0.2 / 0 |
| Local news, HD, signal with some damage | 552 | 29 / 34 | 0 / 552 | 29 / 34 |
| **Together** | 2,506 | 91 / 35 | 89 / 958 | 33 / 35 |

The captures of the first exam run across the end of one program into the next, which a recorder never
does. Cut the way a recorder makes them, one program with a minute before and three after, they and
three of the captures below give fifteen recordings, which come to this in total:

| | Skipped | Missed, of 3,587 |
|---|---|---|
| The version of the first exam | 289 | 16 |
| The version of the second exam | 132 | 16 |
| Now | 106 | 16 |

Of those 106 seconds, 68 are the football opening. Public television comes out right.

### Recordings used for development

| Recording | Ads | Com-Cut skipped / missed | Comskip skipped / missed |
|---|---|---|---|
| Drama, SD, 21 min | 474 | 0.2 / 0.1 | 0.2 / 0.3 |
| Court show, HD, station without a logo, 25 min | 518 | 3.3 / 0.2 | 24 / 251 |
| 1960s drama, SD, 33 min, with a loss of signal | 636 | 4.2 / 0.2 | 6.2 / 297 |
| Another episode, 34 min | 664 | 5.2 / 0.1 | 0.1 / 139 |
| Sitcom, HD, 27 min | 378 | 2.4 / 3.8 | 0 / 182 |
| Crime drama, HD, 27 min | 558 | 55 / 0 | 57 / 31 |
| Films, SD, 30 min | 511 | 1.3 / 0.1 | 0.3 / 30 |
| Local news, HD, 30 min | 487 | 1.2 / 10 | 0 / 105 |
| Classic cartoons, SD, 30 min | 541 | 1.0 / 4.2 | 0 / 46 |
| Game show, then a sitcom, HD, 30 min | 677 | 14 / 0.3 | 36 / 0.4 |
| Police reality, SD, 30 min | 591 | 0.1 / 0.4 | 1.2 / 0.8 |

Read this with care:

- It is still a small test: twenty-two recordings, just under eleven hours, from one place and one week.
- Only the exam columns say how Com-Cut does on recordings it has not met before. The current version has
  not sat an exam yet.
- Comskip ran with one general settings file. Tuned per channel it would do better. Its times were shifted
  by up to three seconds per file to whatever suits it best. It knows nothing about padding, and in the
  two 1960s episodes the neighboring programs count as ads.
- The 55 seconds are the first scene of the next program, during which the station hid its logo. With
  the padding known, the same spot came out right.

## Limits

- Only tested on over-the-air recordings from the United States.
- Ads without a logo change, black frames or silence around them can be missed.
- Without a station logo, a break can end some seconds too late, and more breaks are left as doubtful.
  A scene next to a break can be lost if it is exactly as long as an ad and has a clear pause on
  both sides.
- Breaks that shrink to a single ad are often missed.
- Captions are only read from transport streams (`.ts`), not from other containers.
- The new broadcast standard (ATSC 3) can only be judged by its picture: ffmpeg does not decode its sound.
- An opening without the station logo can still be taken for part of a break, above all at the very start
  of a recording and in live programs. Knowing the padding, which the plugin passes on, prevents most of this.
- A file with two different programs in it can go wrong badly. Com-Cut expects one per recording.

## Development

```bash
cd scanner && pip install -e ".[dev]" && pytest
```

Build the image and the plugin yourself with Docker:

```bash
docker build -t com-cut:test scanner
```

```bash
docker run --rm -v "$PWD/plugin:/src:ro" -v "$PWD/dist:/out" mcr.microsoft.com/dotnet/sdk:10.0 sh -c "cp -r /src /tmp/p && dotnet publish /tmp/p/Jellyfin.Plugin.ComCut -c Release -o /out"
```

Try both in a throwaway Jellyfin:

```bash
python3 plugin/test/check.py --scanner com-cut:test --plugin dist/Jellyfin.Plugin.ComCut.dll
```

To publish a version, set it in `scanner/comcut/__init__.py` and the plugin's `.csproj`, describe it in
[CHANGELOG.md](CHANGELOG.md), and push a tag such as `v1.2.3`. GitHub builds, tests and publishes the rest.

[How it works](docs/how-it-works.md) explains the detection. The tests build their own recordings, so no
broadcast material is needed or included.

## License

[GPL-3.0](LICENSE)
