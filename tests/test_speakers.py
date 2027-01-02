from story_speak.cast.attribution import assign_speaker, speaker_lookup
from story_speak.core.schema import AttributedParagraph, Cast, SegmentedParagraph
from story_speak.cast.speakers import SOMEONE_ELSE, Roster, classify, speaker_prompt
from story_speak.pipeline import attribute_paragraph, classify_speakers
from story_speak.text.segment import split_spans


class FirstChoiceBias:
    """Prefers whatever is listed first, and Holmes a little over everyone else."""

    def __init__(self):
        self.prompts = []

    def probabilities(self, system, prompt, letters):
        self.prompts.append(prompt)
        listed = [line.split(". ", 1)[1] for line in prompt.splitlines() if line[:2] in {f"{l}." for l in letters}]
        raw = [0.6 if i == 0 else 0.4 for i in range(len(letters))]
        raw = [p + (0.1 if name.startswith("Holmes") else 0.0) for p, name in zip(raw, listed)]
        return [p / sum(raw) for p in raw]


def span(span_id: str, kind: str, text: str, speaker: str = "narrator") -> dict:
    return {"id": span_id, "kind": kind, "source": text, "text": text, "speaker": speaker, "delivery": "neutral",
            "action": "keep", "needs_review": False}


# Catches an unsure answer kept with its position bias, and a sure one asked again anyway (each ask re-reads the whole
# prompt on the hybrid model, so it doubles the time).
def test_only_an_unsure_answer_is_asked_again_in_reverse_order():
    classifier, sure = FirstChoiceBias(), Picks("Holmes")
    listing = lambda order: "\n".join(f"{l}. {o}" for l, o in zip("AB", order))

    scores = classify(classifier, ["narrator", "Holmes"], listing)
    classify(sure, ["narrator", "Holmes"], listing)

    assert max(scores, key=lambda speaker: scores[speaker]) == "Holmes"
    assert abs(sum(scores.values()) - 1) < 1e-9
    assert len(classifier.prompts) == 2 and len(sure.offered) == 1


def test_a_single_choice_needs_no_model_call():
    classifier = FirstChoiceBias()

    assert classify(classifier, ["Holmes"], lambda order: "") == {"Holmes": 1.0}
    assert classifier.prompts == []


def test_prompt_marks_the_line_and_labels_earlier_speakers():
    previous = [AttributedParagraph.model_validate({"paragraph": 5, "spans": [span("p5s0", "dialogue", "How many steps are there?")]})]
    paragraph = SegmentedParagraph.model_validate({"paragraph": 6, "text": "", "spans": [
        {"id": "p6s0", "kind": "narration", "text": "He smiled and said,"},
        {"id": "p6s1", "kind": "dialogue", "text": "Seventeen, because I have both seen and observed."},
    ]})

    prompt = speaker_prompt(previous, paragraph, "p6s1", "", ["Holmes", "narrator"], {"Holmes": "a consulting detective"})

    assert "[narrator] How many steps are there?" in prompt
    assert 'He smiled and said, >>"Seventeen, because I have both seen and observed."<<' in prompt
    assert "A. Holmes: a consulting detective\nB. narrator" in prompt


# Picks a named option outright, whatever order it's listed in, and records the choices it was offered.
class Picks:
    def __init__(self, *names: str):
        self.names, self.offered = names, []

    def probabilities(self, system, prompt, letters):
        listed = [line.split(". ", 1)[1].split(":")[0] for line in prompt.splitlines() if line[:2] in {f"{l}." for l in letters}]
        self.offered.append(sorted(listed))
        return [1.0 if name in self.names else 0.0 for name in listed]


# Catches attribute writing with the model for lines and narration the rules and classifier already handle (the old
# labeller's JSON was 78% of attribute's time), and a line's delivery not coming from the classifier.
def test_attribute_writes_only_for_narration_the_rules_leave_open():
    class Writer:
        def __init__(self):
            self.asked = []

        def complete_json(self, system, user, schema):
            ids = schema["properties"]["spans"]["items"]["properties"]["id"]["enum"]
            self.asked.append(ids)
            return {"spans": [{"id": i, "action": "rewrite", "rewrite": "The voice came from the chair."} for i in ids]}

    cast = Cast.model_validate({"voice_library": "", "narrator": {}, "characters": [{"name": "Bob", "description": ""}]})
    texts = ['"Fine," said Bob.', '"Fine." He shrugged.', '"Fine," said the deep voice of Bob, proceeding from the chair by the fire.']
    writer, picks = Writer(), Picks("Bob", "angry")

    rows = [attribute_paragraph(writer, picks, SegmentedParagraph(paragraph=i, text=t, spans=split_spans(t, i)), [],
                                (None, None), cast, speaker_lookup(cast))[0] for i, t in enumerate(texts)]

    assert writer.asked == [["p2s1"]]
    assert [(s.speaker, s.delivery) for r in rows for s in r.spans if s.kind == "dialogue"] == [("Bob", "angry")] * 3
    assert rows[2].spans[1].suggested == "The voice came from the chair."


