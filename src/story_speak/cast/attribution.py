import re
from collections.abc import Callable
from dataclasses import dataclass

from story_speak.core.schema import (
    ACTIONS,
    DELIVERIES,
    EVENT_TAGS,
    NARRATOR,
    PRONOUNS,
    UNKNOWN,
    AttributedParagraph,
    AttributedSpan,
    Cast,
    Character,
    Narrator,
    SegmentedParagraph,
    Span,
)
from story_speak.text.script_lines import label_of

CONTEXT_PARAGRAPHS = 3
_NOT_A_NAME_RE = re.compile(r"(?:the|a|an|my|his|her|its|our|your|their|some|that|this|one|another)\b", re.IGNORECASE)

CAST_SYSTEM = """You read fiction and list the named characters who speak aloud.
List only people the excerpt calls by a proper name (Holmes, Mrs. Hudson, Captain Ahab, Mom) who say something inside
quotation marks in the excerpt. Skip anyone known only by a role or description ("the guard", "a guy", "the old
man"), even when they speak. Skip anyone only talked about or remembered, places, objects, animals that don't talk,
groups, and the first-person narrator ("I"). Most excerpts have only a few; an empty list is fine.
One person per entry: never join names or things with "and". List each person once, however many lines they have.
- name: the fullest name the excerpt gives.
- aliases: {aliases}
- description: a few plain words on how they look, then a few on how they come across ("Tall, grey beard. Gruff, few
  words."); no story events or relationships.
- line: one thing they say in the excerpt, copied exactly from inside the quotation marks.
- pronouns: "he", "she" or "they" when the excerpt refers to them that way, otherwise "".
When a speaker is someone in "Characters found so far", use that exact name and put any new names for them in aliases.
narrator_name: the first-person narrator's name if the excerpt gives it, otherwise "".
narrator_pronouns: "he", "she" or "they" when other characters or the narration refer to the first-person narrator that
way, otherwise ""."""

NARRATION_SYSTEM = """You prepare fiction for a multi-voice audiobook, where each character's lines are read in their own voice. In the paragraph, dialogue is inside quotation marks; the listed narration spans sit next to it and mention speaking.

Return one entry for each listed span:
- action: "drop" when the span only attributes speech ("she said", "he whispered softly", "asked Tom"), since the voice already tells the listener who speaks. "rewrite" when it mixes attribution with something worth hearing ("she said, slamming the door" -> "She slammed the door."). Otherwise "keep".
- rewrite: the rewritten narration when action is "rewrite", otherwise ""."""


