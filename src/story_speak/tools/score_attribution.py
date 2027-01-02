import argparse
import csv
from pathlib import Path

from story_speak.core.schema import Cast, CleanedParagraph
from story_speak.core.settings import load_settings
from story_speak.core.store import Story
from story_speak.pipeline import build_parser, run_attribute, run_segment
from story_speak.text.cleanup import quote_dialogue
from story_speak.text.segment import split_paragraphs

# Runs attribute over a sample with a known cast and counts the dialogue lines it gives the wrong speaker, against
# hand labels (paragraph, line within it, speaker, its first words). Needs llama; the clean pass's model isn't used.


def labels_of(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as rows:
        return list(csv.DictReader(rows, delimiter="\t"))


# A fresh story in work from the sample's text, cleaned without a model (quotes repaired only) and segmented.
def prepare(sample: Path, cast: Path, work: Path) -> Story:
    if work.exists() and any(work.iterdir()):
        raise SystemExit(f"{work} isn't empty. Pass a new folder with --work, or remove it.")
    story = Story(work)
    work.mkdir(parents=True, exist_ok=True)
    story.write_format()
    raw = sample.read_text(encoding="utf-8")
    story.write_original(raw)
    story.write_cleaned([CleanedParagraph(paragraph=i, original=p, cleaned=[quote_dialogue(p)])
                         for i, p in enumerate(split_paragraphs(raw))])
    story.write_cleaned_text()
    story.write_cast(Cast.model_validate_json(cast.read_text(encoding="utf-8")))
    return story


# Each labelled line the script gives another speaker, as (label, speaker given); a line whose text no longer starts as
# labelled means the sample's paragraphs moved, which makes the labels unusable.
def mistakes(story: Story, labels: list[dict]) -> list[tuple[dict, str]]:
    lines = {row.paragraph: [s for s in row.spans if s.kind == "dialogue"] for row in story.attributed()}
    wrong = []
    for label in labels:
        spans = lines.get(int(label["paragraph"]), [])
        index = int(label["line"])
        if index >= len(spans) or not " ".join(spans[index].source.split()).startswith(label["starts"]):
            raise SystemExit(f"Line {label['paragraph']}.{label['line']} isn't “{label['starts']}…” any more. Relabel the sample.")
        if spans[index].speaker != label["speaker"]:
            wrong.append((label, spans[index].speaker))
    return wrong


# Sets every labelled line before paragraph `until` to its label as a hand edit, as if you'd fixed the script that far.
def fix_until(story: Story, labels: list[dict], until: int) -> None:
    speaker_of = {(int(l["paragraph"]), int(l["line"])): l["speaker"] for l in labels if int(l["paragraph"]) < until}
    for row in story.attributed():
        lines = [s.id for s in row.spans if s.kind == "dialogue"]
        fixed = {lines[i]: who for (p, i), who in speaker_of.items() if p == row.paragraph and i < len(lines)}
        if fixed:
            story.save_attributed(row.model_copy(update={"spans": [
                s.model_copy(update={"speaker": fixed[s.id], "edited": True, "needs_review": False}) if s.id in fixed else s
                for s in row.spans]}))


def main():
    parser = argparse.ArgumentParser(description="Score attribute against a hand-labelled sample.")
    parser.add_argument("sample", type=Path, help="the sample's .txt")
    parser.add_argument("--labels", type=Path, help="its labels .tsv; defaults to labels/<sample>.tsv beside it")
    parser.add_argument("--cast", type=Path, help="its cast .json; defaults to labels/<sample>.cast.json beside it")
    parser.add_argument("--work", type=Path, required=True, help="a new folder to attribute the sample in")
    parser.add_argument("--known-until", type=int, help="fix every line before this paragraph by hand, then "
                        "re-attribute from it and score only the lines after")
    args = parser.parse_args()
    folder = args.sample.parent / "labels"
    labels = labels_of(args.labels or folder / f"{args.sample.stem}.tsv")
    story = prepare(args.sample, args.cast or folder / f"{args.sample.stem}.cast.json", args.work)
    pipeline = build_parser(load_settings())
    run_segment(pipeline.parse_args(["segment", str(story.work)]))
    run_attribute(pipeline.parse_args(["attribute", str(story.work), "--ask-timeout", "0"]))
    if args.known_until is not None:
        fix_until(story, labels, args.known_until)
        last = max(row.paragraph for row in story.script_segments())
        run_attribute(pipeline.parse_args(["attribute", str(story.work), "--ask-timeout", "0",
                                           "--only", f"{args.known_until}-{last}"]))
        labels = [l for l in labels if int(l["paragraph"]) >= args.known_until]
    wrong = mistakes(story, labels)
    for label, given in wrong:
        print(f"¶{label['paragraph']}.{label['line']} {label['starts']}…  {label['speaker']} → {given}")
    print(f"{len(wrong)} of {len(labels)} lines wrong")


if __name__ == "__main__":
    main()
