# Ingestion plan (plan, not built)

How to build toward the [story model](story-model.md), starting from ingestion. It covers what each pass is
responsible for, what changes in clean, and the order of work.

## Approach: good enough by default, adjust by hand, opt into more

No pass has to get a story right first time. Every pass:

- **Is fast and mostly deterministic by default.** A model is used only where rules can't decide, and its answer is
  taken once, without retrying to reach perfect.
- **Says how sure it is.** A doubtful result goes to review, and the pass carries on.
- **Keeps hand adjustments.** A fix made on the Paragraph or Script page is pinned (`edited`), and reruns carry it over.
  That's how attribute behaves today, and every layer gets the same behaviour.
- **Offers specialised interpretations as opt-in tools.** You apply a tool to a paragraph, a range, a chapter or a whole
  story when the default reading isn't good enough. A tool previews, then writes hand edits.

The target is about 80% right with no attention, cheap fixes for the rest, and a tool when a whole story uses a habit
the defaults don't read.

## Responsibilities

| Pass | Responsible for | Not responsible for |
|---|---|---|
| **Ingest** (part of clean today) | decoding and mojibake (`ftfy`, done at take-in), paragraphs (`split_paragraphs`), quote repair (`quote_dialogue`), recognising known layouts and normalising them (script lines → quoted dialogue) | changing words |
| **Copy-edit** (the model part of clean today) | grammar and phrasing, e.g. for machine translation, plus the exclamation option | quoting, speakability, emphasis: none of these are its job any more |
| **Segment** | narration/dialogue spans, and (with v2) default marks from deterministic recognisers: stress, stutter, hyphen-chains, sounds | who speaks |
| **Attribute** | speaker, manner (and Chatterbox's delivery), tags dropped by rules first: labels, speech tags, exchanges, then the model for the rest, with context from the side indexes | rewriting text |
| **Side indexes** | context: chapter summaries, cast, exchanges, later scene state and the timeline. Derived, never written into the script | deciding anything |
| **Chunk** | performing the script on one engine: rendering or dropping marks, smoothing stutters, lower-casing stress capitals, the text plan; noting what it dropped | interpreting the text |
| **Tools** | opt-in interpretations at any scope, with a preview, writing pinned hand edits | running by default |

## Impact on clean

Clean splits in two:

1. **Ingest is deterministic, fast and always on.** It's what clean does before and around the model today, plus
   script-line recognition. Running it costs seconds, so a story is readable in the app straight away.
2. **Copy-edit is the model's rewrite, and it becomes optional.** It's a story option ("Copy-edit with the model",
   on for machine-translated text) and a tool you can apply to a paragraph, range or chapter. Its checks
   (`cleanup_problems`) and its review question stay. The retry stays too, but it's capped at one, as now, and it never
   blocks the pass.

Clean stops doing these, because they lose intent or belong to chunk:

- **Lower-casing emphasis capitals.** The capitals stay in the text, and chunk lower-cases them for Turbo (with v2, the
  Stress recogniser marks them first).
- **Shrinking stretched spellings and stammers.** These stay as written. Chunk already smooths stutters.
- **Quoting dialogue in whatever form it comes.** Ingest's deterministic quoting and the script-line normaliser do it,
  and copy-edit is told to keep quotes as they are.
- **Spelling out feet and inches.** This moves to chunk (`expand_units` already does it there).

Existing stories keep their cleaned text. Nothing re-cleans unless you ask.

## Order of work

Each phase is usable on its own and leaves today's audio unchanged unless you opt in.

0. **Measure.** Run ingest and segment over the samples and keep the output as golden files, so every later change
   shows up as a diff. Hand-label the speakers in the Holmes sample for attribution.
1. **Move the lossy steps to chunk.** Chunk lower-cases stress capitals, keeps smoothing stutters and spells out units.
   Turbo's chunk text must stay identical on existing stories, and that's the test. This needs no v2 yet.
2. **Split clean.** Ingest, with the deterministic steps and script lines (both the detector and the rewrite), always
   runs. Copy-edit becomes the option and the tool, and its prompt drops the jobs listed above.
3. **Attribution rules.** Script-line labels as speakers, exchanges with anchors and alternation (checked against the
   Holmes labels), and a first context builder: the chapter blurb, plus lines before and after.
4. **The tools surface.** An Apply tool menu on the Paragraph page with preview, scoped to a paragraph, range or
   chapter. Copy-edit, Script lines and Exchange are the first tools.
5. **Script v2.** The `format` record, the markup parser, recognisers in segment, the per-engine `renders` map, and
   Upgrade, as in [expressive script](expressive-script.md). Phases 1–4 have moved the lossy steps out of clean by
   then, so v2 is mostly about recording intent that's already preserved.
6. **More side indexes.** Scene state, then the timeline, read by the context builder.

## Decided

- Copy-edit is off by default. You turn it on per story, or apply it as a tool.
- A v1 story is read-only until it's upgraded.
- Format versions are built (see [expressive script](expressive-script.md#versions)): a story saved in a newer format
  is invisible to older code, so restoring an older commit to work on older stories is safe.

## Open questions

- Phase 2 changes the cleaned text for new stories only. Is a "re-ingest" of an existing story wanted, given that it
  renumbers paragraphs when script lines are found?
