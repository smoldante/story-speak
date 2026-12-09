from pathlib import Path

from story_speak.audio.effects import (TRANSFORMS, effect_problems, flattened, load_library, stacked_in,
                                       strength_problem)
from story_speak.audio.processing import treated
from story_speak.core.schema import CAST, MAX_STRENGTH, NARRATOR, EffectStep, HeardEffect, VoiceEffect
from story_speak.core.store import Branch, story_named
from story_speak.runtime.services import STATE_DIR
from story_speak.web.views import story_picker

PREVIEW_DIR = STATE_DIR / "effect-previews"
SAMPLE_CLIP = Path(__file__).with_name("static") / "samples" / "narration.opus"
NEW_EFFECT = VoiceEffect(name="new effect", steps=[])
STACK = "stack"


# The effect being edited, as the Effects page's form holds it: its name, description, whether it's signed and its max
# strength, then a step per step_transform field with its settings in step<n>_<setting> fields (blank takes the
# setting's default), how it follows strength in step<n>_follows and step<n>_base, and a stack's effect in step<n>_effect.
def draft_from_form(form) -> VoiceEffect:
    text = str(form.get("max_strength", "")).strip()
    try:
        max_strength = float(text) if text else 1
    except ValueError:
        raise ValueError(f"Max strength must be a number, not “{text}”.")
    if not 1 <= max_strength <= MAX_STRENGTH:
        raise ValueError(f"Max strength goes from 1 (the chain as built) to {MAX_STRENGTH}, not {max_strength:g}.")
    steps = []
    for n, transform in enumerate(form.getlist("step_transform")):
        spec = TRANSFORMS.get(transform)
        if spec is None and transform != STACK:
            raise ValueError(f"Step {n + 1} uses {transform}, which isn't a transform. Pick one from the list.")
        label = spec.label if spec else "Another effect"
        params = {}
        for key, param in (spec.params if spec else {}).items():
            params[key] = _step_number(form, n, key, param.default, f"{label}: {param.label}")
        follows = _step_number(form, n, "follows", 1, f"{label}: follows strength")
        base = _step_number(form, n, "base", 0, f"{label}: base")
        for name, value in (("follows strength", follows), ("base", base)):
            if not -MAX_STRENGTH <= value <= MAX_STRENGTH:
                raise ValueError(f"Step {n + 1} ({label}): {name} goes from {-MAX_STRENGTH} to {MAX_STRENGTH}, not {value:g}.")
        steps.append(EffectStep.model_validate({"transform": transform, "params": params, "follows": follows, "base": base,
                                                "effect": str(form.get(f"step{n}_effect", "")) if transform == STACK else ""}))
    return VoiceEffect(name=str(form.get("name", "")).strip() or NEW_EFFECT.name, description=str(form.get("description", "")).strip(),
                       signed=form.get("signed") == "1", max_strength=max_strength, steps=steps)


# A step's number field from the editor's form, default when blank; what names it in the error.
def _step_number(form, n: int, key: str, default: float, what: str) -> float:
    text = str(form.get(f"step{n}_{key}", "")).strip()
    try:
        return float(text) if text else default
    except ValueError:
        raise ValueError(f"Step {n + 1} ({what}) must be a number, not “{text}”.")


def default_step(transform: str) -> EffectStep:
    if transform == STACK:
        return EffectStep(transform=STACK)
    return EffectStep.model_validate({"transform": transform, "params": {key: p.default for key, p in TRANSFORMS[transform].params.items()}})


