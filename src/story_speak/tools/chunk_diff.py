import argparse
from pathlib import Path

from story_speak.core.schema import CHUNKS
from story_speak.core.settings import load_settings
from story_speak.core.store import Story, story_named
from story_speak.text.text_prep import SentenceNormalizer, build_chunks, paragraphs_to_chunk
from story_speak.web.views import stories

# Chunks each story's script again with the current code and lists every paragraph whose chunk text differs from its
# stored chunk plan, so a change to text prep can be checked against real stories before it re-renders anything.
# Paragraphs whose script changed since they were chunked are left out: they'd differ anyway. Writes nothing.


def texts_by_paragraph(chunks) -> dict[int, list[str]]:
    texts: dict[int, list[str]] = {}
    for chunk in chunks:
        texts.setdefault(chunk.paragraph, []).append(" ".join(part.text for part in chunk.parts))
    return texts


# Each current paragraph's (stored, now) chunk texts where they differ, and how many paragraphs were stale.
def differences(story: Story, sentences) -> tuple[dict[int, tuple[list[str], list[str]]], int]:
    stored = story.chunk_plan()
    paragraphs = story.attributed()
    stale = set(paragraphs_to_chunk(stored, paragraphs, stored.text_plan))
    current = [row for row in paragraphs if row.paragraph not in stale]
    before = texts_by_paragraph(stored.chunks)
    after = texts_by_paragraph(build_chunks(current, sentences, stored.text_plan))
    changed = {row.paragraph: (before.get(row.paragraph, []), after.get(row.paragraph, []))
               for row in current if before.get(row.paragraph, []) != after.get(row.paragraph, [])}
    return changed, len(stale)


def main():
    parser = argparse.ArgumentParser(description="Diff stored chunk text against chunking the script again.")
    parser.add_argument("stories", nargs="*", help="story names; every story when none are given")
    parser.add_argument("--work-root", type=Path, default=Path(load_settings().work_root))
    args = parser.parse_args()
    names = args.stories or stories(args.work_root)
    sentences = SentenceNormalizer()
    total = 0
    for name in names:
        story = story_named(args.work_root, name)
        if not story.has(CHUNKS):
            print(f"{name}: no chunks yet")
            continue
        changed, stale = differences(story, sentences)
        total += len(changed)
        print(f"{name}: {len(changed)} paragraphs differ" + (f" ({stale} stale, skipped)" if stale else ""))
        for paragraph, (before, after) in changed.items():
            print(f"  ¶{paragraph}")
            for text in before:
                print(f"    - {text}")
            for text in after:
                print(f"    + {text}")
    print(f"{total} paragraphs differ in {len(names)} stories")


if __name__ == "__main__":
    main()
