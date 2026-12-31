# How Com-Cut finds commercials

## One pass over the file

ffmpeg decodes the recording once. Three small streams come out: every frame at 128×72, one frame a
second at 384×216, and mono sound at 16 kHz. From those Com-Cut keeps a compact description, under
1 MB for a half-hour recording:

| Measured | How often | Why |
|---|---|---|
| Brightness, 95th-percentile brightness | every frame | black frames |
| Difference from the previous frame | every frame | cuts and editing pace |
| Colourfulness and average tint | every frame | how the show is graded |
| Empty border on each side | every frame | picture shape |
| Sound level | 100 times a second | silence, loudness |
| Audio channels | every second | stereo adverts in a 5.1 show |
| Audio fingerprint | 31 times a second | adverts that were heard before |
| Match with the station logo | every second | logo on or off |

Because this is stored, a recording never has to be decoded twice. When something new is learned, old
recordings are judged again in a fraction of a second.

## Real time, not frame counts

Antenna recordings have holes. When reception drops for two minutes, the frames before and after the
hole are neighbours in the file, and anything that counts frames is two minutes off from then on.
Damaged packets can also carry timestamps that are hours wrong. Com-Cut scans the timestamps first,
decodes around the bad ones, and places every frame on the broadcast's own clock.

## The logo

Nothing is set up per channel. Edges that stay in the same place and direction, in one of the four
corners, for much of the recording belong to the logo. Com-Cut also checks whether the match really
splits into "on" and "off". If it does not, the logo gets no say.

## Weighing the evidence

Each candidate moment (black, silence, a hard cut with a pause in the sound, a logo change) gets a
strength. Com-Cut then looks for the division into show and breaks that explains everything best. It
searches all of them exactly, using dynamic programming. A break is modelled as a chain of adverts:

- Adverts have standard lengths: 10, 15, 20, 30, 45, 60, 75, 90, 120 or 180 seconds. A match counts
  for a break, an odd length against it.
- A missing logo counts for a break, but for each advert only once. Stations also hide the logo for
  whole scenes after a break or during credits.
- A strong black-and-silent moment in the middle of what should be one advert counts against it.
- A signal that is common around it counts for less. In a quiet studio the sound drops out at nearly
  every cut, and some of those cuts are exactly thirty seconds apart by chance.
- Every break has a fixed cost, so weak hints alone never create one.

From the first answer Com-Cut learns the look of this show: its colours, loudness, pace and picture
shape inside and outside the breaks. Then it searches again, up to four rounds. Earlier episodes of
the same show help from the start.

## Audio heard before

Adverts repeat. Two airings of one advert give nearly the same fingerprint, even after different
encoding (the method is Haitsma and Kalker's, 2002). Audio that sat inside a break in another
recording is strong evidence for a break here. Audio that sat inside the show in another episode, such
as the theme tune, is evidence for the show. A new recording can therefore settle doubts about older ones.

## Confidence

The score of a break is how much better the best answer gets by including it. It is turned into a
percentage that ranks breaks sensibly; it is not a measured probability. Below the limit
(`COMCUT_MIN_CONFIDENCE`, 0.6) a break appears on the review page as doubtful and players never hear
about it. Watching an advert is a smaller problem than missing a scene.

## Padding

A recording that starts early holds the end of the previous programme. Programmes begin and end on
five-minute marks, so the time a file was finished shows how far it really reaches past them. If the
first programme ends before the scheduled start, it is marked up to where yours begins. The same goes
for what follows the scheduled end.
