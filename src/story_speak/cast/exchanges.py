import re
from collections import Counter
from dataclasses import dataclass, field

from story_speak.cast.attribution import PRONOUN, attribution_rules
from story_speak.cast.speakers import SPEAKER_CONFIDENCE
from story_speak.core.schema import NARRATOR, UNKNOWN, AttributedParagraph, SegmentedParagraph
from story_speak.text.script_lines import label_of

MIN_BARE_LINES = 3
BEAT_MAX_WORDS = 20
LEAD_IN_PARAGRAPHS = 6
_SENTENCE_END = r"(?:[!?;]|(?<!\bMr)(?<!\bMrs)(?<!\bMs)(?<!\bDr)(?<!\bSt)\.)"
_LEADING_NAME_RE =re.compile(r"^(?:(?:[A-Z][\w’'.-]*)\s+){0,2}[A-Z][\w’'-]*")


# One speaker's turn in an exchange: its lines (an open quote carries one turn over several paragraphs), the speaker the
# text names (a tag, an action beat or a hand edit), who its lines address, and the lines a tag or hand edit settles.
@dataclass
class Turn:
    paragraphs: list[int]
    lines: list[str]
    known: str | None = None
    addressed: set[str] = field(default_factory=set)
    settled: set[str] = field(default_factory=set)
    bare: bool = True
    left_open: bool = False


# A run of turns between two parties, with the speaker alternation gives each turn: None between two anchors that
# disagree (someone spoke twice, or a third person spoke). bracketed marks the turns between two anchors that agree,
# where alternation is certain; the rest only carry it on past the first or last anchor.
@dataclass(frozen=True)
class Exchange:
    turns: list[Turn]
    parties: tuple[str, str]
    speakers: list[str | None]
    bracketed: list[bool]


@dataclass(frozen=True)
class _Beat:
    speaker: str | None


# The cast member a sentence opens with ("Holmes laughed.", "Mr. Holmes leaned in", "I nodded"), if any.
def _leading_speaker(text: str, lookup: dict[str, str]) -> str | None:
    text = text.strip()
    if re.match(r"I\b", text):
        return NARRATOR
    match = _LEADING_NAME_RE.match(text)
    words = match.group().rstrip(".").split() if match else []
    return next((lookup[" ".join(words[i:]).lower()] for i in range(len(words)) if " ".join(words[i:]).lower() in lookup), None)


# The cast names and aliases a line addresses, ending a clause: set off by a comma or dash, opening a sentence, or after
# "dear"/"my"/"oh" ("What do you think, Alice?", "Kindly look her up, Doctor,"); an alias that is a "your" title ("your
# Majesty") anywhere.
def _vocatives(lookup: dict[str, str]) -> re.Pattern | None:
    names = sorted((k for k in lookup if k not in (NARRATOR, UNKNOWN)), key=len, reverse=True)
    if not names:
        return None
    titles = "|".join(re.escape(n) for n in names if n.startswith("your ")) or r"(?!)"
    others = "|".join(re.escape(n) for n in names)
    return re.compile(rf"(?:(?:^|[,—–]\s*|{_SENTENCE_END}\s+|\b(?:dear|my|oh)\s+)(?P<name>{others})|\b(?P<title>{titles}))"
                      rf"(?=\s*(?:[,.!?—–;]|$))", re.IGNORECASE)


def _addressed(texts: list[str], vocatives: re.Pattern | None, lookup: dict[str, str]) -> set[str]:
    if vocatives is None:
        return set()
    return {lookup[(m.group("name") or m.group("title")).lower()] for text in texts for m in vocatives.finditer(text)}


# Whether a paragraph's last quote opens and never closes, so the same speaker carries on in the next paragraph.
def _left_open(text: str) -> bool:
    return text.count('"') % 2 == 1 or text.count("“") > text.count("”")


# Each paragraph as a turn, a short beat between turns, or None where an exchange can't run through it: a paragraph
# with no words, a long stretch of narration, a script line, or lines from more than one named speaker.
def _items(segments: list[SegmentedParagraph], lookup: dict[str, str], edited: dict[str, str]) -> list[Turn | _Beat | None]:
    vocatives = _vocatives(lookup)
    items: list[Turn | _Beat | None] = []
    for i, row in enumerate(segments):
        lines = [s for s in row.spans if s.kind == "dialogue"]
        first = row.spans[0] if row.spans else None
        if first is None or (lines and first.kind == "narration" and label_of(first.text)):
            items.append(None)
            continue
        if not lines:
            short = sum(len(s.text.split()) for s in row.spans) <= BEAT_MAX_WORDS
            items.append(_Beat(_leading_speaker(first.text, lookup)) if short else None)
            continue
        rules = attribution_rules(row, lookup, segments[i - 1] if i else None, segments[i + 1] if i + 1 < len(segments) else None)[0]
        told = {s.id: edited.get(s.id) or rules.get(s.id) for s in lines}
        settled = {line for line, who in told.items() if who not in (None, PRONOUN, UNKNOWN)}
        named = {told[line] for line in settled}
        if len(named) > 1:
            items.append(None)
            continue
        beat = _leading_speaker(first.text, lookup) if first.kind == "narration" else None
        items.append(Turn(paragraphs=[row.paragraph], lines=[s.id for s in lines], known=next(iter(named), beat),
                          addressed=_addressed([s.text for s in lines], vocatives, lookup), settled=settled,
                          bare=all(s.kind == "dialogue" for s in row.spans), left_open=_left_open(row.text)))
    return items


