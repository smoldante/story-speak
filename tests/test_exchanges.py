import csv
from pathlib import Path

from story_speak.cast.attribution import apply_labels, speaker_lookup

from story_speak.cast.exchanges import find_exchanges, resolve_exchanges
from story_speak.core.schema import UNKNOWN, Cast, Character, Narrator, SegmentedParagraph
from story_speak.text.cleanup import quote_dialogue
from story_speak.text.segment import split_paragraphs, split_spans

SAMPLES = Path(__file__).parent / "samples" / "ingestion"
CAST = Cast(voice_library="", narrator=Narrator(names=["Watson"]), characters=[
    Character(name="Holmes", aliases=["Mr. Holmes"]), Character(name="the King"), Character(name="Alice"),
    Character(name="Bob")])


# The script as attribute leaves it before exchanges: the rules' speakers, and model labels where given (the model's
# speaker for each paragraph's lines, by paragraph number).
def attributed(texts: list[str], cast: Cast = CAST, model: dict[int, str] | None = None):
    lookup = speaker_lookup(cast)
    segments = [SegmentedParagraph(paragraph=i, text=t, spans=split_spans(t, i)) for i, t in enumerate(texts)]
    label = lambda row: [{"id": s.id, "speaker": (model or {}).get(row.paragraph, UNKNOWN), "delivery": "neutral",
                          "tags": [], "action": "keep", "rewrite": ""} for s in row.spans]
    rows = {row.paragraph: apply_labels(row, label(row), lookup, segments[i - 1] if i else None,
                                        segments[i + 1] if i + 1 < len(segments) else None)
            for i, row in enumerate(segments)}
    return segments, rows, lookup


def resolved(segments, rows, lookup):
    rows = dict(rows)
    rows.update({row.paragraph: row for row in resolve_exchanges(segments, rows, lookup)})
    return [[(s.speaker, s.needs_review) for s in rows[p].spans if s.kind == "dialogue"] for p in sorted(rows)]


# Catches a quick back-and-forth losing its anchor when the only tag carries narration ("I said, as I rose", Jane Eyre
# ch. XIV), and a beat or a name in a line carrying alternation: an action beat ends the run, so its line is left as
# the model gave it. Lines the model got wrong take the alternation and go to review.
def test_a_tagged_line_with_narration_anchors_the_runs_either_side():
    texts = ['"Sir?"', '"Go on, Alice."', '"Must I?"', '"You must."', '"Very well," I said, as I rose to go.',
             '"Where to?"', '"Bed."', '"Already?"', 'Bob set his cup down. "So soon?"']

    lines = resolved(*attributed(texts, model={0: "narrator", 1: "narrator", 2: "narrator", 3: "Bob", 5: "Bob",
                                               6: "Bob", 7: "Bob", 8: "narrator"}))

    assert lines == [[("narrator", False)], [("Bob", True)], [("narrator", False)], [("Bob", False)],
                     [("narrator", False)], [("Bob", False)], [("narrator", True)], [("Bob", False)], [("narrator", False)]]


# Catches a speech running over two paragraphs (the first quote left open) counted as two turns, which flips every
# line after it.
def test_a_quote_left_open_is_one_turn():
    texts = ['"Come in," said Holmes.', '"Thank you, Mr. Holmes."', '"It is a long story, and it began in Warsaw.',
             '"Five years ago, to be exact."', '"Go on."', '"I met a woman there."']

    lines = resolved(*attributed(texts, model={1: "the King"}))

    assert [line[0][0] for line in lines] == ["Holmes", "the King", "Holmes", "Holmes", "the King", "Holmes"]


