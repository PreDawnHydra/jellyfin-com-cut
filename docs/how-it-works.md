# How Com-Cut finds commercials

## One pass over the file

ffmpeg decodes the recording once. Three small streams come out: every frame at 128×72, one frame a
second at 384×216, and mono sound at 16 kHz. From those Com-Cut keeps a compact description, under
1 MB for a half-hour recording:

| Measured | How often | Why |
|---|---|---|
| Brightness, 95th-percentile brightness | every frame | black frames |
| Difference from the previous frame | every frame | cuts and editing pace |
| Colorfulness and average tint | every frame | how the show is graded |
| Empty border on each side | every frame | picture shape |
| Sound level | 100 times a second | silence, loudness |
| Audio channels | every second | stereo ads in a 5.1 show |
| Audio fingerprint | 31 times a second | ads that were heard before |
| Match with the station logo | every second | logo on or off |
| Captions: none, or in which style | every second | ads without captions, or in another style |
| Channel, from the broadcast itself | once | one logo for all shows of a channel |

The text of the captions is not kept.

Because this is stored, a recording never has to be decoded twice. When something new is learned, old
recordings are judged again in a fraction of a second.

## Real time, not frame counts

Antenna recordings have holes. When reception drops for two minutes, the frames before and after the
hole are neighbors in the file, and anything that counts frames is two minutes off from then on.
Damaged packets can also carry timestamps that are hours wrong. Com-Cut scans the timestamps first,
decodes around the bad ones, and places every frame on the broadcast's own clock.

## The logo

Nothing is set up per channel. Edges that stay in the same place and direction, in one of the four
corners, for much of the recording belong to the logo. Com-Cut also checks whether the match really
splits into "on" and "off". If it does not, the logo gets no say.

## Weighing the evidence

Each candidate moment (black, silence, a hard cut with a pause in the sound, a logo change) gets a
strength. Com-Cut then looks for the division into show and breaks that explains everything best. It
searches all of them exactly, using dynamic programming. A break is modeled as a chain of ads:

- Ads have standard lengths: 10, 15, 20, 30, 45, 60, 75, 90, 120 or 180 seconds. A match counts
  for a break by how unlikely it is as a coincidence. Among many cuts some are bound to be thirty
  seconds apart; among a few it means something.
- A missing logo counts for a break, but one hidden stretch is one observation, however many scenes are
  in it. Stations also hide the logo for openings, credits and sponsors.
- Where the logo comes back says more. After ads it returns with the show, right at a clear moment.
  When it returns in the middle of a scene, the show had hidden it.
- A piece of "show" between two breaks that never shows the logo is probably not the show.
- A stretch that shows the logo most of the time is no ad.
- Captions that stop count for a break. So does a change of style, such as from rolling lines to
  complete ones. How much is counted in each recording: on some channels a tenth of the ads are
  captioned like the show, on others four fifths.
- A strong black-and-silent moment in the middle of what should be one ad counts against it.
- A signal that is common around it counts for less. In a quiet studio the sound drops out at nearly
  every cut, and some of those cuts are exactly thirty seconds apart by chance.
- Every break has a fixed cost, so weak hints alone never create one. Where no logo vouches for a
  break, every second of it costs something as well, because losing a scene is worse than seeing an
  ad.
- The search may end up nearly undecided about the outer part of a break. If that part is not as long as
  an ad, and the break can end just as clearly without it, it stays in. This is checked last, and it
  never makes the rest of the break look surer.

From the first answer Com-Cut learns the look of this show: its colors, loudness, pace and picture
shape inside and outside the breaks. Then it searches again, up to four rounds. Earlier episodes of
the same show help from the start.

A break may not testify about itself. What ads look like is learned from the other breaks, and what
the show looks like from parts at least five minutes away. Otherwise one scene taken for an ad
would become the proof that it is one.

## Audio heard before

Ads repeat. Two airings of one ad give nearly the same fingerprint, even after different
encoding (the method is Haitsma and Kalker's, 2002). Audio that sat inside a break in another
recording is strong evidence for a break here. Audio that sat inside the show in another episode, such
as the theme tune, is evidence for the show. A new recording can therefore settle doubts about older ones.

## Confidence

The score of a break is how much better the best answer gets by including it. From that, Com-Cut takes
off what luck would score: it shuffles the moments of the recording a dozen times and looks for the
best break in each. What is left is turned into a percentage that ranks breaks sensibly; it is not a
measured probability. Below the limit (`COMCUT_MIN_CONFIDENCE`, 0.6) a break appears on the review
page as doubtful and players never hear about it.

There is one more brake: if more than half of a recording would be commercials and no station logo
confirms it, show and ads were probably mixed up. Then all its breaks become doubtful.

## Padding

A recording that starts early holds the end of the previous program. Programs begin and end on
five-minute marks, so the time a file was finished shows how far it really reaches past them. If the
first program ends before the scheduled start, it is marked up to where yours begins. The same goes
for what follows the scheduled end.

## Playback

Browsers cannot play broadcast video (MPEG-2 and AC-3). The scanner converts it to H.264 and AAC while it is
being watched, from the point the viewer selects, in pieces that are appended to one continuous stream.
Nothing is prepared or stored apart from a filmstrip with one picture every ten seconds. Breaks are not
converted when they are skipped.

## Deleting breaks

The parts to keep are copied packet by packet into a new file next to the original. Each part starts at the
last keyframe at or before the end of a break, so that nothing of the program is lost, and sound that belongs
to the break is dropped at the join. Then the new file is analyzed completely, and brightness and sound are
compared with the original for every part. Only if all of them match does the new file take the place of the
original, in one step. If the original changed in the meantime, or anything fails, it stays as it was.

The new file keeps the owner, permissions and date of the original (five seconds later, so that Jellyfin reads
it again).

## Accounts

Accounts are kept in a database of their own, `/data/accounts.db`. Passwords are stored as scrypt hashes and
sessions as hashes of their tokens, so neither can be read from the file. After five wrong passwords for a
name from one address, sign-in for that name pauses there for 30 seconds, and longer with every further one, up
to five minutes.

These addresses answer without signing in, because the plugin and Docker's health check use them:

| Address | Gives or takes |
|---|---|
| `GET /api/status` | Version and number of recordings |
| `GET /api/segments` | The breaks of a recording, by file name |
| `GET /api/changes` | Which recordings changed, by file name |
| `PUT /api/padding` | The padding set in Jellyfin |

Everything else needs a session with the right role.

## When television changes

Three things keep Com-Cut from getting worse unnoticed.

**New ad lengths.** Lengths between clear cuts inside certain breaks are collected from the newest 60
recordings. One that turns up at least eight times in four or more recordings, and stands out from the
lengths around it, joins the standard ones. When it goes out of use it is forgotten.

**Each channel against its own past.** The last three recordings of a channel are compared with the
thirty before. Less than half the usual share of commercials, more than twice as much, doubt where
there was none, or a logo or captions that are gone: each of these puts a notice on the web interface
and in the log. A single recording without any break is mentioned if nearly all others have some.

**Your corrections are the exam.** For every corrected recording Com-Cut notes how the automatic
answer compares with yours, per version. A lost second of show weighs three times as much as a second
of commercials left in. `comcut exam` runs the test before an update, and the web interface reports a
version that did worse afterwards.
