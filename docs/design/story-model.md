# Story model (ideas, not planned)

Notes on how the pipeline's layers relate, and how to give its tools richer context without making the story itself
heavier. These notes frame the other specs ([expressive script](expressive-script.md), [exchanges](exchanges.md),
[script lines](script-lines.md), [speech cues](speech-cues.md), [chapters](chapters.md)). They aren't a plan of their
own.

## Principle: a light narrative, with side indexes

The narrative stays clean and light: the words, who says them, and how. Everything else that helps a tool understand a
point in the story lives in **side indexes**. A tool reads them for context, but they're never embedded in the
narrative records or in the passes.

| Layer | Role | Works on |
|---|---|---|
| Clean | process: extract, transform, load the source into speakable text | original → cleaned paragraphs |
| Segment and attribute, and the tools | manipulate and infer: split, mark, and say who and how | the script, including its inline markup |
| Chunk | translate: perform the script on one TTS engine, noting what it can't do | script → chunks for an engine |
| Side indexes | inform: the context the tools above read | derived from the script, never written into it |

A tool asks a context builder for "what's useful at paragraph N, within this budget", and gets back a selection from
the indexes. The tool doesn't know how the indexes are built, and the indexes don't know which tool asked.

## Indexes worth having

- **Chapter summaries:** blurb, beats and cast, fingerprinted. These exist, and the writer's "story so far" reads them.
- **Exchanges:** runs of untagged lines, their two people, and their anchors ([exchanges](exchanges.md)).
- **Scene state:** who's present (silent people included), where, and who's talking to whom.
- **Timeline:** where in story time each paragraph happens.
- **Cast:** names, aliases, and how each speaker talks. This exists.

## Two axes: discourse and story

The written order (chapter → paragraph → line) is the **discourse**. The order things happen in is the **story**.
Narratology keeps them apart, and so should the indexes:

- **The discourse tree** is the narrative itself, light as above. Chapters, paragraphs and lines are its levels, and
  the inline markup is its finest level.
- **The timeline** is a second index over that tree, not a second copy. Most paragraphs move story time forward. A
  flashback, a letter, a dream or a story told within the story opens a frame and later closes it, which makes a stack
  the timeline pushes and pops.

## State as a fold over deltas

A paragraph doesn't store its setting. It contributes only what changes at that point: someone enters, the scene moves,
time skips, a frame opens or closes. The state at any point is all the changes up to it, folded together.

- **Propagating** a change is recomputing forward from the edit. Snapshots at chapter boundaries bound how far that
  goes, and fingerprints show which snapshots are stale, as they do for chapter summaries now.
- **Bubbling up** is scope: what holds for every child of a node is the node's own property. A scene set entirely in
  the kitchen has the kitchen as its setting, and a paragraph only says something when it differs, the way a line
  inherits from everything above it.
- **Stored:** only the sparse things a person or model decided, the deltas and the pins. Everything else is computed.

## The hazard, and the remedy

Most changes are implicit, and a model has to infer them. In a fold, one wrong change corrupts everything after it,
which is the same failure as a slip spreading through an untagged exchange. The remedy is the same too:

- anchors where the text is explicit;
- review where inferences conflict;
- **pins**: hand-set state at a point, which the fold takes as given, so an error stops spreading there.

## What it could feed

- **Attribute:** who can be speaking is the scene state at that line, and turn-taking comes from the exchange.
- **Writer:** continuity, meaning where everyone is, what has happened, and what each character knows.
- **Checks:** a character speaking after leaving, or after dying; a time skip contradicting a later reference.
- **Audio:** the setting can suggest an effect (a cavern → `hall`, a phone call → `telephone`), and a flashback or
  dream frame its own treatment, the way voice changes work now.