# Joins a paragraph whose quote was left open with the turn after it.
def _joined(items: list[Turn | _Beat | None]) -> list[Turn | _Beat | None]:
    joined: list[Turn | _Beat | None] = []
    for item in items:
        previous = joined[-1] if joined else None
        if isinstance(item, Turn) and isinstance(previous, Turn) and previous.left_open:
            joined[-1] = Turn(paragraphs=previous.paragraphs + item.paragraphs, lines=previous.lines + item.lines,
                              known=previous.known or item.known, addressed=previous.addressed | item.addressed,
                              settled=previous.settled | item.settled, bare=previous.bare and item.bare,
                              left_open=item.left_open)
            continue
        joined.append(item)
    return joined


# Splits the items into runs of turns: a beat may sit between two turns and names the next one's speaker, while a
# break, two beats in a row, or a third named speaker ends a run. Runs with fewer than MIN_BARE_LINES bare turns aren't
# exchanges.
def _runs(items: list[Turn | _Beat | None]) -> list[list[Turn]]:
    runs, run, beat = [], [], None
    for item in [*items, None]:
        if isinstance(item, Turn):
            if item.known is None and beat and beat.speaker:
                item.known = beat.speaker
            named = {t.known for t in run if t.known}
            if item.known and item.known not in named and len(named) == 2:
                runs.append(run)
                run = []
            run.append(item)
            beat = None
        elif isinstance(item, _Beat) and beat is None and run:
            beat = item
        else:
            runs.append(run)
            run, beat = [], item if isinstance(item, _Beat) else None
    return [r for r in runs if sum(t.bare for t in r) >= MIN_BARE_LINES]


# The run's two parties: the speakers its text names, then those its lines address, then the speakers attribute gave
# its lines most often, then the speakers just before it.
def _parties(run: list[Turn], rows: dict[int, AttributedParagraph], before: list[int]) -> tuple[str, str] | None:
    labelled = Counter(s.speaker for t in run for p in t.paragraphs if p in rows for s in rows[p].spans if s.id in t.lines)
    earlier = [s.speaker for p in reversed(before) if p in rows for s in rows[p].spans if s.kind == "dialogue"]
    ranked = [*(t.known for t in run), *(n for t in run for n in sorted(t.addressed)),
              *(name for name, _ in labelled.most_common()), *earlier]
    parties = list(dict.fromkeys(r for r in ranked if r and r != UNKNOWN))[:2]
    return (parties[0], parties[1]) if len(parties) == 2 else None


# Each turn's speaker by alternation outward from the anchors: a turn the text names, or one addressing only one party,
# which in a two-party exchange means the other spoke. None for a turn between two anchors that disagree, and for the
# whole run when it has no anchor.
def _alternation(run: list[Turn], parties: tuple[str, str]) -> tuple[list[str | None], list[bool]] | None:
    phases = {}
    for t, turn in enumerate(run):
        hit = turn.addressed & set(parties)
        party = parties.index(turn.known) if turn.known in parties else (1 - parties.index(hit.pop()) if len(hit) == 1 and not turn.known else None)
        if party is not None:
            phases[t] = (party - t) % 2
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


# The script's exchanges, found from the segments with no model; rows give hand edits and attribute's labels, which
# fill in a party the text doesn't name.
def find_exchanges(segments: list[SegmentedParagraph], rows: dict[int, AttributedParagraph], lookup: dict[str, str]) -> list[Exchange]:
    edited = {s.id: s.speaker for row in rows.values() for s in row.spans if s.edited and s.kind == "dialogue"}
    order = [row.paragraph for row in segments]
    position = {paragraph: i for i, paragraph in enumerate(order)}
    exchanges = []
    for run in _runs(_joined(_items(segments, lookup, edited))):
        start = position[run[0].paragraphs[0]]
        parties = _parties(run, rows, order[max(0, start - LEAD_IN_PARAGRAPHS):start])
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
                updates[line] = (speaker, bracketed, exchange.parties)
    changed = []
    for row in rows.values():
        spans = [_resolved(s, *updates[s.id]) if s.id in updates and not s.edited else s for s in row.spans]
        if spans != row.spans:
            changed.append(row.model_copy(update={"spans": spans}))
    return changed


# A model confident that a third person speaks keeps its pick for review: the scene may have more than two people.
def _resolved(span, speaker: str | None, bracketed: bool, parties: tuple[str, str]):
    if speaker is None:
        return span.model_copy(update={"needs_review": True})
    if span.speaker == speaker or span.speaker == UNKNOWN:
        return span.model_copy(update={"speaker": speaker, "needs_review": False})
    if span.speaker not in parties and (span.speaker_confidence or 0) >= SPEAKER_CONFIDENCE:
        return span.model_copy(update={"needs_review": True})
    return span.model_copy(update={"speaker": speaker, "needs_review": not bracketed, "speaker_confidence": None})
