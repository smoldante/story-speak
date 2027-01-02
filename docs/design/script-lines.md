# Script lines (spec, not built)

Some stories write dialogue as a script, with a speaker label in front of each line instead of quotes and a tag:

```
Beth: Hello there!

Beth -- Hello there!

Beth
     Hello there!
```

A story may do this throughout, or switch into it for a stretch (a chat log, an interview, a radio transcript) and back
to prose. This spec covers how to recognise those lines, turn them into the quoted dialogue the pipeline already
handles, and take the speaker straight from the label.

## What happens today

The pipeline finds dialogue only by its quotation marks, so a script line goes wrong at every step:

- **Paragraphs:** `split_paragraphs` joins the lines of a block. In a blank-line story, "Beth" and its indented line
  become one paragraph: "Beth Hello there!". In a single-newline story, "Beth" becomes a paragraph of its own and is
  read aloud as narration.
- **Clean:** the prompt asks the model to quote dialogue that has "no marks at all". Whether it then writes
  `Beth: "Hello there!"`, `"Hello there!" Beth said.` or drops the label varies from paragraph to paragraph.
  `quote_dialogue` does nothing here: it only repairs quotes, `<thoughts>` and single quotes.
- **Segment:** a line the model didn't quote stays narration, read by the narrator.
- **Attribute:** `_read_tag` needs a speech verb, so a bare "Beth:" label isn't recognised. The speaker is left to the
  model, even though the text states it outright.
- **Cast:** it works once the line is quoted, but only by asking the model, when the labels already list the speakers.

## Approach

Recognise script lines in the original text, where the line breaks still exist. Rewrite each one into one form,
`Beth: "Hello there!"`, before the model sees it. Then give attribute a rule that reads the label. Segment, chunking
and render don't change: the label becomes a narration span that is dropped, and the speech becomes a dialogue span
with its speaker set.

### 1. Recognising a script line

A **label** is the start of a line:

| Form | Shape |
|---|---|
| Colon | `Name: speech` |
| Dash | `Name -- speech`, `Name — speech`, `Name – speech` |
| Block | `Name` alone on a line, with the next line(s) indented further: the speech, until the indent ends |

`Name` is 1–3 words, capitalised or in capitals, with no sentence punctuation. Parentheticals may follow it or open
the speech: `Beth (quietly): Hello`, `Beth: (quietly) Hello`.

One labelled line alone is not enough evidence ("Note: the door was open." is prose). A **script run** is a stretch of
labelled lines where:

- at least two lines in a row are labelled, with blank lines allowed between them;
- the labels come from a small set (at most ~6 names), and at least one of them repeats;
- no label is a known non-speaker word: Note, Chapter, Part, Warning, P.S., Edit, Update, a time (10:30), a URL
  scheme.

Inside a run:
- An unlabelled indented line continues the last speaker's line.
- An unlabelled line in `(parentheses)` or `[brackets]` is a stage direction, which stays narration.
- Any other unlabelled line ends the run.

Runs are found locally, so a story that goes prose → script → prose gets just the middle stretch treated as script,
and a story can have any number of runs.

`Me:`, `I:` and the narrator's own names label the narrator's spoken lines.

### 2. Paragraphs

`split_paragraphs` takes the runs into account: each script line becomes one paragraph, with a block form's name and
indented lines joined as `Beth: Hello there!`. Outside a run, splitting works as it does now.

This renumbers paragraphs in any existing story that has runs, and chapters are anchored to those numbers (see
[chapters](chapters.md)). So it applies only to a story taken in after this ships, or on an explicit Re-clean from
scratch, never silently on open.

### 3. Clean

A deterministic step beside `quote_dialogue`, `quote_script_line`, turns `Beth: (quietly) Hello there!` into
`Beth (quietly): "Hello there!"`, with the label and parenthetical left outside the quotes. The model then sees
ordinary quoted dialogue, with one added rule: keep a leading `Name:` label exactly as written, and don't turn it into
"Beth said". A script line with nothing to fix could skip the model entirely, which is cheaper and can't drift.

### 4. Attribute

A new rule in `attribution_rules` covers a narration span that is only a label (a name, an optional parenthetical, then
`:`) directly before a dialogue span:

- The dialogue's speaker is the label, through the cast lookup (with aliases and case folded: BETH is Beth).
- The label span's action is `drop`, set by rule, so it needs no review.
- A parenthetical becomes the line's delivery hint, and its cue once [speech cues](speech-cues.md) exist.

### 5. Cast

Labels are certain speakers. The cast pass seeds its "Characters found so far" with each run's labels before the first
window, and they skip the quoted-line check. That way a label the model misses still ends up in the cast.

### 6. Showing it and turning it off

- **Clean tab:** a paragraph in a run shows a `script` chip with the speaker. A run's first paragraph says "script lines
  ¶ 40–72: Beth, Tom".
- **Story option:** **Script lines**, set to Detect (the default) or Off. A run can also be dismissed as a false positive.
  The dismissal is stored by original paragraph range, and that stretch is read as prose.

## Other formats

The same label model, with different label patterns, covers:

- chat logs: `[10:32] beth: hi`, `<beth> hi`, `beth> hi`;
- interviews: `Q:` / `A:`, or the interviewer's and guest's names;
- screenplays: a centred NAME in capitals, an optional `(parenthetical)` line, then the speech block.

These aren't built until a real story needs one. Each is one more label pattern plus a test.

## Steps

1. A run detector over raw lines, tested on each form above and on a prose → script → prose story. It needs false-positive
   cases: a "Note:" line, a time, a letter's "Dear Sir:", a single labelled line.
2. Run-aware `split_paragraphs` and `quote_script_line`.
3. The label rule in attribute and seeding the cast from labels.
4. The Clean-tab chip, the Script lines option and dismissing a run.

## Open questions

- Should a clean script line skip the model, or always go through it?
- Is the run threshold right: two labelled lines and one repeated label? A two-person exchange of one line each wouldn't
  count.
- Does the dash form clash with stories that open dialogue with a dash, the European style ("— Hello, said Beth")?
  Requiring the name before the dash should keep them apart, but this needs a real sample.
