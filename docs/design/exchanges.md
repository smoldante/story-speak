# Exchanges (built, in `cast/exchanges.py`; no Script tab view)

Writers often leave a quick back-and-forth untagged once the two speakers are established:

```
"Come in," said Holmes.
"Thank you."
"Sit."
"I would rather stand."
"As you wish."
```

The reader tracks it by turn-taking. Exchanges cover exactly that case and nothing wider: consecutive paragraphs of
dialogue only, alternating between two people. Anything with narration in it is left to the per-line labels. Samples:
`tests/samples/ingestion/holmes-untagged-exchanges.txt`, `jane-eyre-first-person.txt`.

## Why

Attribute labels each line on its own. In a long bare run the model tends to give every line to one speaker, and the
tag that set the run up has scrolled out of its window. Alternation from the tags fixes that without a model.

## Rules

- **Turn:** a paragraph that is only dialogue, or dialogue with a bare speech tag ("said Holmes"). A paragraph whose
  quote is left open joins the next one as a single turn.
- **Edge:** a tagged line with more narration ("I said, as I rose") anchors the runs either side of it, but no run
  carries through it.
- **Anything else ends a run:** narration, an action beat, a script line, a paragraph with two named speakers.
- **Run:** at least 3 untagged turns; a third named speaker splits it.
- **Anchors:** speech tags and hand edits only. Pronoun tags, vocatives and action beats don't anchor.
- **Parties:** the speakers the tags name, then attribute's most common picks in the run.
- **Alternate** outward from the anchors. Between two anchors that disagree on parity (someone spoke twice, or a third
  person spoke) lines go to review as they are.
- **The model as a second opinion:** a line where the model disagrees takes the alternation, and goes to review unless
  it sits between two agreeing anchors. A pick the model is at least 90% sure of keeps its speaker and goes to review;
  on the samples its wrong picks reach 84% where alternation was right.

## Where it plugs in

`run_attribute` resolves exchanges after labelling every paragraph and before asking review questions. Exchanges are
computed from the script each time, never stored, so a hand edit or a re-segment changes them with nothing to sync.

## Tried and removed

Vocatives, action beats and pronoun tags as anchors, runs that carried on through narration, a bracket and chip on the
Script tab, and a "Swap from here" button. They reached into longer mixed scenes where alternation doesn't hold.
