# Ingestion work

Tracks the features from the [ingestion plan](ingestion-plan.md), in the order the plan builds them. Each feature names
its spec and the check that says it's done. Each phase is usable on its own and leaves existing audio unchanged unless
you opt in.

Specs: [ingestion plan](ingestion-plan.md) · [story model](story-model.md) · [script lines](script-lines.md) ·
[exchanges](exchanges.md) · [expressive script](expressive-script.md) · [speech cues](speech-cues.md) (on
`feat/speech-cues`). Samples: `tests/samples/ingestion/`.

## Done

- [x] **Story format version.** `format.json` holds `{"version": n}`, and a story saved in a newer or unreadable
  format is hidden and refuses to open (26c7dcc, on `main`).

## Phase 0: measure

- [x] **Golden ingest output.** `tests/test_samples.py` runs each sample through paragraph splitting, quote repair and
  segment, and compares the result with `golden/<sample>.txt`. Rerun with `UPDATE_GOLDEN=1` to accept a change after
  reading the diff.
- [x] **Holmes speaker labels.** All 71 lines are labelled in `labels/holmes-untagged-exchanges.tsv`, the cast is in
  `.cast.json` beside it, and `python -m story_speak.tools.score_attribution <sample> --work <new folder>` scores a
  run. It needs llama. **Baseline (qwen3.5): 27 of 71 wrong.**
  - In the Holmes and the King exchange, 15 of Holmes's bare lines go to the King. The run collapses onto one speaker
    instead of alternating.
  - In the Holmes and Miss Sutherland exchange, parity flips partway through, and 3 lines go to the narrator.
  - The first line after the excerpt's scene break goes to the King, because no context names Holmes there.

- [x] **Playground** (`/debug/playground`, `tools/playground.py`). Original → clean → segment → attribute → chunk one
  step at a time, each box editable, with the model where the pass uses it (copy-edit, attribute's labels and
  classifier) or the rules alone. Loads a case from a story's segment paragraphs. Nothing is saved.

## Phase 1: lossy steps move to chunk

- [x] **Stress capitals lower-cased at chunk.** `soften_capitals` lower-cases capitalised words in narration and
  dialogue (`BELIEVE`, `WON'T`, `COME BACK HERE`), keeping a sentence's first capital. Initialisms of up to three letters
  that aren't everyday words (FBI, UN, OK), Roman numerals and `I` stay as written. This also covers the todo item on
  stories that SHOUT IN CAPITALS FOR A WHILE.
- [x] **Units and feet/inches at chunk only.** `expand_units` already spells out feet/inch marks and m/g/s, which is
  the only unit job the clean prompt does ("8'" → "8 feet"), so the prompt can drop it in phase 2.
- [x] **Unchanged chunk text.** Run on the real stories; the differences were fine. `python -m story_speak.tools.chunk_diff [story …]` chunks each story's script again
  and lists the paragraphs whose chunk text would change. It writes nothing, and it skips paragraphs that are already
  stale. *Done when:* it's run on the real stories and every difference is understood. A difference means that
  paragraph re-renders.

## Phase 2: clean splits into ingest and copy-edit

- [x] **Ingest step.** `cleanup.ingest` gives a script line its label and quoted speech, and any other paragraph its
  repaired quotes, with no model. Clean uses it for every script line, and for every paragraph when copy-edit is off.
  `Story.original_paragraphs()` is the one place the original is split: clean, chapter ranges, chapter suggestions and
  summaries all read it.
- [x] **Script-line detector** (`text/script_lines.py`). It handles:
  - the colon, dash and block forms;
  - inline labels in capitals followed by a period or a `[direction]` (Shaw);
  - a label alone over its speech (Wilde), or over indented verse (Joyce);
  - `(…)`, `[…]` and `_(…)_` directions, standing alone or opening a speech.

  A run needs two lines and a speaker who speaks twice, and one prose paragraph between two lines stays in it. Known
  non-speaker words are left out (Note, Chapter, Dear…). The script samples read as lines, and the prose samples split
  exactly as before.
- [x] **Script-line normaliser.** `ScriptLine.quoted()` → `Beth (quietly): "Hello"`, one paragraph per line.
- [x] **Copy-edit as an option.** `CleanOptions.copy_edit` and `script_lines` default to how stories from before them
  were cleaned (copy-edit on, script lines off), so existing stories keep their paragraphs. `import_story` writes
  `NEW_STORY_CLEAN_OPTIONS` (copy-edit off, script lines on). The prompt no longer lower-cases capitals, shrinks
  stretched spellings and stammers, or spells out feet and inches. It keeps quoting unmarked dialogue, since that isn't
  lossy and machine-translated dash-dialogue needs it. Script lines never go to the model.
