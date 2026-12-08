from pathlib import Path

import pytest

from story_speak.text.cleanup import ingest
from story_speak.text.script_lines import ScriptLine, read_paragraphs
from story_speak.text.segment import split_paragraphs

SAMPLES = Path(__file__).parent / "samples" / "ingestion"
PROSE = ["holmes-untagged-exchanges", "alice-italics-tags-and-chorus", "railway-children-caps-emphasis",
         "secret-garden-stutters", "jeeves-hyphen-asides-and-stammers"]


def sample(name: str) -> str:
    return (SAMPLES / f"{name}.txt").read_text(encoding="utf-8")


def lines_of(raw: str) -> list[ScriptLine]:
    return [p.line for p in read_paragraphs(raw, script_lines=True) if p.line]


# Catches prose being read as script (a stray "Note:" or a letter's "Dear Sir:"), or prose paragraphs splitting
# differently once detection is on, which would renumber a story with no script in it.
@pytest.mark.parametrize("name", PROSE)
def test_prose_splits_as_before_with_detection_on(name):
    raw = sample(name)

    assert [p.text for p in read_paragraphs(raw, script_lines=True)] == split_paragraphs(raw)


def test_a_lone_labelled_line_or_a_letter_is_not_script():
    raw = "Note: the door was open.\n\nDear Sir:\n\nI write to you in haste.\n\nChapter 2: The Return\n\nShe left."

    assert lines_of(raw) == []


# Catches each script layout losing its speaker, its speech or its stage direction, and a direction-only paragraph or
# the prose around a run being taken as a line.
def test_each_layout_becomes_one_line_per_speech():
    colon = "Beth: Hello there!\nTom: Hi.\nBeth (quietly): Bye."
    dash = "Beth -- Hello there!\n\nTom — Hi.\n\nBeth – Bye."
    block = "Beth\n     Hello there!\n\nTom\n     Hi.\n\nBeth\n     Bye."

    for raw in (colon, dash, block):
        assert [(l.label, l.speech) for l in lines_of(raw)] == [("Beth", "Hello there!"), ("Tom", "Hi."), ("Beth", "Bye.")]
    assert lines_of(colon)[2].direction == "(quietly)"


def test_plays_and_a_switch_into_script_read_as_lines():
    earnest, pygmalion, ulysses = (lines_of(sample(n)) for n in (
        "earnest-name-on-its-own-line", "pygmalion-caps-label-and-direction", "ulysses-prose-into-script"))
    ulysses_paragraphs = read_paragraphs(sample("ulysses-prose-into-script"), script_lines=True)

    assert earnest[0] == ScriptLine("ALGERNON", "", "Did you hear what I was playing, Lane?")
    assert earnest[-1] == ScriptLine("JACK", "[Advancing to table and helping himself.]", "And very good bread and butter it is too.")
    assert ScriptLine("THE NOTE TAKER", "[promptly]", "Hoxton.") in pygmalion
    assert pygmalion[-1].label == "LIZA" and pygmalion[-1].speech.startswith("Y-e-e-e-es, Lord love you!")
    assert ScriptLine("THE IDIOT", "_(Gobbling.)_", "Ghaghahest.") in ulysses
    assert ScriptLine("CISSY CAFFREY", "", "I gave it to Molly Because she was jolly, The leg of the duck, The leg of the duck.") in ulysses
    assert ulysses_paragraphs[0].line is None and ulysses[0] == ScriptLine("THE CALLS", "", "Wait, my love, and I’ll be with you.")
    assert any(p.line is None and p.text.startswith("_(The Mabbot street entrance") for p in ulysses_paragraphs)


def test_detection_off_splits_as_prose():
    raw = sample("earnest-name-on-its-own-line")

    assert [p.text for p in read_paragraphs(raw, script_lines=False)] == split_paragraphs(raw)


# Catches the line written back without its quotes or direction, which segment and attribute read it from, or speech
# the author already quoted ("Ann -- "Ha!"") quoted again, which cancels out and leaves the line as narration.
def test_a_line_reads_back_as_its_label_and_quoted_speech():
    line = ScriptLine("Beth", "(quietly)", "Hello there!")
    raw = 'Ann -- "Ha! Look at the rain."\n\nTom -- "I see it." He laughed.\n\nAnn -- \'Get the washing in.\'\n'

    assert (line.text, line.quoted()) == ("Beth (quietly): Hello there!", 'Beth (quietly): "Hello there!"')
    assert [ingest(p) for p in read_paragraphs(raw, script_lines=True)] == [
        'Ann: "Ha! Look at the rain."', 'Tom: "I see it." He laughed.', 'Ann: "Get the washing in."']
