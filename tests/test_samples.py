import os
from pathlib import Path

import pytest

from story_speak.text.cleanup import ingest
from story_speak.text.script_lines import read_paragraphs
from story_speak.text.segment import split_spans

SAMPLES = Path(__file__).parent / "samples" / "ingestion"
GOLDEN = SAMPLES / "golden"
UPDATE_ENV = "UPDATE_GOLDEN"


# A sample as a new story's ingest reads it, without a model: each paragraph's number, then one line per span, d| for
# dialogue and n| for narration.
def ingested(raw: str) -> str:
    lines = []
    for i, paragraph in enumerate(read_paragraphs(raw, script_lines=True)):
        lines.append(f"¶{i}")
        lines += [f"  {span.kind[0]}| {span.text}" for span in split_spans(ingest(paragraph), i)]
    return "\n".join(lines) + "\n"


# Catches a change to paragraph splitting, quote repair or span splitting changing how a sample reads. Read the diff,
# then rerun with UPDATE_GOLDEN=1 to accept it.
@pytest.mark.parametrize("sample", sorted(SAMPLES.glob("*.txt")), ids=lambda path: path.stem)
def test_samples_ingest_as_their_golden_files(sample: Path):
    read = ingested(sample.read_text(encoding="utf-8"))
    golden = GOLDEN / sample.name
    if os.environ.get(UPDATE_ENV):
        golden.parent.mkdir(exist_ok=True)
        golden.write_text(read, encoding="utf-8")
    assert golden.exists(), f"No golden file for {sample.name}. Run with {UPDATE_ENV}=1 to write it."
    assert read == golden.read_text(encoding="utf-8")
