import re

from story_speak.core.schema import Span, SpanKind

_BLANK_LINE_RE = re.compile(r"\n\s*\n")
_HAS_WORD_RE = re.compile(r"\w")
_CLOSING_QUOTE = {'"': '"', "“": "”"}
_CONTINUING_PUNCT = tuple(",.;:!?)]…")
REFLOW_MAX_SENTENCES = 6
REFLOW_RUNAWAY_SENTENCES = 20
_TRAILING_MARKS = "\"”’')]"
_ABBREVIATIONS = {"mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs", "etc", "prof", "capt", "col", "gen", "lt", "sgt"}
_CLOSING_QUOTES = ('"', "”")
_OPENING_QUOTES = ('"', "“")
_LEADING_PUNCT = " ,;:.!?-—–"
_SPEECH_PUNCT_RE = re.compile(r"[.,;:!?…—–]|-\s*$")
_TERM_MAX_WORDS = 3
_ACTION_RE = re.compile(r"[_*]?\((?P<action>(?:(?:He|She|They)\s|[A-Z][a-z]+\s+[a-z]+ed\b)[^()]*)\)[_*]?")
_INDENTED_RE = re.compile(r"^[ \t]+\S")
_MID_SENTENCE_RE = re.compile(r"[\w,;-]$")
_SENTENCE_END_RE = re.compile(r"""(?:[.!?…:][\"”'’)\]*]*|[-—–]+[\"”'’])$""")
WRAP_MAX_WIDTH = 100
WRAP_NEAR_WIDTH = 15
WRAP_MID_SENTENCE_SHARE = 0.1


# Splits a document into paragraphs: a hard-wrapped one where a line that ends a sentence stops short of the wrap width or
# the next line is indented, else on blank lines when at least half the breaks are blank, else on single newlines. In a hard-wrapped document, a block with every
# line indented past the margin is a set-off passage (a letter, a note, verse) and stays one paragraph.
def split_paragraphs(raw: str) -> list[str]:
    lines = [line.rstrip() for line in raw.splitlines() if line.strip()]
    width = _wrap_width(lines)
    if width is None:
        blank_lines = len(_BLANK_LINE_RE.findall(raw))
        if blank_lines and 2 * blank_lines >= len(lines) - 1:
            return [" ".join(block.split()) for block in _BLANK_LINE_RE.split(raw) if block.strip()]
        return [" ".join(line.split()) for line in _rejoined(lines)]
    margin = min(_indent(line) for line in lines)
    blocks = [[line for line in block.splitlines() if line.strip()] for block in _BLANK_LINE_RE.split(raw)]
    return [" ".join(" ".join(paragraph).split())
            for block in blocks if block
            for paragraph in ([block] if _set_off(block, margin) else _unwrap(block, width))]


# Splits a document whose line breaks mean nothing: all whitespace collapses and the text is read sentence by sentence,
# a quote counting as one sentence and never split. A paragraph ends where one quote closes and the next opens straight
# after (the next speaker), and at the first sentence end outside a quote once it holds REFLOW_MAX_SENTENCES. A quote
# that never closes is given up on where a new curly quote opens, or after REFLOW_RUNAWAY_SENTENCES. A straight quote
# after a digit is an inch mark.
def reflow_paragraphs(raw: str) -> list[str]:
    text = " ".join(raw.split())
    cuts, closer, closed_at, sentences, quoted = [0], None, -1, 0, 0
    for i, char in enumerate(text):
        if i < cuts[-1] or (char == '"' and i and text[i - 1].isdigit()):
            continue
        if closer is None and char in _CLOSING_QUOTE:
            if closed_at >= 0 and not text[closed_at:i].strip():
                cuts.append(i)
                sentences = 0
            closer, quoted = _CLOSING_QUOTE[char], 0
        elif closer == "”" and char == "“":
            cuts.append(i)
            sentences, quoted = 0, 0
        elif closer is not None and char == closer:
            closer, closed_at, sentences = None, i + 1, sentences + 1
        elif _ends_sentence(text, i):
            if closer is None:
                sentences += 1
            else:
                quoted += 1
                closer = None if quoted >= REFLOW_RUNAWAY_SENTENCES else closer
            if closer is None and sentences >= REFLOW_MAX_SENTENCES:
                rest = text[i + 1:]
                cuts.append(len(text) - len(rest.lstrip(_TRAILING_MARKS)))
                closed_at, sentences = cuts[-1], 0
    return _with_words([text[a:b].strip() for a, b in zip(cuts, [*cuts[1:], len(text)])])


# Pieces with no words (a stray quote mark) joined to the paragraph before them, or the one after at the start.
def _with_words(pieces: list[str]) -> list[str]:
    paragraphs: list[str] = []
    carried = ""
    for piece in pieces:
        if not _HAS_WORD_RE.search(piece):
            if paragraphs:
                paragraphs[-1] = f"{paragraphs[-1]} {piece}".strip()
            else:
                carried = f"{carried} {piece}".strip()
            continue
        paragraphs.append(f"{carried} {piece}".strip())
        carried = ""
    return paragraphs


# Whether the stop at i ends a sentence: the last of its run of stops, followed by a space, a closing quote or the
# end, and not after an abbreviation such as "Mr.".
def _ends_sentence(text: str, i: int) -> bool:
    if text[i] not in ".!?…" or text[i + 1:i + 2] not in ("", " ", '"', "”"):
        return False
    word = text[:i].rsplit(" ", 1)[-1].lstrip("“\"(").lower()
    return not (text[i] == "." and word in _ABBREVIATIONS)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _set_off(block: list[str], margin: int) -> bool:
    return len(block) > 1 and all(_indent(line) > margin for line in block)


