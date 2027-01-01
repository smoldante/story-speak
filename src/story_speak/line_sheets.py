import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import soundfile as sf
from pydantic import ValidationError

from story_speak.audio.processing import load_trimmed
from story_speak.audio.render import chunk_states, heard
from story_speak.audio.voices import resolve_voice
from story_speak.cast.carry_over import carry_script, segmented
from story_speak.core.schema import (
    ATTRIBUTED, CAST, AttributedParagraph, AttributedSpan, Cast, Character, CleanedParagraph, CleanOptions, ExportedLine, LineIndex, LineSheet,
    Narrator, SegmentedParagraph, SheetLine,
)
from story_speak.core.store import Story, StoryError
from story_speak.text.segment import split_paragraphs, split_spans

INDEX = "lines.json"


@dataclass
class ExportReport:
    written: int = 0
    unspoken: list[str] = field(default_factory=list)
    broken: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def read_line_sheet(path: Path) -> LineSheet:
    try:
        sheet = LineSheet.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as e:
        raise StoryError(f"{path} isn't a line sheet: {e}") from None
    ids = [line.id for line in sheet.lines]
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        raise StoryError(f"{path} uses these line ids more than once: {', '.join(repeated)}. Give each line its own id.")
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
# an earlier sheet up to date: lines edited in the viewer keep their edits, wherever they moved to.
def import_lines(story: Story, sheet: LineSheet, library: Path, voice: str | None = None) -> Story:
    if story.work.exists() and story.line_sheet() is None:
        raise StoryError(f"{story.work} is already a story that didn't come from a line sheet. Pick another folder.")
    paragraphs = [_quoted(line) for line in sheet.lines]
    text = "\n\n".join(paragraphs) + "\n"
    unusable = [line.id for line, paragraph in zip(sheet.lines, paragraphs) if not _is_one_spoken_line(paragraph)]
    if unusable or split_paragraphs(text) != paragraphs:
        raise StoryError(f"These lines don't read as one spoken line each: {', '.join(unusable) or 'unknown'}. Reword them.")

    if not story.work.exists():
        story.work.mkdir(parents=True)
        story.write_format()
        story.write_clean_options(CleanOptions(copy_edit=False))
    story.write_line_sheet(sheet)
    story.write_original(text)
    story.write_cleaned([CleanedParagraph(paragraph=i, original=p, cleaned=[p]) for i, p in enumerate(paragraphs)])
    story.write_cleaned_text()
    segments = segmented(story)
    story.write_segments(segments)
    _write_cast(story, sheet.speaker, library, voice)
    if story.has(ATTRIBUTED):
        carry_script(story)
    earlier = {row.paragraph: row for row in story.attributed()}
    story.write_attributed([_scripted(segment, line, sheet.speaker, earlier.get(segment.paragraph))
                            for segment, line in zip(segments, sheet.lines)])
    return story


def _write_cast(story: Story, speaker: str, library: Path, voice: str | None):
    if voice and not (library / voice / "default.wav").is_file():
        raise StoryError(f"{library} has no voice named {voice} with a default.wav. Pick one of its folders.")
    cast = story.cast() if story.has(CAST) else Cast(voice_library=os.path.relpath(library, story.work), narrator=Narrator())
    character = next((c for c in cast.characters if c.name == speaker), None) or Character(name=speaker)
    character = character.model_copy(update={"voice": voice or character.voice})
    story.write_cast(cast.model_copy(update={"characters": [character]}))


# The line's script: said by the speaker, in the sheet's delivery unless the line was edited by hand.
def _scripted(segment: SegmentedParagraph, line: SheetLine, speaker: str, earlier: AttributedParagraph | None) -> AttributedParagraph:
    span = segment.spans[0]
    kept = next((s for s in earlier.spans if s.id == span.id and s.source == span.text), None) if earlier else None
    if kept and kept.edited:
        scripted = kept.model_copy(update={"speaker": speaker})
    else:
        scripted = AttributedSpan(id=span.id, kind=span.kind, source=span.text, text=span.text, speaker=speaker,
                                  delivery=line.delivery, action="keep", needs_review=False, speaker_confidence=1.0)
    return AttributedParagraph(paragraph=segment.paragraph, spans=[scripted])


# Writes each line's audio as it's heard to folder as <id>.mp3, with an index of what each file says, and removes the
# files an earlier export's index names that no line has any more. Lines without current audio are left out.
def export_lines(story: Story, folder: Path) -> ExportReport:
    sheet = story.line_sheet()
    if sheet is None:
        raise StoryError(f"{story.name} didn't come from a line sheet, so it has no separate lines to export.")
    if story.unchunked():
        raise StoryError(f"{story.name}'s script changed since chunking. Run chunk and render first.")
    cast, chunks = story.cast(), story.chunk_plan().chunks
    clips = [resolve_voice(cast, story.work, c.speaker, c.delivery, c.kind).clip for c in chunks]
    states = chunk_states(story, chunks, clips, story.render_settings())
    spoken = [(chunk, path) for chunk, (state, path) in zip(chunks, states) if state == "current" and path]
    played = heard(story, [c for c, _ in spoken], [p for _, p in spoken], story.render_options().denoise)
    audio = {chunk.id: path for (chunk, _), path in zip(spoken, played)}
    raw = {chunk.id: path for chunk, path in spoken}

    folder.mkdir(parents=True, exist_ok=True)
    report, exported = ExportReport(), []
    for number, line in enumerate(sheet.lines):
        parts = [c for c in chunks if c.paragraph == number]
        if not parts or any(c.id not in audio for c in parts):
            report.unspoken.append(line.id)
            continue
        records = [story.render_record(raw[c.id]) for c in parts]
        if any(r and r.attempts and not r.attempts[r.kept].plausible for r in records):
            report.broken.append(line.id)
        seconds = _write_line(folder / f"{line.id}.mp3", [(audio[c.id], c.pause_after) for c in parts])
        exported.append(ExportedLine(id=line.id, text=line.text, file=f"{line.id}.mp3", seconds=seconds))
    report.written = len(exported)
    report.removed = _remove_dropped(folder, {line.file for line in exported})
    index = LineIndex(lines=exported)
    (folder / INDEX).write_text(json.dumps(index.model_dump(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return report


def _write_line(output: Path, parts: list[tuple[Path, float]]) -> float:
    sample_rate = sf.info(parts[0][0]).samplerate
    pieces = []
    for path, pause in parts:
        pieces += [load_trimmed(path), np.zeros(int(pause * sample_rate), dtype=np.float32)]
    wav = np.concatenate(pieces[:-1])
    sf.write(output, wav, sample_rate, format="MP3")
    return round(len(wav) / sample_rate, 2)


def _remove_dropped(folder: Path, kept: set[str]) -> list[str]:
    index = folder / INDEX
    if not index.is_file():
        return []
    earlier = LineIndex.model_validate_json(index.read_text(encoding="utf-8"))
    dropped = sorted({line.file for line in earlier.lines} - kept)
    for name in dropped:
        (folder / name).unlink(missing_ok=True)
    return dropped
