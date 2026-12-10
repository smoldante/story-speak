import json
from collections.abc import Sequence
from dataclasses import dataclass, field

from pydantic import BaseModel, TypeAdapter, ValidationError

from story_speak.cast.attribution import CONTEXT_PARAGRAPHS, apply_labels, attribution_rules, narration_only_labels, speaker_lookup
from story_speak.core.schema import (
    CAST,
    ENGINE_TEXT_PLANS,
    ORIGINAL,
    SEGMENTS,
    AttributedParagraph,
    Cast,
    Character,
    Chunk,
    CleanOptions,
    Narrator,
    SegmentedParagraph,
)
from story_speak.core.store import Story
from story_speak.text.cleanup import ingest
from story_speak.text.script_lines import read_paragraphs
from story_speak.text.segment import split_paragraphs, split_spans


class PlaygroundError(ValueError):
    pass


# The llama client and speaker classifier, made when a step first needs them, from the URL and model in Settings.
class Models:
    def __init__(self, url: str, model: str):
        self.url, self.model = url, model
        self._client = None

    def client(self):
        from story_speak.runtime.llm import ChatClient
        from story_speak.runtime.services import Service

        if self._client is None:
            if not Service("llama", self.url, "llama-server").is_up():
                raise PlaygroundError(f"llama isn't running at {self.url}. Start it on the Services page, or use rules only.")
            self._client = ChatClient(self.url, self.model)
        return self._client

    def classifier(self):
        from story_speak.cast.speakers import LlamaChoiceClassifier

        self.client()
        return LlamaChoiceClassifier(self.url, self.model)


# A step's output: the next box's text, notes on what happened (problems clean flagged, which spans a rule decided).
@dataclass
class StepResult:
    text: str
    notes: list[str] = field(default_factory=list)


def dump_records(records: Sequence[BaseModel]) -> str:
    return "[\n" + ",\n".join(r.model_dump_json(indent=2) for r in records) + "\n]" if records else "[]"


# Records from a box: a JSON list of them, or one record as copied from a {} modal.
def load_records[T: BaseModel](text: str, kind: type[T], box: str) -> list[T]:
    try:
        data = json.loads(text or "[]")
        return TypeAdapter(list[kind]).validate_python(data if isinstance(data, list) else [data])
    except (ValueError, ValidationError) as e:
        raise PlaygroundError(f"The {box} box isn't a list of {kind.__name__} records: {e}. Run the step before it, "
                              "or paste JSON from a {} modal.") from e


# Records for a box's preview, or none while the box doesn't hold valid ones.
def preview[T: BaseModel](text: str, kind: type[T]) -> list[T]:
    try:
        return load_records(text, kind, "")
    except PlaygroundError:
        return []


# A cast from the Cast box: Cast JSON as stored, or one character per line, name first then aliases ("Bethany, Beth").
def cast_from(text: str) -> Cast:
    if text.strip().startswith("{"):
        try:
            return Cast.model_validate_json(text)
        except ValidationError as e:
            raise PlaygroundError(f"The cast box isn't a cast: {e}. Use one character per line instead.") from e
    characters = []
    for row in text.splitlines():
        names = [name.strip() for name in row.split(",") if name.strip()]
        if names:
            characters.append(Character(name=names[0], aliases=names[1:]))
    return Cast(voice_library="", narrator=Narrator(), characters=characters)


# Clean as the pass does: script lines and, with copy-edit off, every paragraph through ingest; prose with copy-edit on
# through the model, noting what its checks flag.
def clean(original: str, options: CleanOptions, models: Models) -> StepResult:
    from story_speak.pipeline import clean_paragraph, copy_edits

    cleaned, notes = [], []
    for i, paragraph in enumerate(read_paragraphs(original, options.script_lines, options.ignore_line_breaks)):
        if not copy_edits(paragraph, options):
            cleaned.append(ingest(paragraph))
            notes += [f"¶{i}: script line, {paragraph.line.label}"] if paragraph.line else []
            continue
        rewrite, problems = clean_paragraph(models.client(), paragraph.text, cleaned[-1] if cleaned else "", options)
        cleaned += rewrite
        notes += [f"¶{i}: copy-edited" + (f", flagged: {'; '.join(problems)}" if problems else "")]
    return StepResult("\n\n".join(cleaned), notes)


