import json
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from story_speak import pipeline
from story_speak.audio.render import StoryRenderer, chunk_states
from story_speak.audio.sounds import MODEL_SOUNDS, SoundTimer, align
from story_speak.audio.voices import resolve_voice
from story_speak.cast.script_edits import edit_span
from story_speak.core.schema import ENGINE_TEXT_PLANS, LINE_SHEET,ChatterboxTurbo, LineOverlay, LineSheet, RenderOptions, SheetLine, VoiceChange
from story_speak.core.settings import Settings
from story_speak.core.store import Story, StoryError
from story_speak.runtime.jobs import Job
from story_speak.runtime.story_jobs import PIPELINE
from story_speak.line_sheets import export_lines, import_lines
from story_speak.text.text_prep import rechunk
from story_speak.web import app as webapp
from story_speak.web import server


class Speaks:
    def synthesize(self, text, voice, continue_from, seed, sampling):
        assert continue_from is None
        return np.sin(np.arange(len(text) * 1600) / 9).astype(np.float32), 24000


def sheet(*lines: tuple[str, str, str]) -> LineSheet:
    return LineSheet(speaker="Irene Adler", lines=[SheetLine(id=i, text=t, delivery=d) for i, t, d in lines])


def rechunked(story: Story):
    plan = ENGINE_TEXT_PLANS["chatterbox-turbo"]
    chunks = rechunk(story.previous_chunk_plan(), story.attributed(), [r.paragraph for r in story.attributed()], lambda: lambda t: [t], plan)
    story.write_chunk_plan(chunks)
    return chunks.chunks


def rendered(story: Story):
    chunks = rechunked(story)
    story.write_render_options(story.render_options().model_copy(update={"denoise": False}))
    clips = [resolve_voice(story.cast(), story.work, c.speaker, c.delivery, c.kind).clip for c in chunks]
    StoryRenderer(story, ChatterboxTurbo(continuity="fixed")).render(Speaks(), chunks, clips)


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


# Catches an edit or a voice effect staying behind, or landing on another line, when lines swap places, are reworded, get
# a new id or go.
def test_edits_and_effects_follow_a_line_by_its_id(tmp_path, library):
    a, b, c = ("a", "Good night, Mr. Holmes.", "neutral"), ("b", "You are very kind.", "neutral"), ("c", "Pray come in.", "neutral")
    story = import_lines(Story(tmp_path / "work"), sheet(a, b, c), library, "irene")
    for row, delivery in zip(story.attributed(), ("amused", "tender", "angry")):
        story.save_attributed(edit_span(row, row.spans[0].id, "Irene Adler", delivery, False))
    spans = [row.spans[0].id for row in story.attributed()]
    story.write_line_overlays([LineOverlay(paragraph=n, span_id=s, effect=f"effect-{n}") for n, s in enumerate(spans)])
    story.write_voice_changes([VoiceChange(paragraph=n, span_id=s, speaker="Irene Adler", effect=f"effect-{n}") for n, s in enumerate(spans)])

    import_lines(story, sheet(("c2", *c[1:]), ("n", "Who is there?", "curious"), ("a", "Good evening to you, sir.", "neutral")), library)

    assert [(r.spans[0].text, r.spans[0].delivery) for r in story.attributed()] == [
        ("Pray come in.", "angry"), ("Who is there?", "curious"), ("Good evening to you, sir.", "amused")]
    now = [row.spans[0].id for row in story.attributed()]
    placed = [(0, now[0], "effect-2"), (2, now[2], "effect-0")]
    assert [(o.paragraph, o.span_id, o.effect) for o in story.line_overlays()] == placed
    assert [(v.paragraph, v.span_id, v.effect) for v in story.voice_changes()] == placed