# Catches the model collapsing a long stretch of narration that happens to mention speaking into a few words.
def test_a_rewrite_that_cuts_more_than_a_speech_tag_is_asked_again_then_kept_as_written():
    class Collapser:
        def __init__(self):
            self.asked = 0

        def complete_json(self, system, user, schema):
            self.asked += 1
            ids = schema["properties"]["spans"]["items"]["properties"]["id"]["enum"]
            return {"spans": [{"id": i, "action": "rewrite", "rewrite": "Bob spoke."} for i in ids]}

    cast = Cast.model_validate({"voice_library": "", "narrator": {}, "characters": [{"name": "Bob", "description": ""}]})
    text = ('"Fine," said Bob, and he crossed to the window, where the rain ran in grey sheets down the glass and the '
            'lamps of the street below burned weakly through the fog.')
    writer = Collapser()

    row, _ = attribute_paragraph(writer, Picks("Bob", "neutral"), SegmentedParagraph(paragraph=0, text=text, spans=split_spans(text, 0)),
                                 [], (None, None), cast, speaker_lookup(cast))

    assert writer.asked == 2
    assert "crossed to the window" in row.spans[1].text
    assert not row.spans[1].suggested


CAST = Cast.model_validate({"voice_library": "", "narrator": {}, "characters": [
    {"name": n, "aliases": a, "description": ""} for n, a in [("Holmes", ["Mr. Holmes"]), ("the King", []), ("Mary", [])]]})


# Catches the roster offering someone who hasn't spoken or been named nearby, leaving out a speaker the model was unsure
# of being trusted, or missing a name given by an alias.
def test_the_roster_is_the_narrator_recent_sure_speakers_and_names_nearby():
    texts = ['"Come in."', "The door opened.", 'I looked at Mr. Holmes.']
    segments = [SegmentedParagraph(paragraph=i, text=t, spans=[]) for i, t in enumerate(texts)]
    done = {0: AttributedParagraph.model_validate({"paragraph": 0, "spans": [
        {**span("p0s0", "dialogue", "Come in.", "the King"), "speaker_confidence": 0.9}]})}
    unsure = {0: done[0].model_copy(update={"spans": [done[0].spans[0].model_copy(update={"speaker_confidence": 0.3})]})}
    roster = Roster(CAST, speaker_lookup(CAST))

    assert roster.at(1, segments, done) == ["narrator", "Holmes", "the King"]
    assert roster.at(1, segments, unsure) == ["narrator", "Holmes"]


# Catches a line the model gives to someone off the roster being settled on a guess from the roster, or not asked again
# with the whole cast.
def test_a_line_given_to_someone_off_the_roster_is_asked_again_with_everyone_and_reviewed():
    paragraph = SegmentedParagraph.model_validate({"paragraph": 0, "text": '"Hello."', "spans": [
        {"id": "p0s0", "kind": "dialogue", "text": "Hello."}]})
    row = AttributedParagraph.model_validate({"paragraph": 0, "spans": [span("p0s0", "dialogue", "Hello.")]})
    lookup = speaker_lookup(CAST)

    on, _ = classify_speakers(Picks("Holmes"), row, paragraph, [], "", CAST, lookup, roster=["narrator", "Holmes"])
    picks = Picks(SOMEONE_ELSE)
    off, scored = classify_speakers(picks, row, paragraph, [], "", CAST, lookup, roster=["narrator", "Holmes"])

    assert (on.spans[0].speaker, on.spans[0].needs_review) == ("Holmes", False)
    assert picks.offered[0] == ["Holmes", "narrator", SOMEONE_ELSE] and picks.offered[-1] == ["Holmes", "Mary", "narrator", "the King"]
    assert off.spans[0].needs_review is True and SOMEONE_ELSE not in scored["p0s0"]


