# Exchanges (steps 1 and 2 built, in `cast/exchanges.py`; the Script tab part isn't)

Writers often leave a back-and-forth untagged once the two speakers are established:

```
"What do you think, Alice?"
"I don't know."
"Well, take a guess."
"What would the point of that be?"
"It could get you thinking!"
```

The reader tracks it by turn-taking: Bob, Alice, Bob, Alice, Bob. Bob is implied because the first line addresses
Alice. This spec treats a run like that as one unit, an **exchange**, and attributes it as a whole instead of line by
line. Samples: `tests/samples/ingestion/holmes-untagged-exchanges.txt` (27 and 17 bare lines).

## What happens today

Attribute goes paragraph by paragraph. Each call sees the three previous attributed paragraphs and the next paragraph's
text. The prompt says "Use the previous paragraphs to follow who is talking in back-and-forth dialogue." A classifier
then scores each line's speaker on its own. In a long exchange that fails in three ways:

- **The anchor scrolls away.** By the fifth bare line, the tagged lead-in is outside the three-paragraph window, so the
  model is following turns from its own earlier guesses.
- **One slip spreads.** Each guess becomes context for the next, so an error early in the run flips every line after
  it. Fixing that means re-picking the speaker on every line below.
- **Nothing knows about the structure.** Alternation, "a name in the line is the listener", and a third person in the
  room (Watson, in the Holmes sample) are left to the model's judgement on each line.

## Approach

### 1. Find exchanges, without a model

An **exchange** is a run of at least 3 consecutive paragraphs that are each a single dialogue line with no tag and no
narration. One short action beat between lines ("He shrugged.") doesn't break a run, and can serve as an anchor (below).
The run's **lead-in** is the nearest paragraph before it that names a speaker: a tag, an action beat or a script label.

### 2. Anchors

An anchor is a line whose speaker is known, or known not to be someone:

| Anchor | Gives |
|---|---|
| Tagged lead-in or tail ("said Holmes" just before or after the run) | the speaker of that line |
| Action beat naming someone, next to a line ("Bob leaned in.") | that line's speaker |
| Vocative: a cast name or title addressed in the line ("What do you think, Alice?", "Doctor", "Your Majesty") | the speaker is *not* that person; in a two-party exchange, it's the other one |
| An open quote: a paragraph whose quote never closes continues in the next paragraph | both paragraphs have one speaker, and that pair counts as one turn |
| A hand edit (`edited`) | that line's speaker, always |

### 3. Resolve the run as a whole

- **Parties:** the run's two speakers come from the lead-in, the anchors, and the speakers of the paragraphs before it.
  Ask the model once per run when they don't settle it ("Who are the two people talking here?"), not once per line.
- **Alternate:** with two parties and at least one anchor, assign A, B, A, B… outward from the anchors, counting an
  open-quote pair as one turn.
- **Check:** every anchor must agree with the alternation. Where two anchors disagree on parity, the alternation breaks
  between them: someone spoke twice, or a third person spoke. The lines between those anchors go to review, with the
  break marked, and the rest of the run stays settled.
- **The model as a second opinion:** the per-line labels still run. A line where the model disagrees with an
  alternation that has anchors takes the alternation's speaker. It goes to review only when it lies past the first or
  last anchor, where alternation is projecting; between two agreeing anchors, alternation is final. Agreement leaves
  the line settled. (Built this way rather than flag-only, because the model's usual failure is collapsing a whole run
  onto one speaker, and flag-only would leave all of it wrong. On the Holmes run, every bracketed override was right.)

Rules first, the model to break ties, and anything doubtful to review. That's the same order attribute already uses
for tags.

### 4. Fixing one on the Script tab

- The run shows as a bracket beside its lines: "exchange · Holmes ⇄ the King · 27 lines", with its anchors marked.
- **Swap from here** on a line swaps the two parties on that line and every line after it in the run, up to the next
  hand-set anchor. This fixes a whole spread slip with one click, and each swapped line is marked `edited`.
- **Not part of this exchange** on a line splits the run there. Use it when a third person speaks.

## Where it plugs in

- Detection and anchors are deterministic, so they live beside `attribution_rules` and are tested on the Holmes
  sample.
- `run_attribute` resolves each exchange after its paragraphs have their per-line labels, so the alternation can be
  checked against them before saving.
- An exchange is computed from the script each time it's needed, not stored. A hand edit or a re-segment changes it,
  with no state to keep in sync.
- Script lines (see [script lines](script-lines.md)) never form exchanges, because every line already carries a label.

## Steps

1. Exchange detection, vocatives and open-quote pairs, with tests on the Holmes sample and the five-line example.
2. Alternation from anchors, the parity check and review at breaks, in `run_attribute`.
3. The run bracket, Swap from here, and Not part of this exchange on the Script tab.

## Open questions

- With a third person present but silent (Watson in the Holmes sample), should the run still assume two parties until
  an anchor says otherwise? The sample suggests yes.
- Is 3 lines the right minimum for a run? Two bare lines usually follow straight from a tag.