# The width a text was hard-wrapped at, or None when it wasn't: wrapped lines often break mid-sentence close to one
# width of 100 characters or less, which lines holding a whole paragraph each don't.
def _wrap_width(lines: list[str]) -> int | None:
    if not lines:
        return None
    lengths = sorted(len(line) for line in lines)
    width = lengths[int(0.95 * (len(lengths) - 1))]
    broken = sum(1 for line in lines if len(line) >= width - WRAP_NEAR_WIDTH and _MID_SENTENCE_RE.search(line))
    return width if width <= WRAP_MAX_WIDTH and broken >= WRAP_MID_SENTENCE_SHARE * len(lines) else None


# Whether a line stops at the end of its paragraph: the next line's first word would have fit on it, and it finishes a
# sentence, or is a title. Hand-reflowed text stops short mid-sentence, and a trailing sentence gap means the wrap fell
# between two sentences of one paragraph.
def _ends_paragraph(line: str, next_line: str, width: int) -> bool:
    text = line.rstrip()
    if line.endswith("  ") or len(text) + 1 + len(next_line.split()[0]) > width:
        return False
    return bool(_SENTENCE_END_RE.search(text)) or text.strip().isupper() or text.strip().istitle()


# Groups a block's wrapped lines into paragraphs, ending one where a line does, before any indented line, or where a
# line closing a quote is followed by one opening a quote (the next speaker).
def _unwrap(lines: list[str], width: int) -> list[list[str]]:
    paragraphs: list[list[str]] = []
    for line in lines:
        previous = paragraphs[-1][-1] if paragraphs else ""
        if (not paragraphs or _ends_paragraph(previous, line, width) or _INDENTED_RE.match(line)
                or (previous.rstrip().endswith(_CLOSING_QUOTES) and line.lstrip().startswith(_OPENING_QUOTES))):
            paragraphs.append([])
        paragraphs[-1].append(line)
    return paragraphs


# Lines of a text that isn't hard-wrapped, one paragraph each, except that a line broken off mid-sentence joins the
# next: one ending in a comma, one ending in a word when the next line starts in lower case, and any line before one
# that starts with punctuation (", more words").
def _rejoined(lines: list[str]) -> list[str]:
    joined: list[str] = []
    for line in lines:
        previous = joined[-1].rstrip() if joined else ""
        starts = line.lstrip()[:1]
        if previous and (previous.endswith(",") or starts in _CONTINUING_PUNCT
                         or (_MID_SENTENCE_RE.search(previous) and starts.islower())):
            joined[-1] = f"{previous} {line.strip()}"
        else:
            joined.append(line)
    return joined


# A quoted term rather than a line: a few words inside a sentence with no punctuation and not broken off with a hyphen,
# as in genetic "keying" or a lab called "Lab C"; one opened right after a word may end with the sentence's own stop,
# as in a "mini-vacation." A quote opening the paragraph or a sentence ("Umm" I stalled.) is a line.
def _is_quoted_term(quoted: str, before: str) -> bool:
    if not before.strip() or _SENTENCE_END_RE.search(before.rstrip()):
        return False
    words = quoted.rstrip(".,") if before.rstrip()[-1:].isalnum() else quoted
    return len(quoted.split()) <= _TERM_MAX_WORDS and not _SPEECH_PUNCT_RE.search(words)


# A stage action the author set in parentheses inside a quote ("chess (She smiled), but") is narration: one opening with
# a third-person pronoun, or with a name and a past-tense verb ("Ann rolled"). Other parentheses are spoken asides.
def _split_actions(dialogue: str) -> list[tuple[SpanKind, str]]:
    pieces: list[tuple[SpanKind, str]] = []
    start = 0
    for match in _ACTION_RE.finditer(dialogue):
        pieces.extend([("dialogue", dialogue[start:match.start()]), ("narration", match.group("action"))])
        start = match.end()
    pieces.append(("dialogue", dialogue[start:]))
    return pieces


# Splits a paragraph into narration and dialogue spans at quotation marks; quoted terms stay in the narration and a
# straight quote after a digit is an inch mark (5'-4").
def split_spans(paragraph: str, paragraph_index: int) -> list[Span]:
    pieces: list[tuple[SpanKind, str]] = []
    start, opened, closer = 0, 0, None
    for i, char in enumerate(paragraph):
        if char == '"' and i > 0 and paragraph[i - 1].isdigit():
            continue
        if closer is None and char in _CLOSING_QUOTE:
            opened, closer = i, _CLOSING_QUOTE[char]
        elif closer is not None and char == closer:
            if not _is_quoted_term(paragraph[opened + 1:i], paragraph[:opened]):
                pieces.extend([("narration", paragraph[start:opened]), ("dialogue", paragraph[opened + 1:i])])
                start = i + 1
            closer = None
    if closer:
        pieces.extend([("narration", paragraph[start:opened]), ("dialogue", paragraph[opened + 1:])])
    else:
        pieces.append(("narration", paragraph[start:]))

    split: list[tuple[SpanKind, str]] = []
    for kind, text in pieces:
        if kind == "dialogue":
            split.extend(_split_actions(text))
        else:
            split.append((kind, text))
    kept: list[tuple[SpanKind, str]] = [
        (kind, text.lstrip(_LEADING_PUNCT).rstrip()) for kind, text in split if _HAS_WORD_RE.search(text)
    ]
    return [Span(id=f"p{paragraph_index}s{n}", kind=kind, text=text) for n, (kind, text) in enumerate(kept)]
