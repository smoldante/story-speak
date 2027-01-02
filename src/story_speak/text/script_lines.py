import re
from dataclasses import dataclass

from story_speak.text.segment import reflow_paragraphs, split_paragraphs

_TITLE_NAME = r"[A-Z][a-z’'-]*\.?(?: (?:[A-Z][a-z’'-]*\.?|of|the|de|von|van)){0,3}"
_CAPS_NAME = r"(?:(?:MRS?|DR|ST)\. |(?:A|AN) )?[A-Z][A-Z’'-]+(?: [A-Z][A-Z’'-]*){0,3}"
_NAME = rf"(?:{_CAPS_NAME}|{_TITLE_NAME})"
_DIRECTION = r"(?:_?\([^)]*\)_?|\[[^\]]*\])"
_SAID_RE = re.compile(rf"(?P<name>{_NAME})\s*(?P<direction>{_DIRECTION})?\s*(?::|--|—|–)\s*(?P<speech>\S.*)", re.DOTALL)
_CAPS_SAID_RE = re.compile(rf"(?P<name>{_CAPS_NAME})(?:\.|\s*(?P<direction>{_DIRECTION}))\s+(?P<speech>\S.*)", re.DOTALL)
_ALONE_RE = re.compile(rf"(?P<name>{_NAME})\s*(?P<direction>{_DIRECTION})?\s*[.:]?")
_LEADING_DIRECTION_RE = re.compile(rf"(?P<direction>{_DIRECTION})\s+(?P<speech>\S.*)", re.DOTALL)
_DIRECTION_BLOCK_RE = re.compile(r"_?\(.*\)_?\.?|\[.*\]\.?", re.DOTALL)
_NOT_SPEAKERS = {"NOTE", "CHAPTER", "PART", "BOOK", "ACT", "SCENE", "WARNING", "EDIT", "UPDATE", "PS", "P.S", "PROLOGUE",
                 "EPILOGUE", "INTERLUDE", "THE END", "DEAR", "SUBJECT", "TO", "FROM", "DATE", "RE"}
_BLANK_LINE_RE = re.compile(r"\n[ \t]*\n")
_QUOTED_RE = re.compile(r"^[\"“'‘]")
_INNER_QUOTE_PAIR_RE = re.compile(r'["“”„‟«»]([^"“”„‟«»]*)["“”„‟«»]')


# One spoken line of a script: who says it (the label as written), a stage direction for it, and what's said.
@dataclass(frozen=True)
class ScriptLine:
    label: str
    direction: str
    speech: str

    def _head(self) -> str:
        return f"{self.label} {self.direction}" if self.direction else self.label

    @property
    def text(self) -> str:
        return f"{self._head()}: {self.speech}"

    # The line with its speech in double quotes, any quote inside it nested as single quotes.
    def quoted(self) -> str:
        if _QUOTED_RE.search(self.speech):
            return self.text
        speech = _INNER_QUOTE_PAIR_RE.sub(r"‘\1’", self.speech)
        return f'{self._head()}: "{speech}"'


# A paragraph of the original, and the script line it is, if it's one.
@dataclass(frozen=True)
class Paragraph:
    text: str
    line: ScriptLine | None = None


def _speaker(name: str) -> bool:
    words = name.upper().rstrip(".").split()
    return not ({" ".join(words), words[0].rstrip(".")} & _NOT_SPEAKERS)


def _line(name: str, direction: str | None, speech: str) -> ScriptLine | None:
    speech = " ".join(speech.split())
    leading = _LEADING_DIRECTION_RE.fullmatch(speech)
    if leading and not direction:
        direction, speech = leading.group("direction"), leading.group("speech")
    name = name.strip().rstrip(".")
    return ScriptLine(name, " ".join((direction or "").split()), speech) if speech and _speaker(name) else None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


# A block of lines as a script line, where its first line is a label alone ("ALGERNON.", "Beth") over its speech; a
# label in capitals may run straight on, one in title case only into more deeply indented lines.
def _label_over_speech(lines: list[str], following: list[str]) -> tuple[ScriptLine | None, bool]:
    alone = _ALONE_RE.fullmatch(lines[0].strip())
    if not alone:
        return None, False
    capitals = re.fullmatch(_CAPS_NAME, alone.group("name").rstrip("."))
    speech_lines, uses_following = (lines[1:], False) if len(lines) > 1 else (following, True)
    if not speech_lines or not (capitals or all(_indent(l) > _indent(lines[0]) for l in speech_lines)):
        return None, False
    if uses_following and not all(_indent(l) > _indent(lines[0]) for l in speech_lines):
        return None, False
    return _line(alone.group("name"), alone.group("direction"), " ".join(speech_lines)), uses_following


