# Expressive script (spec, not built)

Writers use typography to say how a line sounds: capitals for stress, hyphen-chains for a rushed aside, broken-up
words for a stutter, and tags like "confessed" for manner. This spec makes the **script**
record that intent as signals, and makes **chunking** turn those signals into whatever the engine can perform. Anything
the engine can't perform is dropped there, and the chunk notes what was dropped.

It works as a set of targeted **tools** you apply where a story needs them, not as one smarter clean.

## The two layers

| Layer | Holds | Engine-specific? |
|---|---|---|
| Script (`AttributedSpan`) | who says what and how: speaker, manner (and Chatterbox's delivery for it), and marks on the words (stress, pace, stutter, pauses, sounds) | no |
| Chunk (`Chunk`) | the text one TTS call is sent, in the engine's syntax, and the marks that were dropped | yes, through its `TextPlan` |

The rule: **lose intent at chunking, never earlier.** Today some of it is lost at clean, before the script exists:

- The clean prompt says "words in capitals for emphasis become normal case", so "BELIEVE" reaches the script as
  "believe", and the stress is gone for good.
- It shrinks stretched spellings ("Nooooo" → "Nooo") and stammers, so their shape is gone too.
- Attribute folds "confessed", "whispered hoarsely" and "murmured" into one of eight deliveries. The words themselves
  are gone, unless the tag is kept as narration.
- `smooth_stutters` and `sound_tags` already run at chunk time, which is the right layer. They're the model for the
  rest.

## Script: what a span records

### Words with marks

A span's `text` carries a small, closed inline markup. Each mark says what the writer meant. Chunking decides what to
do with it.

| Mark | Written as | From source like |
|---|---|---|
| Stress | `<em>believe</em>` | `BELIEVE`, `*believe*`, `_believe_` |
| Pace | `<fast>my lord the carriage waits</fast>`, `<slow>…</slow>` | `my-lord-the-carriage-waits`, `s l o w l y` |
| Stutter | `<stutter n="3">where</stutter>` | `W W Where`, `w-w-where`, `Wh... wha... wh... where` |
| Stretch | `<stretch>no</stretch>` | `Nooooooo` |
| Pause | `…` and `—` as written | `Well... I`, `I—` |
| Sound | `[sigh]`, `[laugh]` (the existing event tags) | `*sighs*`, `hahaha` |

Decided: inline markup, not character ranges. Ranges stored apart from the text break on every text edit. Markup parses
into a small tree, so a tool or an edit changes a mark inside the tree and writes it back, and the words and their marks
can't drift apart. Unknown tags are refused with the list of known ones. The span's `source` keeps the original text,
as it does now.

### Span fields

- `manner: str` holds how the line is said, in the writer's own words: "confessed", "asked, puzzled", "whispered
  hoarsely". This is the script's statement of how, and it doesn't depend on the engine. It's the cue from
  [speech cues](speech-cues.md), and both proposals share the one field.
- How a manner is performed is up to the engine. For Chatterbox, performing a manner means picking a delivery clip, so
  `delivery` (the closed list: `neutral`, `curious`, `angry`…) is Chatterbox's reading of the manner. Attribute picks
  it from the manner and you can override it on the line, as now. It stays on the span for now, because the voice
  clip previews and the cast's clip coverage read it there. Strictly, it belongs to the chunk, and it moves there if a
  second engine arrives with its own reading.

### The examples, through the script

| Source | Script span |
|---|---|
| `that impressive, my-lord-the-carriage-waits look` (*My Man Jeeves*) | narration: `that impressive, <fast>my lord the carriage waits</fast> look` |
| `"Would you BELIEVE it?!"` | `Would you <em>believe</em> it?!`, delivery `excited` |
| `"Wh... wha... wh... where?"` | `<stutter n="3">where</stutter>?` |
| `"W W Where are you going T Tom?"` | `<stutter n="2">Where</stutter> are you going <stutter n="1">Tom</stutter>?` |
| `"I think you've lost me, Hugh," Tom confessed.` | speaker Tom, `I think you've lost me, Hugh,`, manner "confessed", delivery `tender`; the tag span dropped |

## Chunks: rendering marks for an engine

`TextPlan` gains a `renders` map saying, for each mark, how this engine performs it: `native` (its own syntax),
`approximate` (a stated rewrite), or `drop`. Chunking applies that map, and the chunk records each dropped mark
(`dropped: ["stress on 'believe'", "fast: 'my lord…waits'"]`). The Chunks tab and the Paragraph page show the
dropped list as a muted note. A list there tells you an engine change would gain something.

Chatterbox Turbo, to start:

| Mark | Turbo |
|---|---|
| Sound | native: the event tag, as now |
| Stress | drop. The word goes out lower-case, because capitals risk being spelled out. |
| Pace | drop. The hyphens become spaces, so it reads as words instead of one long token. |
| Stutter | approximate: `wha… wha… what` (the word's first syllable repeated n times, with pauses). A `smooth` option sends the whole word, as `smooth_stutters` does now. |
| Stretch | approximate: the word with its vowel doubled once, as now |
| Pause | native: punctuation |

An engine that takes SSML would map stress to `<emphasis>`, pace to `<prosody rate>` and pause to `<break>`, with no
other changes. Approximations stay few and named. The aim is to say plainly what got dropped, not to fake marks the
engine can't perform.

## Tools

Each tool targets one writing habit. It finds matches, previews what it would change, and applies changes only where you
accept them. It runs deterministically where it can and asks llama only where it must.

| Tool | Finds | Writes |
|---|---|---|
| Stress | capitals, `*x*`, `_x_` in the original, even where clean lower-cased them | `<em>` |
| Stutters | `W W Where`, `w-w-where`, `Wh... wha... where`, `T Tom` (fragments that open the next word) | `<stutter>` |
| Rushed asides | chains of 4+ hyphenated words | `<fast>`, hyphens to spaces |
| Speech tags | tags around dialogue (the existing `_read_tag` rules, plus the model for the rest) | `manner`, the tag span dropped ([speech cues](speech-cues.md)) |
| Script lines | `Name: line` stretches ([script lines](script-lines.md)) | quoted dialogue with its speaker |

Where they run:

- **Paragraph page:** an **Apply tool** menu. You pick a tool and see the preview, then Apply runs Clean → Segment →
  Attribute for that paragraph, with the tool's changes kept as hand edits (`edited`, so a later re-attribute
  carries them over).
- **Clean tab and the Chapters row:** the same tools over a selection or a chapter, for a story that uses one habit
  throughout.

Later, a router model could classify each paragraph and suggest tools. The tools stay the unit of work, so the router
only ever recommends; it never rewrites.

## Attribution output

The attribute model's per-span reply grows from `speaker, delivery, tags, action, rewrite` to also include `manner`
(the exact words from the text), with `delivery` picked from it. Marks stay deterministic. The model isn't asked to write
markup, which keeps its reply checkable against the text.

## Changes outside the new code

- The clean prompt stops flattening capitals and stretched spellings. It keeps them as written, and the tools or
  chunking deal with them.
- `smooth_stutters`, `sound_tags` and `drop_spoken_symbols` move behind the `renders` map, so they become Turbo's rules
  rather than everyone's.

## Versions

Markup is a v2 of the script, not an overlay on v1. A v2 span's text is the line with its marks, and nothing about how
it's said is left in side fields.

### What v1 has now

There's no version number. Compatibility is handled at read time: before-validators map retired values
(`RETIRED_DELIVERIES`, `_without_generated`), and the move to SQLite imported the old files once and moved them to
`pre-sqlite/`. Sounds already show the overlay pattern v2 replaces:

- `tags` and `end_tags` on a dialogue span hold one event tag each, before or after the line. They're set three ways:
  - the attribute model's `tags`;
  - the rules reading a sound verb in a tag ("she sighed" leading into the quote goes before it, after the quote goes
    after);
  - the Script line's sound chip, which marks the line `edited` and refuses narration.
- Sounds written in the line ("*sighs*", "hahaha") are never stored. `sound_tags` turns them into tags at chunk time,
  so the Script tab never shows them as sounds.
- Chunking puts `tags` in front of the first sentence and `end_tags` after the last.

### Strategy (decided): an explicit, verified, one-way upgrade

- **The version lives in the story** (built). The `format.json` record in `story.db` holds `{"version": n}`, and a
  story without it is v1. `import_story` and `new_branch` write the current version (`STORY_FORMAT_VERSION`), and
  branches upgrade with their parent. A story whose version is newer than the code knows, or whose record can't be
  read, is left out of every list, and `story_at` refuses to open it. So from this commit on, an older checkout can
  open and edit the stories it understands and can't touch newer ones. Only `{"version": n}` is promised to stay, so
  later formats may add to the record, but they must keep that field.
- **One pipeline.** The code runs v2 only. v1 survives as a reader in a `legacy` module: the v1 record models and the
  v1 → v2 conversion, with no passes. A v1 story opens read-only, with a banner offering Upgrade. Nothing runs on it
  until it's upgraded, so v1 data is never written by v2 code.
- **The upgrade is explicit and backed up.** `story.db` is copied to `story.v1.db` first (a storage-tab "history" kind,
  offered for deletion once you're happy), then every record is converted in one transaction.
- **The conversion is lossless:**
  - `tags` and `end_tags` become `[sigh]` marks at the start and end of the text;
  - written sounds become marks, which also makes them visible on the Script tab;
  - `delivery` stays as it is, and `manner` starts empty;
  - `edited` and every hand edit carry over.
- **The upgrade is render-neutral.** The upgrade chunks the story with v2 and compares the result with the stored v1
  chunk plan, chunk by chunk. Audio is keyed by chunk text and voice, so identical chunks keep their rendered audio. If
  any chunk text differs, the upgrade lists those paragraphs and asks before committing, because they'd re-render.
  The same comparison is step 1's regression test, run over every story in `work/`.
- **Later formats follow the same path:** bump `format`, add a converter to `legacy`, and back up before converting.

### Not chosen: keeping v1 running beside v2

A per-story switch between two pipelines would never touch a v1 story. But every pass, view and test would branch on
the version, and every later fix would have to be made twice. Because the upgrade is backed up and verified, that cost
buys nothing.

## Steps

1. The markup parser and validator, the `renders` map, and the dropped list on chunks. Turbo's rules give the same
   chunk text for every current story, which gives a regression test.
2. The `format` record, the `legacy` reader and converter, the read-only v1 banner, and Upgrade with its backup and
   chunk comparison.
3. Stop flattening in clean. Add the Stress and Stutters tools, the deterministic ones, on the Paragraph page.
4. `manner`, together with speech cues, and the model's reply carrying it.
5. The Rushed asides tool.

## Open questions

- Turbo can say a stutter as written (`wha… wha… what`) or smoothed to the word (`what`), as `smooth_stutters` does
  today. Is that one rule for every story, a story option, or a speaker option, for a character whose stutter is part
  of who they are?

## Ideas, not planned

- **Lines said together.** `"Yes, go on." Ann and Tom chorused.` could become one line spoken by both voices at the
  same moment: the script would hold several speakers, there would be a chunk per voice, and assembly would lay them
  over each other a few tens of milliseconds apart. This needs a speaker list on spans and overlap in assembly, so
  for now the first speaker reads it and the manner keeps "chorused".
