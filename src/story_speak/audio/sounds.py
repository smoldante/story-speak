import hashlib
import os
import re
import shutil
import subprocess
from functools import cache
from pathlib import Path

import librosa
import numpy as np
import soundfile as sf

from story_speak.audio.asr import pronunciations
from story_speak.audio.processing import DENOISE_DELAY_SECONDS, TRIM_TOP_DB, heard_chain
from story_speak.core.schema import HeardEffect, TakeSounds, TimedSound
from story_speak.core.store import Story

MODEL_REPO = "proclivitystudios/charsiu-en-w2v2-fc-10ms-ONNX"
MODEL_FILE = "onnx/model_quantized.onnx"
MODEL_REVISION = "c2700e05ee27e249f1257e438f8760261642bc6f"
METHOD = f"{MODEL_REVISION}|2"
MODEL_RATE = 16000
FRAME_SECONDS = 0.01
MIN_CONFIDENCE = 0.45
# The model's outputs in order; the first is silence.
MODEL_SOUNDS = ("sil ng f m ae r uw n iy aw v uh ow aa er hh z k ch w ey zh t eh y ah b p th dh ao g l jh oy sh d ay s ih").split()
_IPA_SOUNDS = {
    "aɪə": "ay ah", "aɪɚ": "ay er", "aɪ": "ay", "aʊ": "aw", "eɪ": "ey", "oʊ": "ow", "əʊ": "ow", "ɔɪ": "oy", "tʃ": "ch", "dʒ": "jh",
    "iː": "iy", "i": "iy", "uː": "uw", "u": "uw", "ɑː": "aa", "ɑːɹ": "aa r", "ɔːɹ": "ao r", "oːɹ": "ao r", "ɛɹ": "eh r", "ɪɹ": "ih r",
    "ʊɹ": "uh r", "ɔː": "ao", "ɔ": "ao", "oː": "ao", "ɜː": "er", "ɚ": "er", "əl": "ah l", "ə": "ah", "ɐ": "ah", "ʌ": "ah", "æ": "ae",
    "ɛ": "eh", "ɪ": "ih", "ᵻ": "ih", "ʊ": "uh", "iə": "iy ah", "a": "aa", "ɑ": "aa", "ɑ̃": "aa n", "ɡ": "g", "ɾ": "t", "ʔ": "t", "ŋ": "ng",
    "θ": "th", "ð": "dh", "ʃ": "sh", "ʒ": "zh", "ɹ": "r", "r": "r", "j": "y", "h": "hh", "n̩": "ah n", "x": "k",
    **{letter: letter for letter in "bdfklmnpstvwz"},
}
_TOKEN_RE = re.compile(r"\[[^\]]+\]|(?:[a-z]-(?=[a-z]))|\w+(?:'\w+)*")


# Why a take's sounds have no timings.
class SoundError(ValueError):
    pass


# The ways a word may be said, as lowercase ARPAbet; espeak reads the words the dictionary lacks.
@cache
def _ways_to_say(word: str) -> list[list[str]]:
    known = pronunciations().get(word)
    if known:
        return [list(way) for way in dict.fromkeys(tuple(p.rstrip("012").lower() for p in way) for way in known)]
    if not shutil.which("espeak-ng"):
        raise SoundError(f"the dictionary lacks “{word}”; install espeak-ng to read it")
    spoken = subprocess.run(["espeak-ng", "-q", "-v", "en-us", "--ipa", "--sep=_", "--", word], capture_output=True, text=True)
    parts = [p for p in re.split(r"[_\s]+", re.sub("[ˈˌ]", "", spoken.stdout)) if p]
    unknown = [p for p in parts if p not in _IPA_SOUNDS]
    if unknown or not parts:
        raise SoundError(f"no English sounds for “{word}”; give it a respelling")
    return [" ".join(_IPA_SOUNDS[p] for p in parts).split()]


# Each word's ways to be said, and each tag such as [laugh] as its own text; a stuttered letter ("d-didn't") is the next
# word's first sound.
def _spoken(text: str) -> list[str | list[list[str]]]:
    tokens = _TOKEN_RE.findall(text.lower().replace("’", "'"))
    spoken = []
    for token, following in zip(tokens, [*tokens[1:], ""]):
        if token.startswith("["):
            spoken.append(token)
        elif token.endswith("-") and following.startswith(token[0]):
            spoken.append([way[:1] for way in _ways_to_say(following.rstrip("-"))])
        else:
            spoken.append(_ways_to_say(token.rstrip("-")))
    return spoken


