import math
import re
import string
from collections.abc import Callable
from typing import Protocol

import httpx
from story_speak.cast.attribution import describe_attributed
from story_speak.core.schema import NARRATOR, UNKNOWN, AttributedParagraph, Cast, SegmentedParagraph

SPEAKER_SYSTEM = """You identify who speaks one line of dialogue in a story, which may be told by a first-person narrator ("I").
Use the attribution next to the quote ("she asked", "I said", "Holmes replied") and the flow of the conversation: in back-and-forth dialogue, a reply comes from the other person.
"I" in narration (outside the quotes) is the narrator. Inside the quotes, everyone says "I" about themselves, so "I" in the line itself says nothing about who speaks. A name inside the quotes is usually the person being spoken to.
Answer with the letter of one choice only."""
TOP_LOGPROBS = 20
SPEAKER_CONFIDENCE = 0.65


class ChoiceClassifier(Protocol):
    def probabilities(self, system: str, prompt: str, letters: list[str]) -> list[float]: ...


# Reads the model's probability for each answer letter from llama-server, instead of letting it write an answer.
class LlamaChoiceClassifier:
    def __init__(self, base_url: str, model: str):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model

    def probabilities(self, system: str, prompt: str, letters: list[str]) -> list[float]:
        payload = {
            "model": self.model, "temperature": 0, "max_tokens": 1, "logprobs": True, "top_logprobs": TOP_LOGPROBS,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        }
        try:
            response = httpx.post(self.url, json=payload, timeout=120)
            top = response.json()["choices"][0]["logprobs"]["content"][0]["top_logprobs"]
        except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
            raise RuntimeError(f"Speaker classifier at {self.url} failed: {e}")
        mass = dict.fromkeys(letters, 0.0)
        for candidate in top:
            if candidate["token"].strip() in mass:
                mass[candidate["token"].strip()] += math.exp(candidate["logprob"])
        total = sum(mass.values())
        return [mass[letter] / total if total else 1 / len(letters) for letter in letters]


# Probability per option, asked with the options in order and reversed and averaged, so position bias cancels.
def classify(classifier: ChoiceClassifier, options: list[str], prompt_for: Callable[[list[str]], str]) -> dict[str, float]:
    if len(options) == 1:
        return {options[0]: 1.0}
    scores = dict.fromkeys(options, 0.0)
    for order in (options, options[::-1]):
        letters = list(string.ascii_uppercase[: len(order)])
        for option, probability in zip(order, classifier.probabilities(SPEAKER_SYSTEM, prompt_for(order), letters)):
            scores[option] += probability / 2
    return scores


def _marked(paragraph: SegmentedParagraph, span_id: str) -> str:
    parts = []
    for span in paragraph.spans:
        text = f'"{span.text}"' if span.kind == "dialogue" else span.text
        parts.append(f">>{text}<<" if span.id == span_id else text)
    return " ".join(parts)


def speaker_prompt(
    previous: list[AttributedParagraph],
    paragraph: SegmentedParagraph,
    span_id: str,
    next_text: str,
    options: list[str],
    descriptions: dict[str, str],
) -> str:
    context = "\n".join(describe_attributed(p) for p in previous) or "(start of story)"
    choices = "\n".join(
        f"{letter}. {option}{': ' + descriptions[option] if descriptions.get(option) else ''}"
        for letter, option in zip(string.ascii_uppercase, options)
    )
    return (
        f"Earlier, with speakers labelled:\n{context}\n\n"
        f"Current paragraph; the line to attribute is marked >> <<:\n{_marked(paragraph, span_id)}\n\n"
        f"Next paragraph:\n{next_text or '(end of story)'}\n\n"
        f"Who says the marked line?\n{choices}\nAnswer:"
    )


SOMEONE_ELSE = "someone else"
ROSTER_PARAGRAPHS = 40


# Who can plausibly say a line at a point in the story: the narrator, whoever spoke in the paragraphs before it (lines
# you set, or the model was sure of), and cast members named in the text around it. Everyone, when that's no narrower.
class Roster:
    def __init__(self, cast: Cast, lookup: dict[str, str]):
        self.everyone = [NARRATOR, *(c.name for c in cast.characters)]
        self.lookup = lookup
        names = sorted((k for k, who in lookup.items() if who not in (NARRATOR, UNKNOWN)), key=len, reverse=True)
        self.names = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, names))})(?!\w)", re.IGNORECASE) if names else None

    def at(self, position: int, segments: list[SegmentedParagraph], done: dict[int, AttributedParagraph]) -> list[str]:
        start = max(0, position - ROSTER_PARAGRAPHS)
        before = [done[p.paragraph] for p in segments[start:position] if p.paragraph in done]
        spoke = {s.speaker for row in before for s in row.spans if s.kind == "dialogue"
                 and (s.edited or (not s.needs_review and (s.speaker_confidence or 0) >= SPEAKER_CONFIDENCE))}
        texts = [p.text for p in segments[start:position + 2]]
        named = {self.lookup[m.group().lower()] for text in texts for m in self.names.finditer(text)} if self.names else set()
        roster = [who for who in self.everyone if who == NARRATOR or who in spoke | named]
        return roster if len(roster) < len(self.everyone) else self.everyone


def speaker_descriptions(cast: Cast) -> dict[str, str]:
    names = cast.narrator.names
    narrator = "the narrator, who tells the story" + (f", also called {', '.join(names)}" if names else "")
    return {NARRATOR: narrator, SOMEONE_ELSE: "a person not listed here", **{c.name: c.description for c in cast.characters}}
