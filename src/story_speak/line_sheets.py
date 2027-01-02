import json
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf
from pydantic import ValidationError

from story_speak.audio.processing import TRIM_TOP_DB
from story_speak.audio.render import chunk_states, heard, respell
from story_speak.audio.sounds import SoundError, SoundTimer, write_labels
from story_speak.audio.voice_changes import chunk_effects, chunk_overlays
from story_speak.audio.voices import library_voices, resolve_voice
from story_speak.cast.carry_over import SIMILAR_TEXT, carried_line, segmented
from story_speak.core.schema import (
    CAST, AttributedParagraph, AttributedSpan, Cast, Character, CleanedParagraph, CleanOptions, ExportedLine, LineIndex, LineSheet,
    Narrator, SegmentedParagraph, SegmentEdit, SheetLine, TimedSound,
)
from story_speak.core.store import Story, StoryError
from story_speak.core.util import progress
from story_speak.text.segment import split_paragraphs, split_spans

INDEX = "lines.json"


@dataclass
class ExportReport:
    written: int = 0
    unspoken: list[str] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    tagged: list[str] = field(default_factory=list)
    untimed: list[str] = field(default_factory=list)


def read_line_sheet(path: Path) -> LineSheet:
    try:
        content = path.read_bytes()
    except OSError as e:
        raise StoryError(f"Can't read the line sheet {path}: {e}") from None
    return parse_line_sheet(content, str(path))


# A line sheet from its JSON; source names it in errors.
def parse_line_sheet(content: bytes, source: str) -> LineSheet:
    try:
        sheet = LineSheet.model_validate_json(content)
    except ValidationError as e:
        raise StoryError(f"{source} isn't a line sheet: {e}") from None
    ids = [line.id for line in sheet.lines]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise StoryError(f"{source} uses these line ids more than once: {', '.join(repeated)}. Give each line its own id.")
    return sheet


# A line as the paragraph that holds it: one quoted span, with any quotes inside it nested as single ones.
def _quoted(line: SheetLine) -> str:
    text = " ".join(line.text.split())
    for mark in '"“”':
        text = text.replace(mark, "'")
    return f'"{text}"'


# Whether segment reads a paragraph as one line of speech with every word in it; it may trim dots from the ends.
def _is_one_spoken_line(paragraph: str) -> bool:
    words = lambda text: re.findall(r"\w+", text)
    return [(span.kind, words(span.text)) for span in split_spans(paragraph, 0)] == [("dialogue", words(paragraph))]


# Turns a sheet into a story with one paragraph per line, all said by the sheet's speaker, or brings a story made from
# an earlier sheet up to date: lines edited in the viewer keep their edits and effects, wherever they moved to.
def import_lines(story: Story, sheet: LineSheet, library: Path, voice: str | None = None) -> Story:
    if story.work.exists() and story.line_sheet() is None:
        raise StoryError(f"{story.work} is already a story that didn't come from a line sheet. Pick another folder.")
    paragraphs = [_quoted(line) for line in sheet.lines]
    text = "\n\n".join(paragraphs) + "\n"
    unusable = [line.id for line, paragraph in zip(sheet.lines, paragraphs) if not _is_one_spoken_line(paragraph)]
    if unusable or split_paragraphs(text) != paragraphs:
        raise StoryError(f"These lines don't read as one spoken line each: {', '.join(unusable) or 'unknown'}. Reword them.")
    if voice and voice not in library_voices(library):
        raise StoryError(f"{library} has no voice named {voice} with a default.wav. Pick one of its folders.")

    if not story.work.exists():
        story.work.mkdir(parents=True)
        story.write_format()
        story.write_clean_options(CleanOptions(copy_edit=False))
    earlier = _earlier_lines(story, sheet)
    reused = {n: earlier[line.id] for n, line in enumerate(sheet.lines) if line.id in earlier and earlier[line.id].text == line.text}
    changes, overlays = story.voice_changes(), story.line_overlays()
    was, speaker = _speakers(story, sheet)
    story.keep_attributed_copy("before-carry")
    story.write_line_sheet(sheet)
    story.write_original(text)
    story.write_cleaned([reused[n].cleaned.model_copy(update={"paragraph": n}) if n in reused
                         else CleanedParagraph(paragraph=n, original=p, cleaned=[p]) for n, p in enumerate(paragraphs)])
    story.write_cleaned_text()
    segments = segmented(story)
    story.write_segments(segments)
    story.write_segment_edits([_moved_edit(line.edit, n) for n, line in reused.items() if line.edit])
    _write_cast(story, was, speaker, library, voice)

    rows, moved = [], {}
    for n, (segment, line) in enumerate(zip(segments, sheet.lines)):
        before = earlier.get(line.id)
        if n in reused and before:
            rows.append(_moved_row(before.row, n, line, was, speaker))
            moved.update({s.id: {"paragraph": n, "span_id": _moved_id(s.id, n)} for s in before.row.spans})
            continue
        span = before.edited_span() if before else None
        rows.append(_scripted(segment, line, was, speaker, span))
        if before:
            moved[(span or before.row.spans[0]).id] = {"paragraph": n, "span_id": segment.spans[0].id}
    story.write_attributed(rows)
    story.write_voice_changes([c.model_copy(update={**moved[c.span_id], "speaker": speaker if c.speaker == was else c.speaker})
                               for c in changes if c.span_id in moved])
    story.write_line_overlays([o.model_copy(update=moved[o.span_id]) for o in overlays if o.span_id in moved])
    return story