def strict_object(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


# The cast pass's output. Every list and string has a ceiling, the loose style's well past what the prompt asks for,
# so a model caught repeating itself (an alias list of "a letter writer", "a letter reader", ..., or one person listed
# again for each of their lines) stops instead of running out of tokens mid-string.
def cast_schema(list_limits: dict | None = None, name_limits: dict | None = None) -> dict:
    alias = {"type": "string", **(name_limits or {"maxLength": 60})}
    return strict_object(
        {
            "characters": {
                "type": "array",
                "maxItems": 12,
                "items": strict_object(
                    {
                        "name": {"type": "string", "maxLength": 60},
                        "aliases": {"type": "array", "items": alias, **(list_limits or {"maxItems": 6})},
                        "description": {"type": "string", "maxLength": 200},
                        "line": {"type": "string", "maxLength": 200},
                        "pronouns": {"type": "string", "enum": list(PRONOUNS)},
                    }
                ),
            },
            "narrator_name": {"type": "string", "maxLength": 60},
            "narrator_pronouns": {"type": "string", "enum": list(PRONOUNS)},
        }
    )


def narration_schema(paragraph: SegmentedParagraph, span_ids: list[str]) -> dict:
    longest = max(len(s.text) for s in paragraph.spans if s.id in span_ids)
    span = strict_object({"id": {"type": "string", "enum": span_ids}, "action": {"type": "string", "enum": ACTIONS},
                          "rewrite": {"type": "string", "maxLength": longest + 100}})
    return strict_object({"spans": {"type": "array", "items": span, "maxItems": len(span_ids)}})


MAX_TAG_WORDS = 8


# Whether a drop or rewrite takes out more than a speech tag's worth of words ("he whispered softly to the old woman"),
# which means the model cut narration worth hearing.
def cuts_too_much(label: dict, text: str) -> bool:
    kept = {"drop": "", "rewrite": label.get("rewrite", "")}.get(label["action"], text)
    return len(text.split()) - len(kept.split()) > MAX_TAG_WORDS


def _plain_words(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", text.lower()).split())


# Whether a name is a proper name the excerpt uses: capitalized, not a role or description ("the guard", "a guy"), and
# one of its capitalized words appears in the excerpt.
def is_named(name: str, excerpt: str) -> bool:
    name = name.strip()
    if not name[:1].isupper() or _NOT_A_NAME_RE.match(name):
        return False
    return any(re.search(rf"\b{re.escape(word)}\b", excerpt) for word in name.split() if word[:1].isupper())


# Keeps the named characters whose quoted line is in the excerpt's dialogue, so people only talked about or known by a
# role never join the cast, each with the paragraph that line is in.
def speaking_characters(found: list[dict], window: list[SegmentedParagraph]) -> list[dict]:
    spoken = [(row.paragraph, _plain_words(s.text)) for row in window for s in row.spans if s.kind == "dialogue"]
    excerpt = "\n".join(s.text for row in window for s in row.spans)
    kept = []
    for character in (c for c in found if is_named(c["name"], excerpt)):
        line = _plain_words(character["line"])
        paragraph = next((p for p, text in spoken if line and line in text), None)
        if paragraph is not None:
            kept.append(character | {"paragraph": paragraph})
    return kept


# One cast window's request: the characters earlier windows found, so the same person keeps one name, then the excerpt.
def cast_prompt(excerpt: str, known: list[Character]) -> str:
    lines = [f"- {c.name}{f' (also {", ".join(c.aliases)})' if c.aliases else ''}: {c.description}" for c in known]
    found = "Characters found so far:\n" + "\n".join(lines) + "\n\n" if known else ""
    return f"{found}Excerpt:\n\n{excerpt}"


# The first person of a joined name ("Holmes and the violin" -> "Holmes"); a name never holds two.
def _first_person(name: str) -> str:
    return re.split(r"\s+(?:and|&)\s+", name.strip(), maxsplit=1, flags=re.IGNORECASE)[0]


# Combines the characters found in separate windows: the same name found again adds its aliases. Characters that only
# share an alias stay apart, to merge by hand on the Cast tab.
def merge_cast(found: list[dict]) -> list[Character]:
    merged: dict[str, Character] = {}
    for character in found:
        names = [n.strip() for n in [_first_person(character["name"]), *character["aliases"]] if n.strip()]
        names = list(dict.fromkeys(n for n in names if n == _first_person(n)))
        if not names:
            continue
        entry = merged.setdefault(names[0].lower(), Character(name=names[0], description=character["description"].strip(),
                                                             found_in=character.get("paragraph"), found_line=character.get("line", "").strip(),
                                                             found_window=character.get("window", [])))
        known = {entry.name.lower(), *(a.lower() for a in entry.aliases)}
        entry.aliases += [n for n in names[1:] if n.lower() not in known]
        entry.description = entry.description or character["description"].strip()
        entry.pronouns = entry.pronouns or character.get("pronouns", "")
    return list(merged.values())


ALIAS_MAX_WORDS = 4
ALIAS_MAX_TOTAL = 8
ALIAS_MIN_MENTIONS = 2


def _mentions(alias: str, story_text: str) -> int:
    return len(re.findall(rf"(?<!\w){re.escape(alias)}(?!\w)", story_text, re.IGNORECASE))


# Keeps the short aliases the whole story uses more than once, most used first; a window alone can't judge that.
def recurring_aliases(characters: list[Character], story_text: str) -> list[Character]:
    text = " ".join(story_text.split())
    tidied = []
    for character in characters:
        short = [a for a in character.aliases if len(a.split()) <= ALIAS_MAX_WORDS]
        mentions = {alias: _mentions(alias, text) for alias in short}
        recurring = sorted((a for a in short if mentions[a] >= ALIAS_MIN_MENTIONS), key=lambda a: -mentions[a])
        tidied.append(character.model_copy(update={"aliases": recurring[:ALIAS_MAX_TOTAL]}))
    return tidied


# One way to run the cast pass: what the model is told, what its output may be, and the clean-up after merging.
@dataclass(frozen=True)
class CastStyle:
    system: str
    schema: dict
    tidy: Callable[[list[Character], str], list[Character]]


DEFAULT_CAST_STYLE = "loose"
CAST_STYLES = {
    "loose": CastStyle(
        CAST_SYSTEM.format(aliases="other names or nicknames used for the same person, maximum 5."),
        cast_schema(),
        lambda characters, story_text: characters,
    ),
    "strict": CastStyle(
        CAST_SYSTEM.format(
            aliases="other names or nicknames used for the same person, maximum 5. "
            "Not terms of endearment, insults or descriptions (honey, sweetheart, the old man)."
        ),
        cast_schema({"maxItems": 5}, {"maxLength": 40}),
        recurring_aliases,
    ),
}


_PLACEHOLDER_NARRATOR_NAMES = {"narrator", "the narrator", "i", "me", "unnamed", "unknown", "none", "n/a"}


# Builds the cast with an unnamed narrator; who the narrator is gets asked, never guessed (see narrator_candidates).
def build_cast(found: list[dict], voice_library: str, style: CastStyle = CAST_STYLES[DEFAULT_CAST_STYLE], story_text: str = "") -> Cast:
    characters = [c for c in style.tidy(merge_cast(found), story_text) if c.name.lower() not in _PLACEHOLDER_NARRATOR_NAMES]
    return Cast(voice_library=voice_library, narrator=Narrator(), characters=characters)


# The names the excerpts gave the first-person narrator, most often given first, with how many excerpts gave each.
def narrator_candidates(narrator_names: list[str]) -> list[tuple[str, int]]:
    counts: dict[str, tuple[str, int]] = {}
    for name in (n.strip() for n in narrator_names):
        if name and name.lower() not in _PLACEHOLDER_NARRATOR_NAMES:
            spelling, count = counts.get(name.lower(), (name, 0))
            counts[name.lower()] = (spelling, count + 1)
    return sorted(counts.values(), key=lambda pair: -pair[1])


def speaker_lookup(cast: Cast) -> dict[str, str]:
    lookup = {NARRATOR: NARRATOR, UNKNOWN: UNKNOWN}
    for name in cast.narrator.names:
        lookup[name.lower()] = NARRATOR
    for character in cast.characters:
        for name in [character.name, *character.aliases]:
            lookup[name.strip().lower()] = character.name
    return lookup


def describe_cast(cast: Cast) -> str:
    names = f", also called {', '.join(cast.narrator.names)}" if cast.narrator.names else ""
    who = f": {cast.narrator.description}" if cast.narrator.description else ""
    lines = [f"- {NARRATOR}: the narrator, who tells the story{names}{who}"]
    for character in cast.characters:
        aliases = f" (also: {', '.join(character.aliases)})" if character.aliases else ""
        lines.append(f"- {character.name}{aliases}: {character.description}")
    return "\n".join(lines)


# A paragraph as the script reads it, each span with its speaker, and its delivery unless only who speaks matters.
def describe_attributed(paragraph: AttributedParagraph, deliveries: bool = True) -> str:
    return "\n".join(f"[{s.speaker}{f', {s.delivery}' if deliveries else ''}] {s.text}" for s in paragraph.spans
                     if s.action != "drop")


def narration_prompt(paragraph: SegmentedParagraph, span_ids: list[str]) -> str:
    spans = "\n".join(f"{s.id}: {s.text}" for s in paragraph.spans if s.id in span_ids)
    return f"Paragraph:\n{paragraph.text}\n\nNarration spans:\n{spans}"


# Narration a rule doesn't settle but that mentions speaking, next to a line ("said he, catching the expression"):
# the only spans that need the model to write anything.
def unsettled_tags(paragraph: SegmentedParagraph, lookup: dict[str, str], before: SegmentedParagraph | None = None,
                   after: SegmentedParagraph | None = None) -> list[str]:
    if not any(s.kind == "dialogue" for s in paragraph.spans):
        return []
    _, actions, _ = attribution_rules(paragraph, lookup, before, after)
    return [s.id for s in paragraph.spans if s.kind == "narration" and s.id not in actions and _SPEECH_VERB_RE.search(s.text)]


# Every span kept as it is: narration the narrator's, dialogue's speaker left for the rules and the classifier.
def plain_labels(paragraph: SegmentedParagraph) -> list[dict]:
    return [{"id": s.id, "speaker": NARRATOR if s.kind == "narration" else UNKNOWN, "delivery": "neutral", "tags": [],
             "action": "keep", "rewrite": ""} for s in paragraph.spans]


_PRONOUNS = ("he", "she", "they")
_PRONOUN_RULES = {word: f"<{word}>" for word in _PRONOUNS}


# Whether a rule's speaker is a pronoun ("she said"), which leaves who it is to the cast's pronouns or the model.
def is_pronoun(rule: str | None) -> bool:
    return rule in _PRONOUN_RULES.values()


# Whether the pronoun a rule read can mean this speaker: a character whose pronouns match or aren't set, and the
# narrator only when their pronouns are set and match (a first-person narrator is "I" until the story says otherwise).
def pronoun_fits(rule: str, speaker: str, cast: Cast) -> bool:
    if speaker == NARRATOR:
        return cast.narrator.pronouns == rule.strip("<>")
    character = next((c for c in cast.characters if c.name == speaker), None)
    return character is None or character.pronouns in ("", rule.strip("<>"))


_INTRODUCING = r"(?:name['’]?s|name is|I['’]m|I am|call me)\s+"


def _cast_names(text: str, lookup: dict[str, str], before: str = "", after: str = r"(?!\w)") -> set[str]:
    names = sorted((k for k, who in lookup.items() if who != UNKNOWN and k not in (NARRATOR, UNKNOWN)), key=len, reverse=True)
    if not names:
        return set()
    pattern = rf"(?<!\w){before}({'|'.join(map(re.escape, names))}){after}"
    return {lookup[m.group(1).lower()] for m in re.finditer(pattern, text, re.IGNORECASE)}


# The cast members a line introduces as its speaker ("Name's Larry.", "I'm Larry").
def introduced_in(text: str, lookup: dict[str, str]) -> set[str]:
    return _cast_names(text, lookup, _INTRODUCING, r"(?![\w'’])")


# The cast members, narrator included, a line names, so almost certainly isn't said by: people talk to and about
# others by name, rarely themselves, unless they introduce themselves.
def named_in(text: str, lookup: dict[str, str]) -> set[str]:
    return _cast_names(text, lookup) - introduced_in(text, lookup)


SPEECH_VERBS = (
    r"(?:said|says|asked|asks|replied|answered|whispered|shouted|yelled|screamed|shrieked|cried|exclaimed|muttered|"
    r"murmured|called|added|teased|continued|laughed|sighed|snapped|mentioned|announced|gasped|told|began|insisted|"
    r"admitted|agreed|giggled|chuckled|snickered|groaned|growled|demanded|joked|suggested|stammered|breathed|spoke|"
    r"interrupted|explained|responded|remarked|observed|retorted|declared|repeated|pleaded|warned|wondered|stated|"
    r"noted|offered|urged|protested|objected|blurted)"
)
_SOUND_VERBS = {
    "laughed": "[laugh]", "giggled": "[chuckle]", "chuckled": "[chuckle]", "snickered": "[chuckle]", "sighed": "[sigh]",
    "gasped": "[gasp]", "groaned": "[groan]",
}
_SOUND_RE = re.compile(rf"\b(?:{'|'.join(_SOUND_VERBS)})\b")
_WHO = r"(?P<who>[Ii]|[Hh]e|[Ss]he|[Tt]hey|[A-Z][a-z]+(?: [A-Z][a-z]+)?)"
_OBJECT = r"(?:\s+(?:to\s+)?(?:me|him|her|them|us))?"
_ADVERB = r"(?:\s+(?:\w+ly|then|again|also|just|finally))?"
_TRAIL = r"[\s,.:;!?—–-]*$"
_LEAD = r"(?:(?:[A-Z][a-z]+,|[Tt]hen|[Aa]nd|[Ss]o|[Nn]ow|[Bb]ut|[Ff]inally|[Aa]t last),?\s+)*"
_TAG_RE = re.compile(rf"^{_LEAD}{_WHO}{_ADVERB}\s+{SPEECH_VERBS}{_OBJECT}{_ADVERB}{_TRAIL}")
_INVERTED_TAG_RE = re.compile(rf"^{_LEAD}{SPEECH_VERBS}\s+{_WHO}{_TRAIL}")
_ACTION_TAG_RE = re.compile(rf"^{_LEAD}{_WHO}\s+(?P<action>[^,]+?),?\s+and\s+{SPEECH_VERBS}{_OBJECT}{_ADVERB}{_TRAIL}")
_COLON_TAG_RE = re.compile(rf"^{_LEAD}{_WHO}{_ADVERB}\s+{SPEECH_VERBS}\b[^:\"“]*:\s*$")
_GOES_ON = r"(?=\s*(?:[,;—–.!?]|$)|\s+(?:without|with|as|while|before|after|in|from|then)\b)"
_OPENING_TAGS = (re.compile(rf"^{SPEECH_VERBS}\s+{_WHO}{_ADVERB}{_GOES_ON}"),
                 re.compile(rf"^{_WHO}{_ADVERB}\s+{SPEECH_VERBS}{_ADVERB}{_GOES_ON}"))
_BEAT_TAG_RE = re.compile(rf"^{_LEAD}{_WHO}{_ADVERB}\s+[a-z]+ed{_OBJECT}{_ADVERB}[.!?]?\s*$")
_SENTENCE_GAP_RE =re.compile(r"(?:(?<=[.!?…])|(?<=[.!?…][\"”’']))\s+")
_LEADS_IN = (":", ",", "—", "–", "--")


def _speaker_of(who: str, lookup: dict[str, str]) -> str | None:
    if who.lower() == "i":
        return NARRATOR
    if who.lower() in _PRONOUNS:
        return _PRONOUN_RULES[who.lower()]
    return lookup.get(who.lower()) or lookup.get(who.split()[-1].lower())


def _attributed_dialogue(spans: list[Span], index: int) -> list[str]:
    before = spans[index - 1] if index > 0 and spans[index - 1].kind == "dialogue" else None
    after = spans[index + 1] if index + 1 < len(spans) and spans[index + 1].kind == "dialogue" else None
    text = spans[index].text.rstrip()
    if after and text.endswith(":"):
        return [after.id]
    if after and text.endswith(","):
        return [after.id, *([before.id] if before and before.text.rstrip().endswith(",") else [])]
    return [s.id for s in (before or after,) if s]


# A speech tag in narration: the whole of it, or its last sentence when it leads into the quote after it ("He sat down.
# Then Holmes said:"). One ending in a colon may say how it's spoken ("she spoke in a warm, calm voice:"); that goes
# with it. Gives the match, whether it is a bare tag, and the narration before it.
def _read_tag(text: str, leads_into_quote: bool) -> tuple[re.Match, bool, str] | None:
    *head, tail = _SENTENCE_GAP_RE.split(text.strip()) if leads_into_quote else [text.strip()]
    tag = _TAG_RE.match(tail) or _INVERTED_TAG_RE.match(tail) or (_COLON_TAG_RE.match(tail) if leads_into_quote else None)
    match = tag or _ACTION_TAG_RE.match(tail)
    return (match, bool(tag), " ".join(head)) if match else None


def _tag_action(match: re.Match, tag: bool, head: str) -> tuple[str, str]:
    who = match.group("who")
    action = "" if tag else f"{who[0].upper()}{who[1:]} {match.group('action').strip(' ,')}."
    kept = " ".join(part for part in (head, action) if part)
    return ("rewrite", kept) if kept else ("drop", "")


def _leads_in(span: Span) -> bool:
    return span.kind == "narration" and span.text.rstrip().endswith(_LEADS_IN)


_DIRECTION_DELIVERIES = {
    "angry": "angry", "angrily": "angry", "furious": "angry", "furiously": "angry", "fiercely": "angry",
    "sharply": "angry", "indignantly": "angry", "shouting": "angry",
    "softly": "tender", "quietly": "tender", "gently": "tender", "tenderly": "tender", "sadly": "tender",
    "whispering": "tender", "whispers": "tender", "sorrowfully": "tender",
    "amused": "amused", "laughing": "amused", "laughs": "amused", "smiling": "amused", "airily": "amused",
    "lightly": "amused", "cheerfully": "amused",
    "excitedly": "excited", "eagerly": "excited", "excited": "excited", "hysterical": "excited", "hysterically": "excited",
    "curious": "curious", "curiously": "curious", "interest": "curious", "puzzled": "curious", "wondering": "curious",
    "sternly": "commanding", "commanding": "commanding", "firmly": "commanding", "overbearing": "commanding",
    "flirtatiously": "flirty", "coyly": "flirty", "archly": "flirty",
}


def _direction_delivery(direction: str) -> str | None:
    words = re.findall(r"[a-z]+", direction.lower())
    return next((_DIRECTION_DELIVERIES[w] for w in words if w in _DIRECTION_DELIVERIES), None)


def _label_speaker(name: str, lookup: dict[str, str]) -> str | None:
    folded = name.lower()
    unprefixed = re.sub(r"^(?:the|a|an) ", "", folded)
    return lookup.get(folded) or lookup.get(unprefixed) or lookup.get(folded.split()[-1])


# A script line's label leading its paragraph ("BETH (quietly):" then the quote): its speaker from the cast, the label
# dropped, and a delivery from words in its direction. Gives the speaker (None when the cast lacks it, so the line goes
# to review), the label's span id, and the fields.
def _label_rule(spans: list[Span], lookup: dict[str, str]) -> tuple[str | None, str, dict[str, str]] | None:
    if len(spans) < 2 or spans[0].kind != "narration" or spans[1].kind != "dialogue":
        return None
    label = label_of(spans[0].text)
    if not label:
        return None
    name, direction = label
    delivery = _direction_delivery(direction)
    return _label_speaker(name, lookup), spans[0].id, {"delivery": delivery} if delivery else {}


# Reads "I said," / "Holmes replied." / "He smiled and said," next to a quote, and a script label ("BETH:"): who spoke,
# and what to do with the tag. Narration after a quote that opens with a tag and goes on ("said Holmes, shutting his
# eyes", "murmured Holmes without looking up. For years…") names the quote's speaker but is kept as written, as does
# a one-verb sentence beside a quote ("She enthused.", "Holmes grinned."), whatever the verb.
# Narration ending in "said:" or "said," reaches across into the paragraph before or after when the quote is there, as
# in a story that sets "Then Holmes said:" on its own line. A sound in the tag ("Mary giggled.") becomes an event tag
# on the line, leading it when the tag comes first and trailing it otherwise, keyed by dialogue span id as the fields it sets.
def attribution_rules(
    paragraph: SegmentedParagraph, lookup: dict[str, str],
    before: SegmentedParagraph | None = None, after: SegmentedParagraph | None = None,
) -> tuple[dict[str, str], dict[str, tuple[str, str]], dict[str, dict[str, list[str]]]]:
    speakers, actions, sounds = {}, {}, {}
    own = paragraph.spans
    lead = before.spans[-1] if before and before.spans and own and own[0].kind == "dialogue" and _leads_in(before.spans[-1]) else None
    follow = after.spans[0] if after and after.spans and own and _leads_in(own[-1]) and after.spans[0].kind == "dialogue" else None
    spans = [*([lead] if lead else []), *own, *([follow] if follow else [])]
    labelled = _label_rule(own, lookup)
    if labelled:
        speaker, label_id, fields = labelled
        actions[label_id] = ("drop", "")
        speakers[own[1].id] = speaker or UNKNOWN
        sounds.update({own[1].id: fields} if fields else {})
    labelled_ids = {own[1].id} if labelled else set()
    for index, span in enumerate(spans):
        if span.kind != "narration" or span.id in actions:
            continue
        quote_after = index + 1 < len(spans) and spans[index + 1].kind == "dialogue"
        read = _read_tag(span.text, quote_after and _leads_in(span))
        if not read:
            after_quote = index and spans[index - 1].kind == "dialogue"
            opening = next((m for m in (r.match(span.text.strip()) for r in _OPENING_TAGS) if m), None) if after_quote else None
            found = opening or _BEAT_TAG_RE.match(span.text.strip())
            target = spans[index - 1] if after_quote else spans[index + 1] if quote_after else None
            speaker = _speaker_of(found.group("who"), lookup) if found and target else None
            if speaker and target and target.id not in labelled_ids and target.id not in speakers:
                speakers[target.id] = speaker
            continue
        match, tag, head = read
        targets = _attributed_dialogue(spans, index)
        speaker = _speaker_of(match.group("who"), lookup)
        sound = _SOUND_RE.search(match.string) if tag and not head else None
        taken = bool(targets) and all(speakers.get(t, speaker) != speaker for t in targets)
        if speaker and sound and (not targets or taken):
            who = _speaker_for_pronoun(NARRATOR, lookup) if is_pronoun(speaker) else speaker
            actions[span.id] = ("rewrite", "")
            sounds[span.id] = {"speaker": who, "text": "", "tags": [_SOUND_VERBS[sound.group()]], "needs_review": who == UNKNOWN}
            continue
        if not targets or not speaker:
            continue
        speakers.update({target: speaker for target in targets if target not in labelled_ids})
        actions[span.id] = _tag_action(match, tag, head)
        sound = _SOUND_RE.search(match.string, 0 if tag else match.end("action"))
        if sound:
            leads = quote_after and targets[0] == spans[index + 1].id
            sounds.setdefault(targets[0], {})["tags" if leads else "end_tags"] = [_SOUND_VERBS[sound.group()]]
    ids = {s.id for s in own}
    return ({k: v for k, v in speakers.items() if k in ids}, {k: v for k, v in actions.items() if k in ids},
            {k: v for k, v in sounds.items() if k in ids})


# The pronoun opening the narration right after each line ("Here." She held out the key…), by dialogue span id: a hint
# at who spoke, weaker than a tag.
def beat_pronouns(paragraph: SegmentedParagraph) -> dict[str, str]:
    beats = {}
    for line, after in zip(paragraph.spans, paragraph.spans[1:]):
        word = after.text.split(maxsplit=1)[0] if after.text.strip() else ""
        if line.kind == "dialogue" and after.kind == "narration" and word in ("He", "She", "They"):
            beats[line.id] = _PRONOUN_RULES[word.lower()]
    return beats


def _speaker_for_pronoun(model_speaker: str, lookup: dict[str, str]) -> str:
    if model_speaker not in (NARRATOR, UNKNOWN):
        return model_speaker
    characters = sorted(set(lookup.values()) - {NARRATOR, UNKNOWN})
    return characters[0] if len(characters) == 1 else UNKNOWN


TAG_MAX_WORDS = 6
_SPEECH_VERB_RE = re.compile(rf"\b{SPEECH_VERBS}\b", re.IGNORECASE)


# Whether narration is short enough, and about speaking enough, that the model may drop it without asking.
def looks_like_tag(text: str) -> bool:
    return len(text.split()) <= TAG_MAX_WORDS and bool(_SPEECH_VERB_RE.search(text))


def _resolve(span: Span, label: dict | None, lookup: dict[str, str], rule_speaker: str | None, rule_action) -> AttributedSpan:
    needs_review = label is None and not (rule_speaker or rule_action)
    label = label or {}
    delivery = label.get("delivery") if label.get("delivery") in DELIVERIES else "neutral"
    tags = [t for t in label.get("tags", []) if t in EVENT_TAGS] if span.kind == "dialogue" else []
    action, text, suggested = "keep", span.text, None

    if span.kind == "narration":
        speaker = NARRATOR
        rewrite = " ".join(label.get("rewrite", "").split())
        if rule_action:
            action, text = rule_action[0], rule_action[1] or span.text
        elif label.get("action") == "drop" and looks_like_tag(span.text):
            action = "drop"
        elif label.get("action") == "drop":
            suggested, needs_review = "", True
        elif label.get("action") == "rewrite" and rewrite and rewrite != span.text.strip():
            suggested, needs_review = rewrite, True
        elif label.get("action") == "rewrite" and not rewrite:
            needs_review = True
    else:
        speaker = lookup.get(label.get("speaker", "").strip().lower(), UNKNOWN)
        if is_pronoun(rule_speaker):
            speaker = _speaker_for_pronoun(speaker, lookup)
        elif rule_speaker:
            speaker = rule_speaker
        needs_review = needs_review or speaker == UNKNOWN

    return AttributedSpan.model_validate({
        "id": span.id, "kind": span.kind, "source": span.text, "text": text, "speaker": speaker,
        "delivery": delivery, "tags": tags, "action": action, "needs_review": needs_review, "suggested": suggested,
    })


# Sets a dialogue span's speaker from the classifier; anything below the confidence threshold goes to review.
def assign_speaker(row: AttributedParagraph, span_id: str, speaker: str, confidence: float, threshold: float) -> AttributedParagraph:
    update = {"speaker": speaker, "speaker_confidence": round(confidence, 3), "needs_review": confidence < threshold}
    spans = [s.model_copy(update=update) if s.id == span_id else s for s in row.spans]
    return row.model_copy(update={"spans": spans})


# Applies model labels to a segmented paragraph; explicit attribution in the text wins, anything doubtful is flagged, and
# the model's drops and rewrites of narration wait on the Script tab as suggestions, unless it's dropping a short speech tag.
def apply_labels(
    paragraph: SegmentedParagraph, labels: list[dict], lookup: dict[str, str],
    before: SegmentedParagraph | None = None, after: SegmentedParagraph | None = None,
) -> AttributedParagraph:
    by_id = {label["id"]: label for label in labels}
    speakers, actions, sounds = attribution_rules(paragraph, lookup, before, after)
    spans = [
        _resolve(span, by_id.get(span.id), lookup, speakers.get(span.id), actions.get(span.id)).model_copy(
            update=sounds.get(span.id, {}))
        for span in paragraph.spans
    ]
    return AttributedParagraph(paragraph=paragraph.paragraph, spans=spans)