# The best-fitting path of the text's sounds through the model's frames, with optional silence between words and an
# optional free stretch at each tag. Gives each sound's first and end frame and its mean probability, and for each tag
# the gap between the sounds around it.
def align(log_probs: np.ndarray, text: str) -> tuple[list[tuple[str, int, int, float]], list[tuple[str, int, int]]]:
    scores, labels, sources = [], [], []

    def add(label: str, score: np.ndarray, before: list[int]) -> int:
        scores.append(score)
        labels.append(label)
        sources.append([len(labels) - 1, *before])
        return len(labels) - 1

    silence, anything = log_probs[:, 0], log_probs.max(axis=1) + np.log(0.5)
    openings = {add("", silence, [])}
    ends, at_start, tags, count = [0], True, [], 0
    for token in _spoken(text):
        if isinstance(token, str):
            tags.append((token.strip("[]"), len(labels)))
            free = add("", anything, ends)
            if at_start:
                openings.add(free)
            ends = [*ends, free, add("", silence, [free])]
            continue
        finished = []
        for way in token:
            before = ends
            for position, sound in enumerate(way):
                node = add(sound, log_probs[:, MODEL_SOUNDS.index(sound)], before)
                if at_start and position == 0:
                    openings.add(node)
                before = [node]
            finished += before
        count += 1
        ends, at_start = [*finished, add("", silence, finished)], False

    emitted = np.stack(scores, axis=1)
    frames = len(emitted)
    best = np.where([n in openings for n in range(len(labels))], emitted[0], -np.inf)
    came_from = np.zeros((frames, len(labels)), dtype=np.int32)
    for t in range(1, frames):
        picks = [max(s, key=best.__getitem__) for s in sources]
        came_from[t] = picks
        best = best[picks] + emitted[t]
    last = max(ends, key=best.__getitem__)
    if not np.isfinite(best[last]):
        raise SoundError("its audio is too short for its words")
    path = [last]
    for t in range(frames - 1, 0, -1):
        path.append(int(came_from[t][path[-1]]))
    path.reverse()

    sounds, nodes, start = [], [], 0
    for t in range(1, frames + 1):
        if t < frames and path[t] == path[start]:
            continue
        if labels[path[start]]:
            sounds.append((labels[path[start]], start, t, float(np.exp(emitted[start:t, path[start]]).mean())))
            nodes.append(path[start])
        start = t
    gaps = []
    for tag, node in tags:
        before = [end for (_, _, end, _), n in zip(sounds, nodes) if n < node]
        after = [begin for (_, begin, _, _), n in zip(sounds, nodes) if n > node]
        gaps.append((tag, max(before, default=0), min(after, default=frames)))
    return sounds, gaps


# The part of each tag's gap with something to hear, in seconds; a tag the voice skipped is left out.
def _audible(wav: np.ndarray, rate: int, gaps: list[tuple[str, int, int]]) -> list[TimedSound]:
    hop = int(rate * FRAME_SECONDS)
    loudness = librosa.feature.rms(y=wav, frame_length=hop * 2, hop_length=hop)[0]
    loud = loudness > loudness.max() * 10 ** (-TRIM_TOP_DB / 20)
    heard = []
    for tag, start, end in gaps:
        frames = np.flatnonzero(loud[start:end])
        if len(frames):
            heard.append((tag, (start + frames[0]) * FRAME_SECONDS, (start + frames[-1] + 1) * FRAME_SECONDS))
    return heard


