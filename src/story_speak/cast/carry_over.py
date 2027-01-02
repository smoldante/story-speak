from dataclasses import dataclass, field
from difflib import SequenceMatcher

from story_speak.cast.attribution import apply_labels, plain_labels, speaker_lookup
from story_speak.cast.reviews import settle_questions
from story_speak.core.schema import ATTRIBUTED, CHAPTERS, SEGMENTS, UNKNOWN, AttributedParagraph, AttributedSpan, SegmentedParagraph, Span
from story_speak.core.store import Story
from story_speak.text.segment import split_paragraphs, split_spans

SIMILAR_TEXT = 0.6


# The script moved onto new segments: every row, how the changed paragraphs' lines fared (the same text, close text, or
# new), and which line ids moved, old to new.
@dataclass
class Carried:
    rows: list[AttributedParagraph]
    moved: dict[str, str] = field(default_factory=dict)
    exact: int = 0
    close: int = 0
    new: int = 0


# Pairs lines in order within a stretch that changed: each new line takes the likeliest later old line of its kind.
def _close_lines(old: list[AttributedSpan], new: list[Span]) -> dict[str, AttributedSpan]:
    paired, start = {}, 0
    for span in new:
        scored = [(SequenceMatcher(a=o.source, b=span.text).ratio(), i) for i, o in enumerate(old) if i >= start and o.kind == span.kind]
        score, index = max(scored, default=(0, 0))
        if score >= SIMILAR_TEXT:
            paired[span.id] = old[index]
            start = index + 1
    return paired


# Matches old lines to new ones across the whole story, by text and order rather than paragraph number, so a paragraph
# added above doesn't lose anything. Returns the lines with the same text and those with close text, by new line id.
def _matched(old: list[AttributedSpan], new: list[Span]) -> tuple[dict[str, AttributedSpan], dict[str, AttributedSpan]]:
    before, after = [(s.kind, s.source) for s in old], [(s.kind, s.text) for s in new]
    exact, close = {}, {}
    for op, i1, i2, j1, j2 in SequenceMatcher(a=before, b=after, autojunk=False).get_opcodes():
        if op == "equal":
            exact.update({span.id: match for span, match in zip(new[j1:j2], old[i1:i2])})
        elif op == "replace":
            close.update(_close_lines(old[i1:i2], new[j1:j2]))
    return exact, close


# An old line on its new text, keeping its review. A rewrite only survives the text it was written from, and a speaker
# only while they're in the cast; losing either flags the line. A suggestion only survives the text it was made for.
def carried_line(old: AttributedSpan, new: Span, same_text: bool, speakers: set[str]) -> AttributedSpan:
    rewrite_lost = old.action == "rewrite" and not same_text
    speaker = old.speaker if old.speaker in speakers else UNKNOWN
    return old.model_copy(update={
        "id": new.id, "source": new.text, "text": old.text if same_text else new.text,
        "speaker": speaker, "action": "keep" if rewrite_lost else old.action,
        "suggested": old.suggested if same_text else None,
        "needs_review": old.needs_review or rewrite_lost or speaker == UNKNOWN,
    })


# Moves the script onto changed segments without a model: paragraphs in `todo` are rebuilt from the old lines that match
# them, every other row stays, and a line with no match gets what the text's own rules say (a dialogue line they can't
# place stays unknown and flagged, never guessed).
def carry_over(previous: list[AttributedParagraph], segments: list[SegmentedParagraph], todo: set[int],
               lookup: dict[str, str]) -> Carried:
    exact, close = _matched([s for row in previous for s in row.spans], [s for p in segments for s in p.spans])
    speakers, kept = set(lookup.values()), {row.paragraph: row for row in previous}
    carried = Carried(rows=[])
    for position, paragraph in enumerate(segments):
        if paragraph.paragraph not in todo:
            carried.rows += [kept[paragraph.paragraph]] if paragraph.paragraph in kept else []
            continue
        labels = [label for label, s in zip(plain_labels(paragraph), paragraph.spans) if s.kind == "narration"]
        before = segments[position - 1] if position else None
        after = segments[position + 1] if position + 1 < len(segments) else None
        spans = []
        for span, fresh in zip(paragraph.spans, apply_labels(paragraph, labels, lookup, before, after).spans):
            old = exact.get(span.id) or close.get(span.id)
            spans.append(carried_line(old, span, span.id in exact, speakers) if old else fresh)
            carried.exact += span.id in exact
            carried.close += span.id in close and span.id not in exact
            carried.new += not old
            if old and old.id != span.id:
                carried.moved[old.id] = span.id
        carried.rows.append(AttributedParagraph(paragraph=paragraph.paragraph, spans=spans))
    return carried


