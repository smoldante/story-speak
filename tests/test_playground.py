import json

import pytest

from story_speak.core.schema import NEW_STORY_CLEAN_OPTIONS, AttributedParagraph
from story_speak.tools.playground import PlaygroundError, attribute, cast_from, clean, load_records, segment


class NoModels:
    def client(self):
        raise AssertionError("a step without copy-edit called the model")


# Catches a step disagreeing with the pass it stands in for (a script run not read as lines, a label or tag not deciding
# its line, a line no rule settles not left unknown), a step reaching for the model when it needn't, or a record copied
# from a {} modal not loading on its own.
def test_steps_chain_from_pasted_text_without_a_model():
    text = ('Hugh told me—"At first I was cross." I couldn\'t tell Hugh.\n\n'
            'Beth: Hello there!\n\nTom: Hi.\n\nBeth (angrily): Bye.\n\n"Who was that?" someone asked.')
    cast = cast_from("Hugh\nBethany, Beth\nTom")

    cleaned = clean(text, NEW_STORY_CLEAN_OPTIONS, NoModels())
    script = attribute(segment(cleaned.text).text, cast, None)
    rows = load_records(script.text, AttributedParagraph, "script")
    one = load_records(json.dumps(json.loads(script.text)[0]), AttributedParagraph, "script")

    assert cleaned.text.split("\n\n")[1:4] == ['Beth: "Hello there!"', 'Tom: "Hi."', 'Beth (angrily): "Bye."']
    assert cleaned.notes == ["¶1: script line, Beth", "¶2: script line, Tom", "¶3: script line, Beth"]
    assert [(s.speaker, s.action) for s in rows[0].spans] == [("narrator", "drop"), ("Hugh", "keep"), ("narrator", "keep")]
    assert [(s.speaker, s.delivery) for s in rows[3].spans] == [("narrator", "neutral"), ("Bethany", "angry")]
    assert [s.speaker for s in rows[4].spans] == ["unknown", "narrator"]
    assert script.notes[0] == "¶0: by rule p0s0, p0s1" and one == rows[:1]
    with pytest.raises(PlaygroundError, match="segments box"):
        attribute("not json", cast, None)