# A line as it was before an update: what its sheet said, and what the viewer's edits made of it.
@dataclass
class EarlierLine:
    text: str
    cleaned: CleanedParagraph
    edit: SegmentEdit | None
    row: AttributedParagraph

    def edited_span(self) -> AttributedSpan | None:
        return next((s for s in self.row.spans if s.edited), None)

    def reworded(self) -> bool:
        return self.edit is not None or self.cleaned.cleaned != [self.cleaned.original]


# The story's lines before this sheet, by their ids in the sheet; a line given a new id is found by its text.
def _earlier_lines(story: Story, sheet: LineSheet) -> dict[str, EarlierLine]:
    before = story.line_sheet()
    if before is None:
        return {}
    if len(story.segments()) not in (0, len(before.lines)):
        raise StoryError(f"An edit on {story.name}'s Clean tab split a line into more than one paragraph. Make it one paragraph "
                         "again, then update.")
    cleaned, edits = {row.paragraph: row for row in story.cleaned()}, story.segment_edits()
    rows = {row.paragraph: row for row in story.attributed() if row.spans}
    by_id = {line.id: EarlierLine(line.text, cleaned[n], edits.get(n), rows[n])
             for n, line in enumerate(before.lines) if n in cleaned and n in rows}
    ids = {line.id for line in sheet.lines}
    renamed = {line.text: by_id[line.id] for line in before.lines if line.id in by_id and line.id not in ids}
    found = {line.id: by_id.get(line.id) or renamed.pop(line.text, None) for line in sheet.lines}
    return {line_id: line for line_id, line in found.items() if line}


# The lines whose wording you edited and whose text the new sheet changes, so the sheet's replaces yours.
def replaced_wording(story: Story, sheet: LineSheet) -> list[str]:
    earlier = _earlier_lines(story, sheet)
    return [line.id for line in sheet.lines if line.id in earlier and earlier[line.id].reworded() and earlier[line.id].text != line.text]


# Who says the lines now and who will: the sheet's speaker, by the name the Cast tab gave them while the sheet keeps its own.
def _speakers(story: Story, sheet: LineSheet) -> tuple[str, str]:
    before = story.line_sheet()
    if before is None or not story.has(CAST):
        return sheet.speaker, sheet.speaker
    names = {c.name for c in story.cast().characters}
    lines = Counter(s.speaker for row in story.attributed() for s in row.spans if s.speaker in names)
    was = before.speaker if before.speaker in names or not lines else lines.most_common(1)[0][0]
    return was, was if sheet.speaker == before.speaker else sheet.speaker


# A span id in the paragraph its line moved to; ids start with their paragraph's number.
def _moved_id(span_id: str, paragraph: int) -> str:
    return re.sub(r"^p\d+", f"p{paragraph}", span_id)