# Catches an update putting the sheet's wording back over words edited or split in the viewer, such an edit not following
# its line, the sheet's own new wording not winning (or winning without a warning), and the cast losing a renamed
# speaker's voice or an added character.
def test_wording_and_cast_edits_survive_an_update(tmp_path, library, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(server, "load_settings", lambda: Settings(work_root=str(work), voices=str(library)))
    monkeypatch.setattr(webapp.runner, "jobs", [])
    http = TestClient(webapp.app)
    a, b, c = ("a", "Good night, Mr. Holmes.", "neutral"), ("b", "You are very kind.", "neutral"), ("c", "Pray come in. Sit down.", "neutral")
    story = import_lines(Story(work / "irene"), sheet(a, b, c), library, "irene")
    http.post("/story/irene/clean/0", data={"choice": "e", "text": '"Good night, dear Mr. Holmes."'})
    http.post("/story/irene/paragraphs/1/spans/p1s0", data={"text": "You are ever so kind.", "kind": "dialogue"})
    http.post("/story/irene/paragraphs/2/spans/p2s0", data={"text": '"Pray come in." "Sit down."', "kind": "dialogue"})
    http.post("/story/irene/carry", data={"paragraphs": "0-2"})
    http.post("/story/irene/script/p2s0a/speaker", data={"speaker": "Irene Adler"})
    http.post("/story/irene/script/p2s0b", data={"speaker": "Irene Adler", "delivery": "angry"})
    http.post("/story/irene/cast/Irene Adler/rename", data={"new_name": "Irene"})
    http.post("/story/irene/characters", data={"character": "Mary"})
    said = lambda: [[(s.text, s.delivery, s.speaker) for s in row.spans] for row in story.attributed()]
    good_night, kind = [("Good night, dear Mr. Holmes.", "neutral", "Irene")], [("You are ever so kind.", "neutral", "Irene")]
    come_in = [("Pray come in.", "neutral", "Irene"), ("Sit down.", "angry", "Irene")]
    assert said() == [good_night, kind, come_in]
    upload = lambda new, **data: http.post("/story/irene/line-sheet", files={"file": ("new.json", new.model_dump_json())}, data=data)

    assert "HX-Redirect" in upload(sheet(a, b, c)).headers
    assert said() == [good_night, kind, come_in] and story.unattributed() == []
    assert "HX-Redirect" in upload(sheet(c, ("n", "Who is there?", "curious"), a, b)).headers
    assert said() == [come_in, [("Who is there?", "curious", "Irene")], good_night, kind] and story.unattributed() == []
    assert [(ch.name, ch.voice) for ch in story.cast().characters] == [("Irene", "irene"), ("Mary", None)]

    reworded = sheet(c, ("n", "Who is there?", "curious"), a, ("b", "You are very good.", "neutral"))
    assert "replaces wording you edited in 1 line: b" in upload(reworded).text and said()[3] == kind
    upload(reworded, confirm="true")
    assert said() == [come_in, [("Who is there?", "curious", "Irene")], good_night, [("You are very good.", "neutral", "Irene")]]


# Catches the wrong file replacing a story's lines unasked, an ordinary update being held up, or one landing mid-render.
def test_update_script_warns_before_a_sheet_that_looks_like_the_wrong_file(tmp_path, library, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(server, "load_settings", lambda: Settings(work_root=str(work), voices=str(library)))
    monkeypatch.setattr(webapp.runner, "jobs", [])
    http = TestClient(webapp.app)
    lines = [("a", "Good night, Mr. Holmes.", "neutral"), ("b", "You are very kind.", "neutral"), ("c", "Pray come in.", "neutral")]
    story = import_lines(Story(work / "irene"), sheet(*lines), library, "irene")
    Story(work / "prose").write_original("To Sherlock Holmes she is always the woman.")
    upload = lambda content, **data: http.post("/story/irene/line-sheet", files={"file": ("new.json", content)}, data=data)
    texts = lambda: [line.text for line in story.line_sheet().lines]

    page = http.get("/stories").text
    assert page.count(">Update script</button>") == 1 and 'hx-post="/story/irene/line-sheet"' in page

    other = sheet(("x", "The train leaves at noon.", "neutral"), ("a", "Bring my coat and the lamp.", "neutral"))
    renumbered = sheet(*[(f"line_{i}", t, d) for i, t, d in lines])
    spoken_by = sheet(*lines).model_copy(update={"speaker": "Mary"})
    for changed, warning in ((other, "Only 0 of the 3"), (renumbered, "3 of the 3 current lines have new ids"), (spoken_by, "from Irene Adler to Mary")):
        reply = upload(changed.model_dump_json())
        assert warning in reply.text and "Update anyway" in reply.text and "HX-Redirect" not in reply.headers
    assert "isn&#x27;t a line sheet" in upload("To Sherlock Holmes").text
    assert texts() == [t for _, t, _ in lines]

    ordinary = sheet(("n", "Who is there?", "neutral"), *lines[1:], ("a", "Good night, Mr. Watson.", "neutral"))
    monkeypatch.setattr(webapp.runner, "jobs", [SimpleNamespace(scope="story", subject="irene", status="running")])
    assert "A job is queued or running" in upload(ordinary.model_dump_json()).text and len(texts()) == 3
    monkeypatch.setattr(webapp.runner, "jobs", [])
    assert upload(ordinary.model_dump_json()).headers["HX-Redirect"] == "/story/irene/run" and len(texts()) == 4
    assert upload(other.model_dump_json(), confirm="true").headers["HX-Redirect"] == "/story/irene/run"
    assert texts() == [line.text for line in other.lines] and story.cast().characters[0].voice == "irene"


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
    next(story.path("audio").glob("pray-come-in_*.wav")).unlink()
    report = export_lines(story, out)

    assert (report.written, report.unspoken, report.removed) == (1, ["c"], ["a.mp3"])
    assert sorted(p.name for p in out.iterdir()) == ["b.mp3", "lines.json", "other.mp3"]
    assert json.loads((out / "lines.json").read_text())["lines"][0]["text"] == "You are “very” kind."


# Catches a sheet uploaded in the viewer not becoming a story that renders, a refused one leaving a half-made story behind
# or replacing one, a model pass overwriting its lines, or a render not writing its files.
def test_a_sheet_uploaded_in_the_viewer_renders_to_its_lines_folder(tmp_path, library, monkeypatch):
    work = tmp_path / "work"
    monkeypatch.setattr(server, "load_settings", lambda: Settings(work_root=str(work), voices=str(library)))
    http = TestClient(webapp.app)
    upload = lambda content, voice="irene": http.post("/stories/lines", files={"file": ("Irene.json", content)}, data={"voice": voice},
                                                     follow_redirects=False)
    content = sheet(("a", "Good night, Mr. Holmes.", "neutral"), ("b", "You are very kind.", "tender")).model_dump_json()

    unreadable, unvoiced = upload(b"\xff{"), upload(content, "nobody")
    assert "isn&#39;t a line sheet" in unreadable.text and "no voice named nobody" in unvoiced.text
    assert '<dialog id="new-lines" open' in unvoiced.text and not (work / "irene").exists()
    assert upload(content).headers["location"] == "/story/irene/run"
    assert "already exists" in upload(content).text

    run_page = http.get("/story/irene/run").text
    assert "/run/render" in run_page and "/run/attribute" not in run_page and 'name="continuity"' not in run_page
    assert "comes from a line sheet" in http.post("/story/irene/run/attribute", data={"fresh": "1"}).text

    story = Story(work / "irene")
    rendered(story)
    args = pipeline.build_parser(Settings()).parse_args(["render", str(story.work), "--services", "external"])
    args.run(args)

    assert sorted(p.name for p in (story.work / "lines").iterdir()) == ["a.mp3", "b.mp3", "lines.json"]
    assert "2 of 2 lines" in http.get("/story/irene/output").text


# Catches a line playing the audio of whichever line had its place before, a moved line's file being renamed or spoken
# again, takes from before this naming being lost, and a line that comes back having lost its audio.
def test_a_lines_audio_goes_by_what_it_says_not_its_place(tmp_path, library, monkeypatch):
    spoken = []
    monkeypatch.setattr(Speaks, "synthesize", lambda self, text, *_: spoken.append(text) or (np.ones(len(text) * 1600, dtype=np.float32), 24000))
    a, b, n = ("a", "Good night, Mr. Holmes.", "neutral"), ("b", "You are very kind.", "neutral"), ("n", "Who is there?", "neutral")
    story = import_lines(Story(tmp_path / "work"), sheet(a, b), library, "irene")
    rendered(story)
    files = lambda: sorted(p.name for p in story.path("audio").glob("*.wav"))
    named = files()
    for number, name in enumerate(named, 1):
        old = story.path("audio") / f"{number:04d}_irene-adler_{name.rpartition('_')[2]}"
        (story.path("audio") / name).rename(old)
        story.move_render_record(story.path("audio") / name, old, keep_source=False)
    rendered(story)
    assert files() == named and [name.rpartition("_")[0] for name in named] == ["good-night-mr-holmes", "you-are-very-kind"]
    assert all(story.render_record(story.path("audio") / name) for name in named) and len(spoken) == 2

    def states():
        chunks = story.chunk_plan().chunks
        clips = [resolve_voice(story.cast(), story.work, c.speaker, c.delivery, c.kind).clip for c in chunks]
        return [(state, take and story.render_record(take).text) for state, take in chunk_states(story, chunks, clips, story.render_settings())]

    import_lines(story, sheet(n, b, a), library)
    rechunked(story)
    assert states() == [("missing", None), ("current", "You are very kind."), ("current", "Good night, Mr. Holmes.")] and files() == named
    import_lines(story, sheet(n, b), library)
    rendered(story)
    args = pipeline.build_parser(Settings()).parse_args(["render", str(story.work), "--services", "external"])
    args.run(args)
    import_lines(story, sheet(a, n, b), library)
    rendered(story)
    assert spoken == ["Good night, Mr. Holmes.", "You are very kind.", "Who is there?"] and {s for s, _ in states()} == {"current"}


# Catches lines that say the same thing being spoken twice, and one's effect removing the other's audio as heard.
def test_lines_that_say_the_same_share_a_take_under_their_own_effects(tmp_path, library):
    story = import_lines(Story(tmp_path / "work"), sheet(("a", "Who is there?", "neutral"), ("b", "Who is there?", "neutral")), library, "irene")
    rendered(story)
    story.write_render_options(RenderOptions(denoise=True))
    story.write_line_overlays([LineOverlay(paragraph=1, span_id="p1s0", effect="size")])

    assert len(list(story.path("audio").glob("*.wav"))) == 1
    assert export_lines(story, tmp_path / "out").written == 2
    plain, slow = json.loads((tmp_path / "out" / "lines.json").read_text())["lines"]
    assert slow["seconds"] > plain["seconds"] * 1.05


# The model's answer for a clip that says these sounds, each for its number of frames.
def says(*sounds: tuple[str, int]) -> np.ndarray:
    probs = np.full((sum(n for _, n in sounds), 42), 0.002)
    at = 0
    for sound, frames in sounds:
        probs[at : at + frames, MODEL_SOUNDS.index(sound)] = 0.9
        at += frames
    return np.log(probs)


# Catches a laugh being stretched over by the sounds after it, a stuttered letter being read as its name, and silence
# between words being given to a sound.
def test_sounds_are_timed_around_tags_stutters_and_silence():
    heard = says(("sil", 5), ("hh", 40),("n", 8), ("ow", 12), ("sil", 10), ("d", 4), ("sil", 3), ("d", 5), ("uw", 9), ("sil", 6))

    sounds, tags = align(heard, "[laugh] No, d-do.")

    assert [s[:3] for s in sounds] == [("n", 45, 53), ("ow", 53, 65), ("d", 75, 79), ("d", 82, 87), ("uw", 87, 96)]
    assert tags == [("laugh", 0, 45)]


# Catches timings ignoring an effect that slows the audio, timings made up for audio that doesn't fit its line, takes being
# timed again on every render, and the fields appearing in a story that never asked for them.
def test_sound_timings_are_opt_in_follow_tempo_and_are_kept(tmp_path, library, monkeypatch):
    work, timed = tmp_path / "work", []
    monkeypatch.setattr(server, "load_settings", lambda: Settings(work_root=str(work), voices=str(library)))

    def hears_no(self, wav, rate):
        timed.append(len(wav))
        frames = round(len(wav) / rate * 100)
        return says(("n", frames // 2), ("ow", frames - frames // 2))

    monkeypatch.setattr(SoundTimer, "log_probs", hears_no)
    story = import_lines(Story(work / "irene"), sheet(("slow", "No.", "neutral"), ("plain", "No.", "tender"), ("misfit", "Yes.", "neutral")), library, "irene")
    rendered(story)
    story.write_line_overlays([LineOverlay(paragraph=0, span_id="p0s0", effect="size")])
    args = pipeline.build_parser(Settings()).parse_args(["render", str(story.work), "--services", "external"])
    lines = lambda: {line["id"]: line for line in json.loads((story.work / "lines" / "lines.json").read_text())["lines"]}

    args.run(args)
    assert not timed and all(set(line) == {"id", "text", "file", "seconds"} for line in lines().values())

    http = TestClient(webapp.app)
    http.post("/story/irene/line-options", data={"sounds": "1"})
    args.run(args)
    assert lines()["plain"]["sounds"] == [["n", 0.0, 0.1], ["ow", 0.1, 0.2]]
    assert lines()["slow"]["sounds"] == [["n", 0.0, 0.11], ["ow", 0.11, 0.23]]
    assert "sounds" not in lines()["misfit"] and "2 of 3 written lines" in http.get("/story/irene/output").text

    timings, runs = lines(), len(timed)
    args.run(args)
    assert lines() == timings and len(timed) == runs


# Catches the Chunks tab timing other chunks than the ones named, offering timed ones again, calling audio that doesn't fit
# its words timed, and a file outliving the take it describes.
def test_chunks_are_timed_by_number_into_files_that_go_with_their_take(tmp_path, library, monkeypatch):
    work, queued = tmp_path / "work", []
    monkeypatch.setattr(server, "load_settings", lambda: Settings(work_root=str(work), voices=str(library)))
    monkeypatch.setattr(webapp.runner, "submit", lambda *job: queued.append(job) or Job(1, *job))
    monkeypatch.setattr(SoundTimer, "log_probs", lambda self, wav, rate: says(("sil", 4), ("n", 6), ("ow", 10)))
    http = TestClient(webapp.app)
    story = import_lines(Story(work / "irene"), sheet(("a", "No.", "neutral"), ("b", "Yes.", "neutral"), ("c", "Know.", "neutral")), library, "irene")
    story.remove(LINE_SHEET)
    rendered(story)
    page = lambda: http.get("/story/irene/chunks").text
    wav = lambda number: next(story.path("audio").glob(f"{number:04d}_*.wav"))

    def time_chunks(numbers):
        http.post("/story/irene/chunks/timings", data={"numbers": numbers})
        command = queued[-1][3][0].prepare()
        args = pipeline.build_parser(Settings()).parse_args(command[len(PIPELINE):])
        args.run(args)

    assert "Time 3 chunks" in page() and "Type the chunk numbers" in http.post("/story/irene/chunks/timings", data={}).text
    time_chunks("1-2")
    assert wav(1).with_suffix(".txt").read_text() == "0.04\t0.10\tn\n0.10\t0.20\tow\n"
    assert not wav(2).with_suffix(".txt").exists() and not wav(3).with_suffix(".txt").exists()
    assert "Time 1 chunk<" in page() and 'name="numbers" value="3"' in page() and "no timings" in page()
    assert http.get("/api/stories").status_code == 200 and "/run/timings" not in http.get("/story/irene/run").text

    chunks = story.chunk_plan().chunks
    clips = [resolve_voice(story.cast(), story.work, c.speaker, c.delivery, c.kind).clip for c in chunks]
    StoryRenderer(story, ChatterboxTurbo(continuity="fixed")).render(Speaks(), chunks, clips, {0})
    assert not wav(1).with_suffix(".txt").exists() and "Time 2 chunks" in page()


# Catches a line sheet's timings landing by its raw takes instead of its mp3s, a later render dropping them, and a timings
# file staying behind for a line that's gone or no longer fits, or someone else's file being removed.
def test_a_sheets_timings_go_beside_its_mp3s_and_stay_up_to_date(tmp_path, library, monkeypatch):
    work, queued = tmp_path / "work", []
    monkeypatch.setattr(server, "load_settings", lambda: Settings(work_root=str(work), voices=str(library)))
    monkeypatch.setattr(webapp.runner, "submit", lambda *job: queued.append(job) or Job(1, *job))
    monkeypatch.setattr(SoundTimer, "log_probs", lambda self, wav, rate: says(("sil", 4), ("n", 6), ("ow", 10)))
    http = TestClient(webapp.app)
    story = import_lines(Story(work / "irene"), sheet(("a", "No.", "neutral"), ("b", "Yes.", "neutral"), ("c", "Know.", "neutral")), library, "irene")
    rendered(story)
    run = lambda command: (args := pipeline.build_parser(Settings()).parse_args(command)).run(args)
    texts = lambda: {p.name: p.read_text() for p in (story.work / "lines").glob("*.txt")}

    assert "Time every line's mp3" in http.get("/story/irene/chunks").text
    http.post("/story/irene/chunks/timings", data={"numbers": "1-3"})
    run(queued[-1][3][0].prepare()[len(PIPELINE):])
    labels = "0.04\t0.10\tn\n0.10\t0.20\tow\n"
    assert texts() == {"a.txt": labels, "c.txt": labels} and not list(story.path("audio").glob("*.txt"))
    page = http.get("/story/irene/chunks").text
    assert "0 not timed yet" in page and page.count(">timed<") == 2 and page.count(">no timings<") == 1

    (story.work / "lines" / "notes.txt").write_text("theirs")
    import_lines(story, sheet(("a", "Yes.", "neutral"), ("d", "No.", "neutral")), library)
    rendered(story)
    run(["render", str(story.work), "--services", "external"])
    assert texts() == {"d.txt": labels, "notes.txt": "theirs"}


# Catches a prose story being overwritten by a sheet.
def test_a_sheet_never_replaces_a_prose_story(tmp_path, library):
    story = Story(tmp_path / "work")
    story.work.mkdir()
    story.write_original("To Sherlock Holmes she is always the woman.")
    with pytest.raises(StoryError, match="didn't come from a line sheet"):
        import_lines(story, sheet(("a", "Good night.", "neutral")), library)
    assert story.original().startswith("To Sherlock")