# Times the sounds of takes with a phonetic alignment model on the CPU. The model loads on first use.
class SoundTimer:
    def __init__(self):
        self.session = None

    # The log probability of every model sound in each 10 ms of a clip.
    def log_probs(self, wav: np.ndarray, rate: int) -> np.ndarray:
        if self.session is None:
            self.session = _load_model()
        audio = librosa.resample(wav, orig_sr=rate, target_sr=MODEL_RATE)
        audio = ((audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)).astype(np.float32)
        logits = self.session.run(None, {self.session.get_inputs()[0].name: audio[None]})[0][0]
        return logits - np.logaddexp.reduce(logits, axis=1, keepdims=True)

    def _time(self, audio: Path, text: str, key: str) -> TakeSounds:
        wav, rate = sf.read(audio, dtype="float32")
        sounds, gaps = align(self.log_probs(wav, rate), text)
        confidence = float(np.mean([c for *_, c in sounds])) if sounds else 1.0
        return TakeSounds(key=key, confidence=confidence, tags=_audible(wav, rate, gaps),
                          sounds=[(s, a * FRAME_SECONDS, b * FRAME_SECONDS) for s, a, b, _ in sounds])

    # A take's sounds and tags in seconds of its wav, kept with the take until its audio or text changes.
    def take(self, story: Story, take: Path, text: str) -> TakeSounds:
        key = hashlib.sha1(take.read_bytes() + f"|{text}|{METHOD}".encode()).hexdigest()
        timed = story.take_sounds(take)
        if not timed or timed.key != key:
            timed = self._time(take, text, key)
            story.write_take_sounds(take, timed)
        return _fitting(timed)

    # A take's sounds and tags in seconds of its audio as heard, denoised and through its effects. A glide that changes
    # tempo along the way is timed on the heard audio itself.
    def heard(self, story: Story, take: Path, heard: Path, text: str, denoise: bool, effect: HeardEffect | None,
              overlay: HeardEffect | None) -> tuple[list[TimedSound], list[TimedSound]]:
        chain, _ = heard_chain(take, effect, overlay)
        if "atempo@" in chain:
            timed = _fitting(self._time(heard, text, ""))
            return timed.sounds, timed.tags
        timed = self.take(story, take, text)
        delay = DENOISE_DELAY_SECONDS if denoise else 0.0
        tempo = float(np.prod([float(t) for t in re.findall(r"atempo=([\d.]+)", chain)]))
        as_heard = lambda found: [(name, (start + delay) / tempo, (end + delay) / tempo) for name, start, end in found]
        return as_heard(timed.sounds), as_heard(timed.tags)

    # Writes a take's timings beside its wav.
    def write_file(self, story: Story, take: Path, text: str):
        output = story.sounds_file(take)
        output.unlink(missing_ok=True)
        timed = self.take(story, take, text)
        write_labels(output, timed.sounds, timed.tags)


# Writes timings a line each: start, end, then the sound or [tag], as Audacity reads labels.
def write_labels(output: Path, sounds: list[TimedSound], tags: list[TimedSound]):
    rows = sorted([*sounds, *((f"[{tag}]", start, end) for tag, start, end in tags)], key=lambda row: row[1])
    output.write_text("".join(f"{start:.2f}\t{end:.2f}\t{name}\n" for name, start, end in rows), encoding="utf-8")


def _fitting(timed: TakeSounds) -> TakeSounds:
    if timed.confidence < MIN_CONFIDENCE:
        raise SoundError(f"its audio doesn't fit its words well enough, {timed.confidence:.2f} of 1")
    return timed


# Whether a take is timed ("timed"), was tried and doesn't fit its words ("unfit"), or neither (""). own_file says its
# timings belong in a file beside it, so it isn't timed without one; a line sheet's go with its exported lines.
def timing_state(story: Story, take: Path, own_file: bool) -> str:
    if own_file and story.sounds_file(take).is_file():
        return "timed"
    tried = story.take_sounds(take)
    if tried and tried.confidence < MIN_CONFIDENCE:
        return "unfit"
    return "timed" if tried and not own_file else ""


# onnxruntime sends usage data to Microsoft unless this is set before it loads.
def _load_model():
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    from huggingface_hub import hf_hub_download, try_to_load_from_cache
    import onnxruntime

    cached = try_to_load_from_cache(MODEL_REPO, MODEL_FILE, revision=MODEL_REVISION)
    found = isinstance(cached, str)
    print("Loading the sound timing model " + ("from the cache" if found else "(downloading it once, about 95 MB)"), flush=True)
    path = cached if found else hf_hub_download(MODEL_REPO, MODEL_FILE, revision=MODEL_REVISION)
    return onnxruntime.InferenceSession(path, providers=["CPUExecutionProvider"])
