# StemDeck — bass fork

A fork of [StemDeck](https://github.com/stemdeckapp/stemdeck) aimed at one
player: the one who opened the app to work out a bass line.

Upstream StemDeck is unchanged in behaviour — everything here is additive, and
of ~3,400 added lines only about 40 touch existing files. This is a fork rather
than a patch because it is opinionated about one instrument.

Licensed Apache 2.0, like upstream. **Files modified from upstream:**
`app/api/router.py`, `static/index.html`, `static/js/main.js`,
`static/js/player.js`, `static/js/audioEngine.js`,
`static/js/chunkedAudioEngine.js`, `static/js/i18n.js`, `static/css/daw.css`.
Everything else listed below is new.

Branch: `feature/bass-tab-and-logic-export`

---

## Shipped

### Bass TAB
Transcribes the separated bass stem and shows it as tablature that scrolls past
a fixed playhead while the track plays.

- `app/pipeline/bass_tab.py` — pYIN pitch track, median-filtered *before*
  rounding (rounding first turns one wobbled note into alternating semitones),
  notes split at detected onsets (without which a root played eight times is
  one long note), octave-error repair, and a Viterbi fingering solver that
  keeps the hand in position instead of chasing the lowest fret.
- `GET /api/jobs/{id}/bass-tab.json` — notes with times, string/fret, bar
  lines. Cached as `stems/bass-tab.json`; `?refresh=true` re-runs it.
- `GET /api/jobs/{id}/bass-tab.txt` — ASCII tab barred off the beat grid, with
  bar numbers, timestamps and section banners so you can find your place.
- The switch is the **TAB** chip on the Bass lane in the mixer, reverse-filled
  in that lane's colour.

Known limits: it is a machine transcription of a machine separation. Roots and
steady lines come through; fast fills, ghost notes and slides do not. Dead
notes arrive as pitches. Check anything before you learn it.

### Guitar TAB
The same view and the same text export for the guitar stem, from the **TAB**
chip on the Guitar lane.

- `app/pipeline/guitar_worker.py` — the notes, from Spotify's Basic Pitch run
  as a separate process. pYIN hears one note at a time, so it cannot do chords.
  The engine is vendored in `app/_vendor/transcribe`;
  nothing is added to `uv.lock`.
- `app/pipeline/guitar_tab.py` — the bass solver's idea extended to chords:
  one note a string, within the reach of one hand and four fingers, barres
  included.
- `GET /api/jobs/{id}/guitar-tab.json` and `.txt`, with `tuning` and `capo`.
  `style` is `picked` or `strummed`: strummed finds the strokes first and
  writes every string that sounds in each, which fast strumming needs and an
  arpeggio does not want.
  A tuning is one of the presets or six typed notes (`custom:D G D G B D`).
  Only the notes are cached (`stems/guitar-notes.json`), so changing the tuning
  or correcting the beat grid does not transcribe again.

A recording off concert pitch is shifted to it before listening, by asking the
model at which shift it hears best. A song a quarter-tone out was all but
unreadable without it. The view says how far out the recording is.

When the beat grid has no bars, beat one is worked out from where the chords
change (4/4 only), and left alone when that is not clear. Set the bars in the
grid editor to overrule it.

Tried and left out: guessing the tuning. It finds open tunings well, but on
made-up songs in standard it was wrong about as often as right.

Known limits: two guitars share one stem, and distortion adds notes that were
not played. No bends, slides or hammer-ons. Not on Intel Macs, which have no
onnxruntime. The Logic export does not carry the guitar's notes yet.

### Bass view
A panel under the lanes, its height dragged and remembered.

- **Left third** — the neck. Nut of bone with the strings seated in their
  slots, gauged strings that vibrate when struck (decaying from the attack,
  moving only between the fretted point and the bridge), inlays and position
  numbering, the sounding note filled and the next few outlined so the hand
  knows where it is going. Rotates in quarter turns. **Close-up** shows six
  frets at a readable size and slides along with the hand; on for guitar, off
  for bass, remembered for each. The guitar neck lies across the view above the
  tab, nut on the left and thin string on top like the tab, with twelve frets
  in close-up; **Rotate** stands it up beside the tab instead.
- **Right two thirds** — the bass waveform with the tab directly beneath it on
  one time axis. Wheel across to move through the song, ctrl/cmd to zoom, drag
  to scrub. It follows the playhead until you drag away, then stays put until
  **Follow** is pressed.

### Export for Logic
`GET /api/jobs/{id}/logic-export.zip` builds a session Logic opens in one go:

- a Type-1 MIDI file whose tempo map is the job's own beat grid — one tempo
  event per beat, so bars track a human band instead of drifting — plus time
  signatures, section markers, and one named track per stem with a General MIDI
  program;
- the bass track carrying the transcribed line, aligned to the audio to under a
  millisecond (`tests/test_logic_export.py` parses the bytes back and pins it);
- the WAV stems in `Audio/`, all starting at 00:00:00;
- the ASCII tab and a README with the import steps.

### Doubled lanes with effects
Any lane can be doubled: a post-fader send that lands on a *different* semitone
bus. Because the pitch worklet already runs one stage per semitone for the
transpose feature, a harmony is a connection rather than a pitch shifter, and
it stays sample-locked because it is the same signal. Mute, solo and the fader
carry to the double for free.

- Harmonies from −6 to +6 semitones (the worklet's range — a fifth *above* is
  out of reach, so the button offers the fifth below, which is the same pitch
  class an octave down).
- An ordered *chain* of effects per double — as many as you like, in the order
  you add them, two of the same kind if that is what it takes: chorus (a short
  delay wobbled by an LFO — this is where "slight detune" lives, since the
  buses are whole semitones), delay with feedback, reverb (a tail generated
  from decaying noise, with size and damping), growl (tanh shaper blended
  against dry), a resonant low-pass filter, and a three-band EQ with a
  sweepable mid.
- The controls live in one rack at the bottom of the window with a tab per
  doubled lane, so nothing hides under the fold of the mixer's scroll strip. Its
  header carries two separate controls, because they are two different things:
  **collapse** (▾) shrinks the rack to a strip and the effects keep playing;
  **close** (×) switches every double off, keeping the chains. It shares the
  column with the mixer and the bass view, so it is bounded and its body
  scrolls, and the mixer is guaranteed a strip no matter what is open below
  it.
- A chain survives being switched off. The chip is a switch, not a delete: the
  description of the chain (interval, level, every effect and its settings) is
  written down as you build it and replayed when you switch it back on, kept per
  track so two songs do not inherit each other's effects. That is also why there
  is no Save button -- there is no moment at which the rack holds something that
  is not already written down. A lane that is off with a chain waiting shows a
  dashed chip.
- **Export Mix → Include FX** renders the mix in the browser, through the same
  audio graph you are listening to, so doubles, harmonies and effects are in the
  file. Leave it unticked and the export is the server's, rendered from the raw
  stems, which is faster and exactly what it always was -- both are there
  because both are wanted. WAV is written in the page; the other formats are
  posted to `/api/jobs/{id}/encode.{ext}` purely so ffmpeg can encode them.
  `static/js/wetExport.js` builds the offline graph out of `laneDouble`'s own
  `buildChain`, so there is no second implementation of the effects to drift.
- `static/js/laneDouble.js` is shared by both audio engines, which have the
  same topology; `static/js/fxrack.js` is the UI.

### Paste a Spotify link

Spotify audio is decoded inside a DRM pipeline: there is no PCM to read, so
there is nothing to separate, no waveform to draw and no pitch to track. Their
Developer Terms also prohibit derivative works of Spotify content (§IV.2.1) and
limit what may be stored to metadata and cover art (§IV.3.1/3.2). So a Spotify
link is used for the one thing a link is actually good for: saying *which
song*.

- Paste `open.spotify.com/track/...` (or a `spotify:track:` URI) into the same
  box that takes a YouTube link. StemDeck reads the track's metadata, hands the
  artist and title to the search it already runs, picks the result most likely
  to be the same recording, and imports that. About a second and a half before
  the job is queued.
- The answer comes back with the job id, so the library shows the recording it
  actually queued rather than the link you pasted.
- Matching is scored, not first-hit: duration within a second or two of the
  master, the artist's name on the channel, YouTube's auto-generated
  `<Artist> - Topic` uploads preferred, live/cover/karaoke/lyric versions
  pushed down unless the Spotify title says live too. Below a floor it refuses
  and tells you to search instead, because importing the wrong song costs five
  minutes of separation.
- Settings → Spotify link matching takes a free client ID and secret
  (developer.spotify.com/dashboard). With them the Web API supplies the artist
  and the exact length, which is what tells two versions of one song apart;
  without them the public oEmbed endpoint gives a title only, and the UI says
  so. Client credentials — no Spotify account is involved and no user data is
  read.
- `app/pipeline/spotify.py`, with `tests/test_spotify_link.py` covering the
  link shapes and the ranking.

### Renaming a track

Double-click the track name in the studio. The name is written to the registry
*and* to the job's `metadata.json`, because the latter is what a restart
rebuilds the library from -- writing only the first means the name reverts on
the next launch. `PATCH /api/jobs/{id}`.

This also gives "Recovered track abc123" somewhere to go: that placeholder is
what the registry falls back to when a job's stems are on disk but its metadata
was never written, which happens if the process dies in the window between the
two.

---

### Follow what Spotify is playing

[Spotify Soloist](https://developer.spotify.com/documentation/soloist) is
Spotify's own headless Connect receiver. Started with `--ws` it publishes
playback events on a local WebSocket: what is playing, whether it is playing,
and where the playhead is. Metadata, not audio — Soloist plays to your speakers
exactly as it always did, and StemDeck plays its own stems, which came from a
source it was allowed to download.

- Point Settings → Follow Spotify Soloist at its address (`127.0.0.1:9090`, or
  a Pi on the network). Start a song anywhere — phone, desktop, another room —
  and if that recording is already separated here, a chip offers it.
- **Open** puts it in the studio with the playhead at the same place Spotify
  is, and paused: two copies of one song playing at once helps nobody. Pause
  Spotify, hit play, and the tab is exactly where your ears were.
- **Follow** does that automatically as tracks change.
- When the song is *not* in the library the chip offers **Separate** instead,
  which sends the `spotify:track:` URI down the paste-a-link path above.
- Matching is strict: Soloist reports the track's exact length, two copies of
  one recording agree on it to within a second, and below the floor the chip
  says nothing rather than yanking the studio to a song you are not listening
  to. The artist comes from the Web API when credentials are configured.
- The playhead is interpolated in the browser from the anchor Soloist gives
  (position, the clock reading it was true at, the rate), so this is a request
  every few seconds rather than a firehose.
- `app/pipeline/soloist.py` + `app/api/soloist.py` + `static/js/soloist.js`,
  with `tests/test_soloist.py` running a stand-in Soloist over a real
  WebSocket and `tests/js/soloist-clock.test.mjs` on the interpolation.

---

## Next

Roughly in the order a bass player would miss them.

1. **Loop a phrase from the tab** — drag across the tab to set the loop region.
2. **Tuning and string count for the bass** — drop D, E♭, 5-string. The guitar
   has the controls and the per-song setting; the bass solver still reads its
   strings from module constants.
3. **Chords above the staff** — the bass gives the root per beat and a chroma
   analysis of the guitar and piano stems gives the quality. The single best
   "where am I" anchor still missing from the printed tab.
4. **Notation** — a stave above the tab for people who read.
5. **Techniques** — slides, hammer-ons and pull-offs are visible in the pYIN
   contour between segments already.
6. **Print / PDF** — page-laid-out tab with bar numbers and section names.
7. **Confidence shading** — dim the notes the tracker was unsure about rather
   than presenting every note with equal authority.
8. **Scale-aware harmony** — a flat +4 semitones is a major third on every
   note, which clashes the moment the tune leaves the tonic. Doing it properly
   means a pitch track of the doubled stem (the same pYIN used for the bass)
   and crossfading between buses at note boundaries, where the switch is
   masked. A humanise control belongs here too.
9. **Guitar notes in the Logic export** — the transcription exists; the export
   only writes the bass line.
10. **MusicXML / Guitar Pro export** — so the transcription can leave the app.
11. **Live input** — bass is monophonic, which is the whole ballgame: real-time
    YIN in an AudioWorklet, ~20–30 ms, feeding the fretboard renderer that
    already exists. Following *the recording* while you play — knowing where
    you are so it can tell you what you missed — is the properly hard version.

---

## Working on it

```
./run.sh start          # http://localhost:8000
RELOAD=1 ./run.sh restart   # auto-reload while editing Python
python -m pytest tests/test_bass_tab.py tests/test_guitar_tab.py tests/test_logic_export.py
```

Two tests are what prove the fork still hangs together: one that the fingering
stays in position and the printed tab bars correctly, one that the exported
MIDI lands each note on the second it was heard at. Keep both green.

Merging from upstream should stay cheap — the touched files are listed at the
top, and the additions are in new modules.
