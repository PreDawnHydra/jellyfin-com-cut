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

### The exams

Twice, a frozen version was scored once on channels it had never seen, with the breaks marked by eye
beforehand. It failed both times. The causes were fixed afterwards, so the "Now" column is not a blind
test.

**First exam**, five channels, half an hour each. Com-Cut trusted a missing station logo too much.

| Recording | Adverts | Exam, skipped / missed | Comskip | Now |
|---|---|---|---|---|
| Court talk, SD | 510 | 4.9 / 0.1 | 4.4 / 0 | 0 / 0.1 |
| Two 1970s sitcoms, SD | 572 | 28 / 0.3 | 58 / 0.1 | 8.9 / 0.3 |
| Live football, HD | 350 | 127 / 0.2 | 19 / 1.3 | 94 / 0.2 |
| Public television, HD, no adverts at all | 0 | 298 / 0 | 165 / 0 | 195 / 0 |
| Entertainment news, then a quiz, HD, no logo | 824 | 0 / 824 | 356 / 21 | 0 / 824 |

**Second exam**, six other channels, recorded more like a recorder does it. Only the programme itself
counts. The mark to reach was set before recording: at most 60 seconds skipped in all, at most 30 in any
one, and at most 10% of the adverts missed. Four of the six came out nearly perfect, but the live show
alone lost 60 seconds, because it came back from a break without its logo.

| Recording | Adverts | Exam, skipped / missed | Comskip | Now |
|---|---|---|---|---|
| Live holiday show, HD | 413 | 60 / 0 | 2.6 / 0.5 | 2.1 / 0 |
| Sketch comedy, SD | 581 | 0.8 / 0.1 | 13 / 136 | 0.8 / 0.1 |
| Western film, SD | 586 | 1.1 / 0.1 | 0.2 / 270 | 1.1 / 0.1 |
| Crime drama, SD | 375 | 0.2 / 0 | 0.2 / 0 | 0.2 / 0 |
| Children's public television, no adverts at all | 0 | 0.2 / 0 | 73 / 0 | 0.2 / 0 |
| Local news, HD, signal with some damage | 552 | 29 / 34 | 0 / 552 | 29 / 34 |
| **Together** | 2,506 | 91 / 35 | 89 / 958 | 33 / 35 |

The captures of the first exam run across the end of one programme into the next, which a recorder never
does. Cut the way a recorder makes them, one programme with a minute before and three after, they and
three of the captures below give fifteen recordings, which come to this in total:

| | Skipped | Missed, of 3,587 |
|---|---|---|
| The version of the first exam | 289 | 16 |
| The version of the second exam | 132 | 16 |
| Now | 106 | 16 |

Of those 106 seconds, 68 are the football opening. Public television comes out right.

### Recordings used for development

| Recording | Adverts | Com-Cut skipped / missed | Comskip skipped / missed |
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
  two 1960s episodes the neighbouring programmes count as adverts.
- The 55 seconds are the first scene of the next programme, during which the station hid its logo. With
  the padding known, the same spot came out right.

## Limits

- Only tested on over-the-air recordings from the United States.
- Adverts without a logo change, black frames or silence around them can be missed.
- Without a station logo, a break can end some seconds too late, and more breaks are left as doubtful.
  A scene next to a break can be lost if it is exactly as long as an advert and has a clear pause on
  both sides.
- Breaks that shrink to a single advert are often missed.
- Captions are only read from transport streams (`.ts`), not from other containers.
- The new broadcast standard (ATSC 3) can only be judged by its picture: ffmpeg does not decode its sound.
- An opening without the station logo can still be taken for part of a break, above all at the very start
  of a recording and in live programmes. Setting the padding correctly prevents most of this.
- A file with two different programmes in it can go wrong badly. Com-Cut expects one per recording.

## Development

```bash
cd scanner && pip install -e ".[dev]" && pytest
```

[How it works](docs/how-it-works.md) explains the detection. The tests build their own recordings, so no
broadcast material is needed or included.

## Licence

[GPL-3.0](LICENSE)