- [ ] **Clean tab.** Done: the Copy-edit and Read script lines options. Still to do: a `script` chip on paragraphs in
  a run, a run summary ("script lines ¶ 40–72: Beth, Tom"), and a per-run dismiss.
- [x] **Straight quotes.** Ingest and copy-edit's reply turn curly, low and angled double quotes (“ ” „ « ») into `"`,
  whichever way they face, so segment pairs them. Quotes inside a script line's speech nest as single quotes.
- [x] **Badly broken text.** Paragraph splitting joins a line broken off mid-sentence (ending in a comma, followed by
  a lower-case or punctuation start) and splits where a closing quote meets an opening one. The **Ignore line breaks**
  clean option (`CleanOptions.ignore_line_breaks`, `reflow_paragraphs`) reads the text as one stream of sentences: a
  paragraph ends at a quote handoff or after 6 sentences, never inside a quote, and gives up on a quote that never
  closes.
- [x] **Bare lines opening a sentence.** A short unpunctuated quote that opens a paragraph or a sentence (`“Umm” I
  stalled.`) is a line, not a quoted term. Terms inside a sentence (`genetic "keying"`) stay in the narration.

## Phase 3: attribution rules and context

- [x] **Label rule.** A label leading a paragraph before its quote (`BETH (quietly):`, or inline `Ann—"…"` and
  `Tom -- "…"`, which are tags like "said Ann"; `script_lines.label_of`) gives
  the quote its speaker through the cast (case folded, a leading "The"/"A" or the last word also tried) and is dropped
  by rule, with no review. Words in the direction pick a delivery ("angrily", "airily", "with quick interest") over the
  model's; other directions are dropped with the label. A label the cast lacks leaves its line `unknown` and in review
  (the classifier doesn't guess it), so you add the character on the Cast tab and attribute again. All 79 labels in the
  script samples are read.
- [x] **Exchange detection and anchors** (`cast/exchanges.py`). Runs of turns with at least 3 bare lines, through one
  short beat at a time, split at a third named speaker. Anchors: tags, action beats ("Holmes laughed."), vocatives
  (cast names and aliases set off in the line, and "your …" title aliases), open-quote pairs as one turn, and hand
  edits. Script lines never form exchanges.
- [x] **Alternation.** Two parties (named in the text, then addressed, then attribute's most common labels, then the
  speakers just before), turns assigned outward from the anchors, and review only between anchors that disagree.
  `run_attribute` resolves exchanges after labelling every paragraph and before asking review questions. With the
  model's failure imitated (every untagged line to one speaker), the Holmes sample goes from 31 to 2 of 71 wrong, both
  in review (`tests/test_exchanges.py`). **Real run (qwen3.5): 2 of 71 wrong** (baseline 27), both between the
  disagreeing anchors around ¶2–5, with 30 review questions. Most questions were lines where the model disagreed with
  an alternation that turned out right, so a line between two agreeing anchors is now settled without review. **Real
  run since: 2 of 71 wrong, 7 review questions.**
- [x] **Exchanges cut back to quick back-and-forths.** Only dialogue-only paragraphs (a bare tag allowed) form a run;
  only tags and hand edits anchor; a tagged line with narration anchors the runs either side. Vocatives, action beats,
  pronoun anchors and the Script tab view are gone (see [exchanges](exchanges.md)). Holmes: 3 of 71 wrong, 10
  questions. Jane Eyre: 10 of 107 wrong, 44 questions. Without exchanges at all: 14 and 19 wrong.
- [x] **Attribute without the JSON labeller.** The labeller's reply (speaker, delivery, tags, action, rewrite for every
  span) was 78% of attribute's time on Qwen3.5 9B, and its speaker was overwritten by the classifier anyway. Now the
  rules go first, the model writes only for narration that mentions speaking and that no rule settles (11 spans in Jane
  Eyre, 3 in Holmes), and delivery is a one-token pick like the speaker. The model is a hybrid, so llama-server reuses
  a prompt only when it's identical: every call re-reads its whole prompt, and time is calls × prompt length. So the
  reversed-order ask happens only when the first answer is under 90%, delivery is asked once with one paragraph of
  context, and the speaker prompt leaves deliveries out of its context. Jane Eyre: 229 s → 65 s, 10 of 107 wrong.
  Holmes: 37 s, 1 of 71 wrong. Delivery has no labels yet: one order and both orders agree on 63% of lines, and the
  old labeller and the new pick on 44%, so it's unmeasured.
