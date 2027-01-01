# Com-Cut

Finds the commercials in TV recordings and lets [Jellyfin](https://jellyfin.org) skip them.

- **Your recordings are never changed.** The folder is mounted read-only. Com-Cut only tells the
  player where the breaks are.
- **It explains itself.** Every break comes with a confidence and the reasons for it. Doubtful breaks
  are listed for you but not skipped.
- **You have the last word.** On the review page you see the pictures on both sides of each cut and can
  move, remove or add breaks. A correction is never overwritten, and other recordings learn from it.
- **It learns.** The station logo, the look of each show, how adverts are captioned, new advert lengths
  and the adverts it has heard before are all picked up from your recordings. There are no per-channel
  settings files.
- **It tells you when something changes.** If a channel suddenly has far fewer breaks than usual, or its
  logo can no longer be found, the review page says so.
- **It copes with bad reception.** Breaks stay in the right place after a loss of signal.
- **It stays out of the way.** The analysis runs in its own container, at low priority, one recording at
  a time. If it stops, Jellyfin carries on and keeps the markers it has.

There are two parts: a scanner (Python, in Docker) and a small Jellyfin plugin that passes the breaks on.

## Install

You need Docker and Jellyfin 12.4.

### 1. The scanner

```bash
git clone https://github.com/PreDawnHydra/jellyfin-com-cut.git
```

In `docker-compose.yml`, set the path to your recordings, the padding you use in Jellyfin, and the user
that may read the recordings. Create the data folder as that user, then start it:

```bash
cd jellyfin-com-cut && mkdir -p data && docker compose up -d --build
```

The review page is at `http://<your server>:8099`.

> The review page has no login. Anyone on your network can open it, see frames from your recordings and
> change breaks. Do not expose it to the internet.

### 2. The plugin

Build it with Docker; no .NET installation is needed:

```bash
docker run --rm -v "$PWD/plugin:/src:ro" -v "$PWD/dist:/out" mcr.microsoft.com/dotnet/sdk:10.0 sh -c "cp -r /src /tmp/p && dotnet publish /tmp/p/Jellyfin.Plugin.ComCut -c Release -o /out"
```

1. Create the folder `plugins/Com-Cut_0.1.0.0` in Jellyfin's config folder and copy
   `dist/Jellyfin.Plugin.ComCut.dll` into it.
2. Restart Jellyfin.
3. Open Dashboard, Plugins, Com-Cut and enter the scanner's address as Jellyfin sees it, for example
   `http://192.168.1.10:8099`.

### 3. In each player

Jellyfin ignores commercial markers until a viewer asks for them: Settings, Playback, Media Segment
Actions, Commercial Segments. Choose "Ask To Skip" or "Skip". Not every Jellyfin app supports this yet.

New recordings are analysed about two minutes after they finish. The markers show up in Jellyfin within
a minute of that, once the recording is in a library.

## Settings

All settings are environment variables of the scanner.

| Name | Default | Meaning |
|---|---|---|
| `COMCUT_PRE_PADDING` | `0` | Seconds that Jellyfin starts recordings early |
| `COMCUT_POST_PADDING` | `0` | Seconds that Jellyfin stops recordings late |
| `COMCUT_MARK_PADDING` | `1` | Also skip the neighbouring programmes caught by the padding |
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

Every recording you correct becomes an exam question. Before you switch to a new version, let it take
the exam. This changes nothing, and fails if the new version does worse on your own recordings:

```bash
git pull && docker compose build && docker compose run --rm comcut exam
```

Then start it. Recordings are judged again from their stored measurements, or decoded again if the
new version measures something new. Your corrections stay as they are.

```bash
docker compose up -d
```

If you skip the exam, the review page still tells you when an update did worse.

The plugin is tried every week against the current and the unreleased Jellyfin
([workflow](.github/workflows/jellyfin.yml)), so a Jellyfin update that breaks it should not come as a
surprise.

## Accuracy

Measured against breaks marked by eye, in seconds. "Skipped" is programme that would have been skipped
by mistake, "missed" is adverts left in. [Comskip](https://github.com/erikkaashoek/Comskip) ran on the
same files for comparison.

| Recording | Adverts | Com-Cut skipped / missed | Comskip skipped / missed |
|---|---|---|---|
| **Not used during development** | | | |
| Drama, SD, 21 min | 474 | 0.2 / 0.1 | 1.9 / 2.0 |
| Court show, HD, station without a logo, last 15 min | 217 | 18 / 0 | 0 / 172 |
| **Used to tune Com-Cut** | | | |
| The same court show, first 10 min | 301 | 21 / 0 | 25 / 83 |
| 1960s drama, SD, 33 min, with a loss of signal | 636 | 4.6 / 0.2 | 6.2 / 297 |
| Another episode, 34 min | 664 | 5.2 / 0.1 | 0.2 / 140 |
| Sitcom, HD, 27 min | 378 | 2.4 / 3.8 | 1.9 / 184 |
| Crime drama, HD, 27 min | 558 | 55 / 0 | 58 / 33 |

Read this with care:

- It is a small test: six recordings, just under three hours. Only the first two rows say something
  about recordings Com-Cut has not met before.
- Comskip ran with one general settings file. Tuned per channel it would do better. It also knows nothing
  about padding, and in the two 1960s episodes the neighbouring programmes count as adverts.
- The 55 seconds are the first scene of the next programme, during which the station hid its logo. With
  the padding known, the same spot came out right (0.2 seconds).
- On the court show, one break ran 15 seconds into the programme, and the capture's first 21 seconds
  were taken for part of a break. Stations without a logo are the hardest case. "Ask To Skip" is the
  safer choice there.

## Limits

- Only tested on over-the-air recordings from the United States.
- Adverts without a logo change, black frames or silence around them can be missed.
- Without a station logo, a break can end some seconds too late, and more breaks are left as doubtful.
  A scene next to a break can be lost if it is exactly as long as an advert and has a clear pause on
  both sides.
- Breaks that shrink to a single advert are often missed.
- Captions are only read from transport streams (`.ts`), not from other containers.
- The new broadcast standard (ATSC 3) can only be judged by its picture: ffmpeg does not decode its sound.
- When a station hides its logo during the first scene of a programme, that scene can be taken for part
  of the break. Setting the padding correctly prevents most of this.

## Development

```bash
cd scanner && pip install -e ".[dev]" && pytest
```

[How it works](docs/how-it-works.md) explains the detection. The tests build their own recordings, so no
broadcast material is needed or included.

## Licence

[GPL-3.0](LICENSE)