# Catches lines between two anchors that disagree (Holmes tagged on turns an odd number apart, so he spoke twice)
# being guessed instead of going to review, the run around them losing its settled speakers, and a hand edit being
# changed rather than serving as an anchor that narrows the doubt. A line past the last anchor where the model
# disagrees goes to review; one between two agreeing anchors is settled.
def test_lines_between_disagreeing_anchors_go_to_review_as_they_are():
    texts = ['"Come in," said Holmes.', '"Thank you, Mr. Holmes."', '"Sit."', '"I would rather stand."', '"As you wish."',
             '"Indeed," said Holmes.', '"Well?"', '"Very well."']
    segments, rows, lookup = attributed(texts, model={2: "the King", 3: "the King", 4: "the King", 6: "the King", 7: "the King"})
    unedited = resolved(segments, rows, lookup)
    rows[3] = rows[3].model_copy(update={"spans": [rows[3].spans[0].model_copy(update={"edited": True})]})

    edited = resolved(segments, rows, lookup)

    assert unedited[0][0] == ("Holmes", False)
    assert [line[0] for line in unedited[1:5]] == [(UNKNOWN, True)] + [("the King", True)] * 3
    assert [line[0] for line in unedited[5:]] == [("Holmes", False), ("the King", False), ("Holmes", True)]
    assert [line[0] for line in edited[2:5]] == [("Holmes", False), ("the King", False), ("the King", True)]


# Catches an exchange overriding a pick the model was sure of (a third person, or the other party when alternation
# slipped), which left the right speaker only in the scores; and a merely likely pick (wrong ones reach 84% on the
# samples) not being overridden.
def test_a_pick_the_model_is_sure_of_holds_against_alternation_and_goes_to_review():
    texts = ['"Hi, Alice," said Bob.', '"Hello."', '"Busy?"', '"Very."', '"Same here," said Bob.', '"Bye."', '"Later."']
    segments, rows, lookup = attributed(texts, model={1: "Bob", 2: "the King", 3: "Bob", 5: "Alice", 6: "Alice"})
    for p, confidence in ((1, 0.95), (2, 0.9), (3, 0.8)):
        rows[p] = rows[p].model_copy(update={"spans": [s.model_copy(update={"speaker_confidence": confidence}) for s in rows[p].spans]})

    assert resolved(segments, rows, lookup)[1:4] == [[("Bob", True)], [("the King", True)], [("Alice", False)]]


# Catches the Holmes sample's failure coming back: the model gives every untagged line to one speaker (the King in the
# first exchange, Miss Sutherland in the second), and exchanges must put Holmes back from the tags alone. Only ¶1, before
# any run, stays wrong; Holmes's lines past the first exchange's last tag wait in review with the right speaker.
def test_the_holmes_exchanges_recover_from_a_model_that_collapses_onto_one_speaker():
    raw = (SAMPLES / "holmes-untagged-exchanges.txt").read_text(encoding="utf-8")
    cast = Cast.model_validate_json((SAMPLES / "labels" / "holmes-untagged-exchanges.cast.json").read_text(encoding="utf-8"))
    texts = split_paragraphs(quote_dialogue(raw))
    second = next(i for i, text in enumerate(texts) if "Your own little income" in text)
    model = {i: "the King" if i < second else "Miss Sutherland" for i in range(len(texts))}
    segments, rows, lookup = attributed(texts, cast, model)
    with (SAMPLES / "labels" / "holmes-untagged-exchanges.tsv").open(encoding="utf-8") as tsv:
        labels = list(csv.DictReader(tsv, delimiter="\t"))
    wrong = lambda lines: [(label, lines[int(label["paragraph"])][int(label["line"])]) for label in labels
                           if lines[int(label["paragraph"])][int(label["line"])][0] != label["speaker"]]

    before = wrong([[(s.speaker, s.needs_review) for s in rows[p].spans if s.kind == "dialogue"] for p in sorted(rows)])
    lines = resolved(segments, rows, lookup)
    after = wrong(lines)

    assert [e.parties for e in find_exchanges(segments, rows, lookup)] == [
        ("Holmes", "the King"), ("Holmes", "Miss Sutherland"), ("Holmes", "Miss Sutherland")]
    assert len(before) == 29 and [label["paragraph"] for label, _ in after] == ["1"]
    assert [p for p, line in enumerate(lines) if any(needs_review for _, needs_review in line)] == [*range(8, 35, 2), 37]