# The draft after one editing action from its form: add:<transform>, up:<n>, down:<n>, remove:<n>, retype:<n> (a step
# just changed to another transform starts from that transform's defaults), or refresh (redrawn as it is, after a
# change to its strength range).
def edited(draft: VoiceEffect, action: str) -> VoiceEffect:
    verb, _, rest = action.partition(":")
    steps = list(draft.steps)
    if verb == "refresh":
        return draft
    if verb == "add" and (rest in TRANSFORMS or rest == STACK):
        steps.append(default_step(rest))
    elif verb in ("up", "down", "remove", "retype") and rest.isdigit():
        n = int(rest)
        if not 0 <= n < len(steps):
            raise ValueError(f"There's no step {n + 1}. Refresh the Effects page.")
        if verb == "remove":
            steps.pop(n)
        elif verb == "retype":
            steps[n] = default_step(steps[n].transform)
        else:
            other = n - 1 if verb == "up" else n + 1
            if 0 <= other < len(steps):
                steps[n], steps[other] = steps[other], steps[n]
    else:
        raise ValueError(f"Unknown edit {action}. Refresh the Effects page.")
    return draft.model_copy(update={"steps": steps})


# Where an effect is in use, one line per story or branch: its voice changes and the speakers starting with it.
def effect_users(work_root: Path, name: str) -> list[str]:
    users = []
    for story_name, _ in story_picker(work_root):
        story = story_named(work_root, story_name)
        changes = sum(c.effect == name for c in story.voice_changes())
        bases = []
        if story.has(CAST) and not isinstance(story, Branch):
            cast = story.cast()
            bases = ([f"{NARRATOR}'s narration"] * (cast.narrator.narration_effect == name) + [NARRATOR] * (cast.narrator.base_effect == name)
                     + [c.name for c in cast.characters if c.base_effect == name])
        parts = ([f"{changes} voice change{'s' if changes != 1 else ''}"] if changes else []) + (
            [f"base effect of {', '.join(bases)}"] if bases else [])
        if parts:
            users.append(f"{story_name}: {'; '.join(parts)}")
    stackers = stacked_in(load_library(), name)
    return users + ([f"the effect{'s' if len(stackers) > 1 else ''} {', '.join(stackers)}, stacked"] if stackers else [])


# Points every story's voice changes and cast effects (narrator and characters) at a renamed effect's new name.
def rename_effect_in_stories(work_root: Path, old: str, new: str):
    swap = lambda effect: new if effect == old else effect
    for story_name, _ in story_picker(work_root):
        story = story_named(work_root, story_name)
        changes = story.voice_changes()
        if any(c.effect == old for c in changes):
            story.write_voice_changes([c.model_copy(update={"effect": swap(c.effect)}) for c in changes])
        if not story.has(CAST) or isinstance(story, Branch):
            continue
        cast = story.cast()
        narrator = cast.narrator.model_copy(update={"base_effect": swap(cast.narrator.base_effect),
                                                    "narration_effect": swap(cast.narrator.narration_effect)})
        characters = [c.model_copy(update={"base_effect": swap(c.base_effect)}) for c in cast.characters]
        renamed = cast.model_copy(update={"narrator": narrator, "characters": characters})
        if renamed != cast:
            story.write_cast(renamed)


# The clips a draft can be tried on, as (clip, label): the narration that ships with story-speak, then every wav in the
# voice library's voice folders.
def sample_clips(library: Path) -> list[tuple[Path, str]]:
    voices = sorted(library.glob("*/*.wav")) if library.is_dir() else []
    return [(SAMPLE_CLIP, "built-in narration (LibriVox)"), *((clip, f"{clip.parent.name}/{clip.name}") for clip in voices)]


# A sample clip through the draft at a strength, or gliding across the clip from it to strength_end, made in the
# preview cache; refuses a clip that isn't the built-in narration or in the voice library.
def preview_effect(effect: VoiceEffect, strength: float, sample: Path, library: Path, strength_end: float | None = None) -> Path:
    allowed = sample.resolve() == SAMPLE_CLIP.resolve() or sample.resolve().is_relative_to(library.resolve())
    if not sample.is_file() or not allowed:
        raise ValueError("Pick a sample clip from the list.")
    ends = [strength, *([strength_end] if strength_end is not None else [])]
    effects = load_library()
    problems = effect_problems(effect, effects) + [p for p in (strength_problem(effect, s) for s in ends) if p]
    if problems:
        raise ValueError(" ".join(problems))
    heard = HeardEffect(effect=flattened(effects, effect), strength=strength, strength_end=strength_end)
    return treated(sample, heard, False, PREVIEW_DIR)