# Carries the script onto changed segments and says what happened. Lines follow their text anywhere in the story, so a
# paragraph added above (a Clean edit that split one) shifts nothing; with `only`, just those paragraphs are rebuilt and
# every other row is left as it is. The script as it was is kept in attributed.jsonl.before-carry.
def carry_script(story: Story, only: set[int] | None = None) -> str:
    story.require("attribute")
    rows, segments, todo = story.attributed(), story.script_segments(), set(story.unattributed())
    if only is not None:
        todo &= only
    if not todo:
        return "The script already matches the segments; nothing to carry over."
    story.keep_attributed_copy("before-carry")
    carried = carry_over(rows, segments, todo, speaker_lookup(story.cast()))
    if only is not None:
        carried.rows = sorted({**{r.paragraph: r for r in rows}, **{r.paragraph: r for r in carried.rows}}.values(), key=lambda r: r.paragraph)
    story.write_attributed(carried.rows)
    follow_moved_lines(story, carried)
    settle_questions(story)
    return (f"Carried {len(todo)} paragraph{'s' if len(todo) != 1 else ''}: {carried.exact} lines unchanged, {carried.close} with "
            f"changed text, {carried.new} new; {len(carried.moved)} line ids moved.")


# The cleaned text split into paragraphs and spans, as the segment pass writes them.
def segmented(story: Story) -> list[SegmentedParagraph]:
    return [SegmentedParagraph(paragraph=i, text=text, spans=split_spans(text, i))
            for i, text in enumerate(split_paragraphs(story.cleaned_text()))]


# After a clean change, segments the story again. When paragraphs were split or joined, also moves the chapters that
# start after the change and carries the whole script onto the new numbers. Says what it did, or None when nothing changed.
def follow_clean_edit(story: Story) -> str | None:
    if not story.has(SEGMENTS):
        return None
    old, rows = story.segments(), segmented(story)
    if rows == old:
        return None
    if len(rows) == len(old):
        story.write_segments(rows)
        return "Segmented again."
    changed_at = next((i for i, (was, now) in enumerate(zip(old, rows)) if was.text != now.text), min(len(old), len(rows)))
    if story.has(CHAPTERS):
        shift = len(rows) - len(old)
        chapters = story.chapters()
        story.write_chapters(chapters.model_copy(update={"chapters": [
            c.model_copy(update={"start": max(changed_at, c.start + shift)}) if c.start > changed_at else c for c in chapters.chapters]}))
    story.write_segments(rows)
    moved = f"The paragraph count changed, so the story was segmented again ({len(rows)} paragraphs)."
    return f"{moved} {carry_script(story)}" if story.has(ATTRIBUTED) else moved


# Points voice changes and open speaker questions at the lines' new ids and text; question records move all at once, as
# one line's new id can be another's old one.
def follow_moved_lines(story: Story, carried: Carried):
    where = {span.id: (row.paragraph, span) for row in carried.rows for span in row.spans}
    changes = story.voice_changes()
    moved = [c.model_copy(update={"span_id": carried.moved[c.span_id], "paragraph": where[carried.moved[c.span_id]][0]})
             if c.span_id in carried.moved else c for c in changes]
    story.write_voice_changes(moved)
    stale = []
    for question in story.open_questions("span"):
        span_id = carried.moved.get(question.data.span, question.data.span)
        if span_id in where and (span_id != question.data.span or where[span_id][1].source != question.editable):
            stale.append((question, span_id))
    for question, _ in stale:
        story.record_question(question, "settled")
    for question, span_id in stale:
        paragraph, span = where[span_id]
        data = question.data.model_copy(update={"span": span_id, "paragraph": paragraph})
        story.record_question(question.model_copy(update={"id": f"span:{span_id}", "editable": span.source, "data": data}), "open")