def _moved_edit(edit: SegmentEdit, paragraph: int) -> SegmentEdit:
    return edit.model_copy(update={
        "paragraph": paragraph, "spans": [s.model_copy(update={"id": _moved_id(s.id, paragraph)}) for s in edit.spans],
        "skipped": [_moved_id(s, paragraph) for s in edit.skipped],
    })


# A line's script where it is now, its unedited parts in the sheet's delivery.
def _moved_row(row: AttributedParagraph, paragraph: int, line: SheetLine, was: str, speaker: str) -> AttributedParagraph:
    return row.model_copy(update={"paragraph": paragraph, "spans": [
        s.model_copy(update={"id": _moved_id(s.id, paragraph), "speaker": speaker if s.speaker == was else s.speaker,
                             "delivery": s.delivery if s.edited or s.kind == "narration" else line.delivery}) for s in row.spans]})


# Why a new sheet may be the wrong file for a story made from another: a different speaker, most ids renamed, or most
# lines gone. Empty for an ordinary update.
def sheet_warnings(before: LineSheet, sheet: LineSheet) -> list[str]:
    texts, by_id, total = {line.text for line in sheet.lines}, {line.id: line.text for line in sheet.lines}, len(before.lines)
    similar = lambda line: line.id in by_id and SequenceMatcher(a=line.text, b=by_id[line.id]).ratio() >= SIMILAR_TEXT
    renamed = sum(line.id not in by_id and line.text in texts for line in before.lines)
    kept = sum(line.text in texts or similar(line) for line in before.lines)
    warnings = []
    if sheet.speaker != before.speaker:
        warnings.append(f"The speaker changes from {before.speaker} to {sheet.speaker}, who gets the built-in voice until you pick "
                        "one on the Cast tab.")
    if renamed * 2 > total:
        warnings.append(f"{renamed} of the {total} current lines have new ids, so their mp3s are renamed.")
    if kept * 2 < total:
        warnings.append(f"Only {kept} of the {total} current lines are in the new file, even reworded. The others lose their edits and audio.")
    return warnings


# Puts the speaker in the cast in place of who said the lines before, keeping everyone else.
def _write_cast(story: Story, was: str, speaker: str, library: Path, voice: str | None):
    cast = story.cast() if story.has(CAST) else Cast(voice_library=os.path.relpath(library, story.work), narrator=Narrator())
    character = next((c for c in cast.characters if c.name == speaker), None) or Character(name=speaker)
    character = character.model_copy(update={"voice": voice or character.voice})
    story.write_cast(cast.model_copy(update={"characters": [character, *(c for c in cast.characters if c.name not in (was, speaker))]}))


# The line's script: said by the speaker, in the sheet's delivery unless the line was edited by hand.
def _scripted(segment: SegmentedParagraph, line: SheetLine, was: str, speaker: str, earlier: AttributedSpan | None) -> AttributedParagraph:
    span = segment.spans[0]
    if earlier and earlier.edited:
        said_by = speaker if earlier.speaker == was else earlier.speaker
        scripted = carried_line(earlier.model_copy(update={"speaker": said_by}), span, earlier.source == span.text, {said_by})
    else:
        scripted = AttributedSpan(id=span.id, kind=span.kind, source=span.text, text=span.text, speaker=speaker,
                                  delivery=line.delivery, action="keep", needs_review=False, speaker_confidence=1.0)
    return AttributedParagraph(paragraph=segment.paragraph, spans=[scripted])


