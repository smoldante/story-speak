from collections import Counter
from dataclasses import dataclass, field

from story_speak.cast.attribution import attribution_rules, is_pronoun
from story_speak.core.schema import UNKNOWN, AttributedParagraph, SegmentedParagraph
from story_speak.text.script_lines import label_of

MIN_UNTAGGED_TURNS = 3
# On the Holmes and Jane Eyre samples the model's wrong picks reach 84% where alternation was right.
MODEL_OVER_ALTERNATION = 0.9


# One speaker's turn: a paragraph of dialogue (several while a quote is left open), the speaker its tag or a hand edit
# names, and the lines those settle.
@dataclass
class Turn:
    paragraphs: list[int]
    lines: list[str]
    known: str | None = None
    settled: set[str] = field(default_factory=set)
    left_open: bool = False
    edge: bool = False


# A quick back-and-forth between two parties, with the speaker alternation gives each turn: None between two anchors
# that disagree (someone spoke twice, or a third person spoke). bracketed marks the turns between two anchors that
# agree, where alternation is certain; the rest only carry it on past the first or last anchor.
@dataclass(frozen=True)
class Exchange:
    turns: list[Turn]
    parties: tuple[str, str]
    speakers: list[str | None]
    bracketed: list[bool]


# Whether a paragraph's last quote opens and never closes, so the same speaker carries on in the next paragraph.
def _left_open(text: str) -> bool:
    return text.count('"') % 2 == 1 or text.count("“") > text.count("”")


# Each paragraph as a turn when it is only dialogue, or dialogue with a bare speech tag ("said Holmes"). A tagged line
# with more narration ("I said, as I rose") is an edge: it anchors the runs either side but carries none through it.
# None for anything else (narration, an action beat, a script line, lines from two named speakers).
def _turns(segments: list[SegmentedParagraph], lookup: dict[str, str], edited: dict[str, str]) -> list[Turn | None]:
    turns: list[Turn | None] = []
    for i, row in enumerate(segments):
        lines = [s for s in row.spans if s.kind == "dialogue"]
        narration = [s for s in row.spans if s.kind == "narration"]
        if not lines or (row.spans[0].kind == "narration" and label_of(row.spans[0].text)):
            turns.append(None)
            continue
        rules, actions, _ = attribution_rules(row, lookup, segments[i - 1] if i else None,
                                              segments[i + 1] if i + 1 < len(segments) else None)
        told = {s.id: edited.get(s.id) or rules.get(s.id) for s in lines}
        settled = {line for line, who in told.items() if who not in (None, UNKNOWN) and not is_pronoun(who)}
        named = {told[line] for line in settled}
        edge = any(actions.get(s.id) != ("drop", "") for s in narration)
        if len(named) > 1 or (edge and not named):
            turns.append(None)
            continue
        turns.append(Turn(paragraphs=[row.paragraph], lines=[s.id for s in lines], known=next(iter(named), None),
                          settled=settled, left_open=_left_open(row.text), edge=edge))
    return turns


# Joins a paragraph whose quote was left open with the turn after it.
def _joined(turns: list[Turn | None]) -> list[Turn | None]:
    joined: list[Turn | None] = []
    for turn in turns:
        previous = joined[-1] if joined else None
        if turn and previous and previous.left_open:
            joined[-1] = Turn(paragraphs=previous.paragraphs + turn.paragraphs, lines=previous.lines + turn.lines,
                              known=previous.known or turn.known, settled=previous.settled | turn.settled,
                              left_open=turn.left_open)
            continue
        joined.append(turn)
    return joined


# Splits the turns into runs at anything that isn't a turn and at a third named speaker; runs with fewer than
# MIN_UNTAGGED_TURNS untagged turns aren't exchanges.
def _runs(turns: list[Turn | None]) -> list[list[Turn]]:
    runs, run = [], []
    for turn in [*turns, None]:
        if turn is None:
            runs.append(run)
            run = []
            continue
        named = {t.known for t in run if t.known}
        if turn.known and turn.known not in named and len(named) == 2:
            runs.append(run)
            run = []
        run.append(turn)
        if turn.edge:
            runs.append(run)
            run = [turn]
    return [r for r in runs if sum(not t.known for t in r) >= MIN_UNTAGGED_TURNS]