# Catches "she" being offered the narrator or a he, a she alone in the cast still costing a model call, a beat after
# the line ("She handed me the key") being ignored when it leaves one person (it once offered everyone, and the model
# picked a he), and a narrator the story calls "he" being ruled out of "he asked" (or one with no pronouns set ruled in).
def test_pronouns_rule_out_who_they_cant_mean():
    cast = Cast.model_validate({"voice_library": "", "narrator": {}, "characters": [
        {"name": "Maya", "pronouns": "she"}, {"name": "Tom", "pronouns": "he"}, {"name": "Ann"}]})

    def offered(text, people=cast):
        paragraph = SegmentedParagraph(paragraph=0, text=text, spans=split_spans(text, 0))
        row = AttributedParagraph.model_validate({"paragraph": 0, "spans": [span(s.id, s.kind, s.text) for s in paragraph.spans]})
        picks = Picks("Maya")
        result, _ = classify_speakers(picks, row, paragraph, [], "", people, speaker_lookup(people))
        return picks.offered[:1], result.spans[0].speaker

    alone = cast.model_copy(update={"characters": cast.characters[:2]})
    assert offered('"Ready?" she asked.') == ([["Ann", "Maya"]], "Maya")
    assert offered('"Ready?" she asked.', alone) == ([], "Maya")
    assert offered('"Here." She handed me the key.') == ([["Ann", "Maya"]], "Maya")
    assert offered('"Here." She handed me the key.', alone) == ([], "Maya")
    he_narrator = cast.model_copy(update={"narrator": cast.narrator.model_copy(update={"pronouns": "he"})})
    assert offered('"Ready?" he asked.')[0] == [["Ann", "Tom"]]
    assert offered('"Ready?" he asked.', he_narrator)[0] == [["Ann", "Tom", "narrator"]]


# Catches a line that names someone being given to them ("Come Mary, …" to Mary), an alias or the narrator's name
# not counting, and a line naming everyone left with no one to offer.
def test_whoever_a_line_names_is_not_offered_as_its_speaker():
    def offered(text, cast=CAST):
        paragraph = SegmentedParagraph(paragraph=0, text=text, spans=split_spans(text, 0))
        row = AttributedParagraph.model_validate({"paragraph": 0, "spans": [span(s.id, s.kind, s.text) for s in paragraph.spans]})
        picks = Picks("Mary")
        classify_speakers(picks, row, paragraph, [], "", cast, speaker_lookup(cast))
        return picks.offered[0]

    named = CAST.model_copy(update={"narrator": CAST.narrator.model_copy(update={"names": ["Jane"]})})
    assert offered('“Come Mary, we’ve no time to lose before the train.”') == [
        "Holmes", "narrator", "the King"]
    assert offered('"Tell Mr. Holmes I saw Mary."') == ["narrator", "the King"]
    assert offered('"Good night, Jane."', named) == ["Holmes", "Mary", "the King"]
    assert offered('"Hey what is Mary up to?"') == ["Holmes", "narrator", "the King"]
    assert offered('"Jane, Mary, Mr. Holmes, the King: all here."', named) == ["Holmes", "Mary", "narrator", "the King"]
    assert offered('"I’m Mary’s brother."') == ["Holmes", "narrator", "the King"]

    for text in ('“Name’s Mary. I keep the shop on the corner.”', '"Hi, I\'m Mary, and this is Holmes."'):
        paragraph = SegmentedParagraph(paragraph=0, text=text, spans=split_spans(text, 0))
        row = AttributedParagraph.model_validate({"paragraph": 0, "spans": [span(s.id, s.kind, s.text) for s in paragraph.spans]})
        result, _ = classify_speakers(Picks("Holmes"), row, paragraph, [], "", CAST, speaker_lookup(CAST))
        assert result.spans[0].speaker == "Mary"


def test_low_confidence_speakers_are_flagged_for_review():
    row = AttributedParagraph.model_validate({"paragraph": 6, "spans": [span("p6s1", "dialogue", "Hi.")]})

    sure = assign_speaker(row, "p6s1", "Holmes", 0.92, threshold=0.75).spans[0]
    unsure = assign_speaker(row, "p6s1", "Holmes", 0.55, threshold=0.75).spans[0]

    assert (sure.speaker, sure.speaker_confidence, sure.needs_review) == ("Holmes", 0.92, False)
    assert unsure.needs_review is True
    assert row.spans[0].speaker == "narrator"