- [x] **Tags with a trailing phrase.** Narration after a quote that opens with a tag and goes on ("said Holmes,
  shutting his eyes once more", "murmured Holmes without opening his eyes. For many years…") names the quote's
  speaker and is kept as written. The name must be followed by punctuation or a word like "without", "as" or "while",
  so "Holmes said nothing" isn't a tag. With the model imitated, Holmes goes to 0 of 71 wrong and 1 review question.
- [x] **Re-attribute from here.** A Script paragraph's **↻ from here** re-runs attribute from it to the end, in order,
  so each paragraph reads the fixed script before it. Lines you edited, or whose question you answered (marked
  `edited` at the start of the run while they keep your pick), stay and anchor exchanges. `score_attribution
  --known-until N` imitates it: the labels before ¶N as your edits, then a re-run from ¶N.
- [x] **Speaker roster.** The classifier chooses among the narrator, who spoke in the last 40 paragraphs (your lines
  and sure picks) and cast names in the text nearby, plus "someone else", which asks again with the whole cast and
  sends the line to review. Holmes, `--known-until 36`: 1 of 31 wrong → 0, 3 questions either way; full run 1 of 71
  wrong, 3 questions. Next, if your story's re-runs show it helps: a sample line or two for each roster member.
- [x] **One-verb tags.** A short sentence of a pronoun or name and one verb beside a quote ("She enthused.", "Holmes
  grinned.") names its speaker whatever the verb, and stays as narration.
- [x] **Pronouns.** Characters and the narrator carry `pronouns` (he, she, they or unset), suggested by the cast pass
  and set on the Cast tab. The narrator is "I" in narration, and their pronouns are how others (and third-person
  stretches) refer to them. A pronoun tag rules out anyone whose pronouns don't match, the narrator with none set
  included, which settles the line when one
  person in the cast is left. A pronoun opening the narration after a line in the same paragraph ("She held out
  the key…") rules people out the same way. Unset pronouns never rule anyone in or out. Holmes: 1 of 71 wrong, unchanged (its cast sets no pronouns).
- [x] **Sure picks hold against exchanges.** A line the model is 90% or more sure of keeps its speaker when
  alternation says otherwise, and goes to review. On the samples the model's wrong picks reach 84% where alternation
  was right; a 65% bar made both worse. Holmes: 0 of 71 wrong, 2 questions. Jane Eyre (new sample, first-person
  narrator who speaks): 2 of 107 wrong, 16 questions, both in an unanchored six-line run. (Before the cut-back below.)
- [ ] **Context builder v1.** One function gives "what's useful at paragraph N within this budget": the chapter blurb,
  the lines before and after, and the exchange when there is one. Attribute uses it.

## Phase 4: tools

- [ ] **Tool interface.** Each tool finds matches, previews them, and applies them as pinned hand edits, scoped to a
  paragraph, a range, a chapter or the whole story.
- [ ] **Apply tool on the Paragraph page,** and over a range or chapter from the Clean and Chapters tabs.
- [ ] **Copy-edit tool:** the model rewrite on demand.
- [ ] **Script-lines tool:** treat a stretch as script, or stop treating it as script.
- [ ] **Stutters tool:** `W W Where`, `Wh... wha... where` and `T Tom` become `w-w-where`, a form chunk already handles.
- [ ] **Rushed asides tool:** hyphen-chains of 4 or more words become spaced words.
- [ ] **Cast from labels tool:** add a script run's labels the cast lacks, for plays with many roles. The cast pass
  skips role labels ("THE NOTE TAKER") as unnamed people.
- [ ] **Merge paragraphs tool** on the Clean tab, from todo.md, for when splitting gets it wrong.

## Phase 5: script v2

- [ ] **Markup parser and validator.** `<em>`, `<fast>`/`<slow>`, `<stutter n>`, `<stretch>` and `[sound]` parse into a
  tree and print back, and unknown tags are refused with the known list.
- [ ] **Recognisers in segment** for the default marks: stress, stutter, hyphen-chains and sounds.
- [ ] **The `renders` map per engine,** with each chunk's dropped list, shown on Chunks and the Paragraph page.
- [ ] **`manner`,** shared with speech cues. Attribute's reply carries it and picks `delivery` from it.
- [ ] **Upgrade.** The `legacy` v1 reader and converter, a read-only banner on v1 stories, Upgrade with a `story.v1.db`
  backup, and the chunk comparison before committing. `STORY_FORMAT_VERSION` becomes 2.

## Phase 6: side indexes

- [ ] **Scene state:** who's present, where, and who's talking to whom, folded from deltas, with pins.
- [ ] **Timeline:** story time per paragraph, with flashback and dream frames as a stack.
- [ ] **Context builder v2,** reading scene state and the timeline.