# The run's two parties: the speakers its tags name, then the speakers attribute gave its lines most often.
def _parties(run: list[Turn], rows: dict[int, AttributedParagraph]) -> tuple[str, str] | None:
    labelled = Counter(s.speaker for t in run for p in t.paragraphs if p in rows for s in rows[p].spans if s.id in t.lines)
    ranked = [*(t.known for t in run), *(name for name, _ in labelled.most_common())]
    parties = list(dict.fromkeys(r for r in ranked if r and r != UNKNOWN))[:2]
    return (parties[0], parties[1]) if len(parties) == 2 else None


# Each turn's speaker by alternation outward from the tagged turns. None for a turn between two that disagree, and for
# the whole run when none is tagged.
def _alternation(run: list[Turn], parties: tuple[str, str]) -> tuple[list[str | None], list[bool]] | None:
    phases = {t: (parties.index(turn.known) - t) % 2 for t, turn in enumerate(run) if turn.known in parties}
    if not phases:
        return None
    speakers, bracketed = [], []
    for t in range(len(run)):
        before = max((a for a in phases if a <= t), default=None)
        after = min((a for a in phases if a >= t), default=None)
        around = {phases[a] for a in (before, after) if a is not None}
        speakers.append(parties[(t + around.pop()) % 2] if len(around) == 1 else None)
        bracketed.append(before is not None and after is not None and speakers[-1] is not None)
    return speakers, bracketed


# The script's quick back-and-forths, found from the segments with no model; rows give hand edits and attribute's
# labels, which fill in a party no tag names.
def find_exchanges(segments: list[SegmentedParagraph], rows: dict[int, AttributedParagraph], lookup: dict[str, str]) -> list[Exchange]:
    edited = {s.id: s.speaker for row in rows.values() for s in row.spans if s.edited and s.kind == "dialogue"}
    exchanges = []
    for run in _runs(_joined(_turns(segments, lookup, edited))):
        parties = _parties(run, rows)
        alternation = _alternation(run, parties) if parties else None
        if parties and alternation:
            exchanges.append(Exchange(turns=run, parties=parties, speakers=alternation[0], bracketed=alternation[1]))
    return exchanges


# The rows whose lines an exchange changes. Every line takes alternation's speaker; it goes to review only when
# attribute gave someone else and the line isn't between two agreeing anchors. A line between anchors that disagree
# goes to review as it is. Lines a tag or hand edit settles are left alone.
def resolve_exchanges(segments: list[SegmentedParagraph], rows: dict[int, AttributedParagraph],
                      lookup: dict[str, str]) -> list[AttributedParagraph]:
    updates = {}
    for exchange in find_exchanges(segments, rows, lookup):
        for turn, speaker, bracketed in zip(exchange.turns, exchange.speakers, exchange.bracketed):
            for line in set(turn.lines) - turn.settled:
                updates[line] = (speaker, bracketed)
    changed = []
    for row in rows.values():
        spans = [_resolved(s, *updates[s.id]) if s.id in updates and not s.edited else s for s in row.spans]
        if spans != row.spans:
            changed.append(row.model_copy(update={"spans": spans}))
    return changed


# A model sure of someone else keeps its pick for review: alternation slips, and a scene may have a third person.
def _resolved(span, speaker: str | None, bracketed: bool):
    if speaker is None:
        return span.model_copy(update={"needs_review": True})
    if span.speaker == speaker or span.speaker == UNKNOWN:
        return span.model_copy(update={"speaker": speaker, "needs_review": False})
    if (span.speaker_confidence or 0) >= MODEL_OVER_ALTERNATION:
        return span.model_copy(update={"needs_review": True})
    return span.model_copy(update={"speaker": speaker, "needs_review": not bracketed, "speaker_confidence": None})