def segment(cleaned: str) -> StepResult:
    rows = [SegmentedParagraph(paragraph=i, text=text, spans=split_spans(text, i)) for i, text in enumerate(split_paragraphs(cleaned))]
    return StepResult(dump_records(rows))


# Attribute as the pass does, with the model; or with the rules alone, where narration is kept and any line no rule
# settles is left unknown. Notes the spans a rule decided.
def attribute(segments: str, cast: Cast, models: Models | None) -> StepResult:
    from story_speak.pipeline import attribute_paragraph

    rows = load_records(segments, SegmentedParagraph, "segments")
    lookup = speaker_lookup(cast)
    done, notes = [], []
    for position, paragraph in enumerate(rows):
        neighbours = (rows[position - 1] if position else None, rows[position + 1] if position + 1 < len(rows) else None)
        if models:
            row, _ = attribute_paragraph(models.client(), models.classifier(), paragraph, done[-CONTEXT_PARAGRAPHS:],
                                         neighbours, cast, lookup)
        else:
            narration = [label for label, span in zip(narration_only_labels(paragraph), paragraph.spans) if span.kind == "narration"]
            row = apply_labels(paragraph, narration, lookup, *neighbours)
        speakers, actions, _ = attribution_rules(paragraph, lookup, *neighbours)
        decided = sorted(set(speakers) | set(actions))
        notes += [f"¶{paragraph.paragraph}: by rule {', '.join(decided)}"] if decided else []
        done.append(row)
    return StepResult(dump_records(done), notes)


_normalizer = None


def chunk(script: str, engine: str) -> list[Chunk]:
    global _normalizer
    from story_speak.text.text_prep import SentenceNormalizer, build_chunks

    if engine not in ENGINE_TEXT_PLANS:
        raise PlaygroundError(f"No engine {engine}. Pick one of {', '.join(ENGINE_TEXT_PLANS)}.")
    _normalizer = _normalizer or SentenceNormalizer()
    return build_chunks(load_records(script, AttributedParagraph, "script"), _normalizer, ENGINE_TEXT_PLANS[engine])


# Every box filled from a story's segment paragraphs first to last: the original paragraphs they came from, their
# cleaned text, their segments (with your hand edits), their script, the cast and the clean options.
def load(story: Story, first: int, last: int) -> tuple[dict[str, str], CleanOptions]:
    segments = [row for row in story.script_segments() if first <= row.paragraph <= last]
    if not segments:
        raise PlaygroundError(f"{story.name} has no segment paragraphs {first}-{last}. Run segment, or pick a range it has.")
    clean_of = story.paragraph_map()["clean_of"]
    originals = story.original_paragraphs() if story.has(ORIGINAL) else []
    numbers = sorted({clean_of[row.paragraph] for row in segments if row.paragraph in clean_of})
    boxes = {
        "original": "\n\n".join(originals[n].text for n in numbers if n < len(originals)),
        "cleaned": "\n\n".join(row.text for row in segments),
        "segments": dump_records(segments),
        "script": dump_records([row for row in story.attributed() if first <= row.paragraph <= last]),
        "cast": story.cast().model_dump_json(indent=2) if story.has(CAST) else "",
    }
    return boxes, story.clean_options()


# Every box filled for one original paragraph: through the segment paragraphs it became, or, before segment has run on
# it, just its original and cleaned text. Gives the segment range it loaded, if any.
def load_original(story: Story, original: int) -> tuple[dict[str, str], CleanOptions, str]:
    segmented = {row.paragraph for row in story.segments()} if story.has(SEGMENTS) else set()
    mine = sorted(n for n, o in story.paragraph_map()["clean_of"].items() if o == original and n in segmented)
    if mine:
        boxes, options = load(story, mine[0], mine[-1])
        return boxes, options, f"{mine[0]}-{mine[-1]}" if len(mine) > 1 else str(mine[0])
    cleaned = {row.paragraph: row for row in story.cleaned()}
    if original not in cleaned:
        raise PlaygroundError(f"{story.name} has no cleaned paragraph {original}. Run clean, or pick one it has.")
    row = cleaned[original]
    boxes = {"original": row.original, "cleaned": "\n\n".join(row.cleaned), "segments": "", "script": "",
             "cast": story.cast().model_dump_json(indent=2) if story.has(CAST) else ""}
    return boxes, story.clean_options(), ""