def _said(text: str) -> ScriptLine | None:
    match = _SAID_RE.fullmatch(text) or _CAPS_SAID_RE.fullmatch(text)
    return _line(match.group("name"), match.group("direction"), match.group("speech")) if match else None


# The document's blocks (runs of lines between blank lines; each line when it has no blank lines), with a block of
# several lines that each start with a label split into one block per line.
def _blocks(raw: str) -> list[list[str]]:
    lines = [line.rstrip() for line in raw.splitlines()]
    if not _BLANK_LINE_RE.search(raw):
        return [[line] for line in lines if line.strip()]
    blocks = [[line for line in block.splitlines() if line.strip()] for block in _BLANK_LINE_RE.split(raw)]
    split = []
    for block in filter(None, blocks):
        labelled = len(block) > 1 and all(_said(line.strip()) for line in block)
        split += [[line] for line in block] if labelled else [block]
    return split


# Reads each block as a script line, a stage direction or anything else, joining a label alone to the indented block
# under it.
def _read_blocks(blocks: list[list[str]]) -> list[tuple[str, ScriptLine | None, int]]:
    read, i = [], 0
    while i < len(blocks):
        block = blocks[i]
        text = " ".join(line.strip() for line in block)
        following = blocks[i + 1] if i + 1 < len(blocks) else []
        over, used_following = _label_over_speech(block, following)
        line = over or _said(text)
        kind = "line" if line else "direction" if _DIRECTION_BLOCK_RE.fullmatch(text) else "other"
        size = 2 if over and used_following else 1
        read.append((kind, line, size))
        i += size
    return read


# Stretches of script: runs of lines and stage directions with at least two lines and a speaker who speaks twice, as
# (first, last) block positions in `read`. One prose paragraph between two lines stays in the run, as an unbracketed
# direction ("Titterings.").
def _runs(read: list[tuple[str, ScriptLine | None, int]]) -> list[tuple[int, int]]:
    kinds = [kind for kind, _, _ in read]
    between = {i for i in range(1, len(kinds) - 1) if kinds[i] == "other" and kinds[i - 1] == kinds[i + 1] == "line"}
    runs, start = [], None
    for i, kind in enumerate([*kinds, "other"]):
        if kind != "other" or i in between:
            start = i if start is None else start
            continue
        if start is not None:
            labels = [line.label.upper() for _, line, _ in read[start:i] if line]
            if len(labels) >= 2 and len(set(labels)) < len(labels):
                first = next(j for j in range(start, i) if read[j][0] == "line")
                runs.append((first, i - 1))
            start = None
    return runs


# The original's paragraphs. With script_lines, a stretch written as a script (labels before each speech) becomes one
# paragraph per line, carrying its ScriptLine, and the rest splits as prose; without, everything splits as prose. With
# ignore_line_breaks, the line breaks are ignored and paragraphs come from the quotes (see reflow_paragraphs).
def read_paragraphs(raw: str, script_lines: bool, ignore_line_breaks: bool = False) -> list[Paragraph]:
    if ignore_line_breaks:
        return [Paragraph(text) for text in reflow_paragraphs(raw)]
    if not script_lines:
        return [Paragraph(text) for text in split_paragraphs(raw)]
    blocks = _blocks(raw)
    read = _read_blocks(blocks)
    runs = _runs(read)
    if not runs:
        return [Paragraph(text) for text in split_paragraphs(raw)]
    separator = "\n\n" if _BLANK_LINE_RE.search(raw) else "\n"
    starts = [sum(size for _, _, size in read[:i]) for i in range(len(read) + 1)]
    paragraphs, position = [], 0
    for first, last in runs:
        prose = blocks[starts[position]:starts[first]]
        paragraphs += [Paragraph(text) for text in split_paragraphs(separator.join("\n".join(b) for b in prose))]
        for i in range(first, last + 1):
            _, line, size = read[i]
            text = " ".join(" ".join(l.strip() for l in b) for b in blocks[starts[i]:starts[i] + size])
            paragraphs.append(Paragraph(line.text, line) if line else Paragraph(text))
        position = last + 1
    tail = blocks[starts[position]:]
    paragraphs += [Paragraph(text) for text in split_paragraphs(separator.join("\n".join(b) for b in tail))]
    return paragraphs


_LABEL_RE = re.compile(rf"(?P<name>{_NAME})\s*(?P<direction>{_DIRECTION})?\s*(?::|--|—|–)")


# A label before quoted speech, as ingest writes a script line ("BETH (quietly):") or an author writes it inline
# ("Ann—"), as its name and direction.
def label_of(text: str) -> tuple[str, str] | None:
    match = _LABEL_RE.fullmatch(text.strip())
    if not match or not _speaker(match.group("name")):
        return None
    return match.group("name").rstrip("."), match.group("direction") or ""