# Writes each line's audio as it's heard to folder as <id>.mp3, with an index of what each file says, and removes the
# files an earlier export's index names that no line has any more. Lines without current audio are left out. With a timer,
# the index and an <id>.txt beside the mp3 also say when each sound is heard, except in lines it can't time.
def export_lines(story: Story, folder: Path, timer: SoundTimer | None = None) -> ExportReport:
    sheet = story.line_sheet()
    if sheet is None:
        raise StoryError(f"{story.name} didn't come from a line sheet, so it has no separate lines to export.")
    if story.unchunked():
        raise StoryError(f"{story.name}'s script changed since chunking. Run chunk and render first.")
    cast, chunks = story.cast(), story.chunk_plan().chunks
    clips = [resolve_voice(cast, story.work, c.speaker, c.delivery, c.kind).clip for c in chunks]
    states = chunk_states(story, chunks, clips, story.render_settings())
    spoken = [(chunk, path) for chunk, (state, path) in zip(chunks, states) if state == "current" and path]
    denoise = story.render_options().denoise
    played = heard(story, [c for c, _ in spoken], [p for _, p in spoken], denoise)
    audio = {chunk.id: path for (chunk, _), path in zip(spoken, played)}
    raw = {chunk.id: path for chunk, path in spoken}
    effects = {c.id: pair for c, *pair in zip(chunks, chunk_effects(story, chunks), chunk_overlays(story, chunks))}
    respellings = story.pronunciations().respellings

    folder.mkdir(parents=True, exist_ok=True)
    report, exported = ExportReport(), []
    for line in exported_lines(folder):
        if line.sounds is not None:
            _labels_file(folder, line.id).unlink(missing_ok=True)
    for number, line in enumerate(sheet.lines):
        if timer:
            progress("Timing line", number + 1, len(sheet.lines))
        parts = [c for c in chunks if c.paragraph == number]
        if not parts or any(c.id not in audio for c in parts):
            report.unspoken.append(line.id)
            continue
        records = [story.render_record(raw[c.id]) for c in parts]
        if any(r and r.attempts and not r.attempts[r.kept].plausible for r in records):
            report.broken.append(line.id)
        seconds, placed = _write_line(folder / f"{line.id}.mp3", [(audio[c.id], c.pause_after) for c in parts])
        entry = ExportedLine(id=line.id, text=line.text, file=f"{line.id}.mp3", seconds=seconds)
        exported.append(entry)
        if not timer:
            continue
        try:
            timed = [timer.heard(story, raw[c.id], audio[c.id], r.text if r else respell(c.text, respellings), denoise, *effects[c.id])
                     for c, r in zip(parts, records)]
        except SoundError as e:
            report.untimed.append(f"{line.id} ({e})")
            continue
        entry.sounds = [s for (sounds, _), place in zip(timed, placed) for s in place.put(sounds)]
        entry.tags = [t for (_, tags), place in zip(timed, placed) for t in place.put(tags)]
        write_labels(_labels_file(folder, line.id), entry.sounds, entry.tags)
        if entry.tags:
            report.tagged.append(line.id)
    report.written = len(exported)
    report.removed = _remove_dropped(folder, {line.file for line in exported})
    index = LineIndex(lines=exported)
    (folder / INDEX).write_text(json.dumps(index.model_dump(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return report


# Where a take's audio is in its line: shift turns seconds of the take into seconds of the line.
@dataclass
class Placed:
    shift: float
    start: float
    end: float

    # The take's timed sounds in the line's seconds, without any in the silence trimmed off its ends.
    def put(self, timed: list[TimedSound]) -> list[TimedSound]:
        within = lambda t: round(min(max(t + self.shift, self.start), self.end), 2)
        return [(name, within(start), within(end)) for name, start, end in timed if within(start) < within(end)]


def _write_line(output: Path, parts: list[tuple[Path, float]]) -> tuple[float, list[Placed]]:
    sample_rate = sf.info(parts[0][0]).samplerate
    pieces, placed, at = [], [], 0
    for path, pause in parts:
        wav, (first, _) = librosa.effects.trim(sf.read(path, dtype="float32")[0], top_db=TRIM_TOP_DB)
        placed.append(Placed((at - first) / sample_rate, at / sample_rate, (at + len(wav)) / sample_rate))
        silence = np.zeros(int(pause * sample_rate), dtype=np.float32)
        pieces += [wav, silence]
        at += len(wav) + len(silence)
    wav = np.concatenate(pieces[:-1])
    sf.write(output, wav, sample_rate, format="MP3")
    return round(len(wav) / sample_rate, 2), placed


# The lines an exported folder's index names; none before the first export.
def exported_lines(folder: Path) -> list[ExportedLine]:
    index = folder / INDEX
    return LineIndex.model_validate_json(index.read_text(encoding="utf-8")).lines if index.is_file() else []


def _labels_file(folder: Path, line_id: str) -> Path:
    return folder / f"{line_id}.txt"


def _remove_dropped(folder: Path, kept: set[str]) -> list[str]:
    dropped = sorted({line.file for line in exported_lines(folder)} - kept)
    for name in dropped:
        (folder / name).unlink(missing_ok=True)
    return dropped
