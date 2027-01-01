import json

import numpy as np
import pytest
import soundfile as sf
from story_speak.audio.render import StoryRenderer
from story_speak.audio.voices import resolve_voice
from story_speak.cast.script_edits import edit_span
from story_speak.core.schema import ENGINE_TEXT_PLANS, ChatterboxTurbo, LineSheet, RenderOptions, SheetLine
from story_speak.core.store import Story, StoryError
from story_speak.line_sheets import export_lines, import_lines
from story_speak.text.text_prep import rechunk


class Speaks:
    def synthesize(self, text, voice, continue_from, seed, sampling):
        assert continue_from is None
        return np.sin(np.arange(len(text) * 1600) / 9).astype(np.float32), 24000


def sheet(*lines: tuple[str, str, str]) -> LineSheet:
    return LineSheet(speaker="Irene Adler", lines=[SheetLine(id=i, text=t, delivery=d) for i, t, d in lines])


def rendered(story: Story):
    plan = ENGINE_TEXT_PLANS["chatterbox-turbo"]
    chunks = rechunk(story.previous_chunk_plan(), story.attributed(), [r.paragraph for r in story.attributed()], lambda: lambda t: [t], plan)
    story.write_chunk_plan(chunks)
    story.write_render_options(RenderOptions(denoise=False))
    clips = [resolve_voice(story.cast(), story.work, c.speaker, c.delivery, c.kind).clip for c in chunks.chunks]
    StoryRenderer(story, ChatterboxTurbo(continuity="fixed")).render(Speaks(), chunks.chunks, clips)


@pytest.fixture
def library(tmp_path):
    (tmp_path / "voices" / "irene").mkdir(parents=True)
    sf.write(tmp_path / "voices" / "irene" / "default.wav", np.zeros(24000, dtype=np.float32), 24000)
    return tmp_path / "voices"


# Catches a delivery picked by hand being lost, or landing on another line, when lines are added above it; and an
# unedited line ignoring the sheet's new delivery.
def test_importing_again_keeps_edits_on_their_lines(tmp_path, library):
    story = import_lines(Story(tmp_path / "work"), sheet(("a", "Good night, Mr. Holmes.", "neutral"), ("b", "You are very kind.", "neutral")),
                         library, "irene")
    row = story.attributed()[0]
    story.save_attributed(edit_span(row, row.spans[0].id, "Irene Adler", "amused", False))

    import_lines(story, sheet(("c", "Pray come in.", "curious"), ("a", "Good night, Mr. Holmes.", "neutral"), ("b", "You are very kind.", "tender")),
                 library)

    assert [(r.spans[0].text, r.spans[0].delivery) for r in story.attributed()] == [
        ("Pray come in.", "curious"), ("Good night, Mr. Holmes.", "amused"), ("You are very kind.", "tender")]
    assert story.cast().characters[0].voice == "irene" and story.unattributed() == []


# Catches the index naming the wrong file for a line, a line without audio being indexed, and a dropped line's file
# staying behind or someone else's file being removed.
def test_export_writes_one_file_per_line_and_removes_only_its_own_old_ones(tmp_path, library):
    out = tmp_path / "out"
    story = import_lines(Story(tmp_path / "work"), sheet(("a", "Good night, Mr. Holmes.", "neutral"), ("b", "You are “very” kind.", "neutral")), library, "irene")
    rendered(story)
    export_lines(story, out)
    (out / "other.mp3").write_bytes(b"theirs")
    import_lines(story, sheet(("b", "You are “very” kind.", "neutral"), ("c", "Pray come in.", "neutral")), library)
    with pytest.raises(StoryError, match="Run chunk"):
        export_lines(story, out)
    rendered(story)
    next(story.path("audio").glob("0002_*.wav")).unlink()
    report = export_lines(story, out)

    assert (report.written, report.unspoken, report.removed) == (1, ["c"], ["a.mp3"])
    assert sorted(p.name for p in out.iterdir()) == ["b.mp3", "lines.json", "other.mp3"]
    assert json.loads((out / "lines.json").read_text())["lines"][0]["text"] == "You are “very” kind."


# Catches a prose story being overwritten by a sheet.
def test_a_sheet_never_replaces_a_prose_story(tmp_path, library):
    story = Story(tmp_path / "work")
    story.work.mkdir()
    story.write_original("To Sherlock Holmes she is always the woman.")
    with pytest.raises(StoryError, match="didn't come from a line sheet"):
        import_lines(story, sheet(("a", "Good night.", "neutral")), library)
    assert story.original().startswith("To Sherlock")
