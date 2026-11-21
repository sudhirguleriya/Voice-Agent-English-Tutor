"""Topic vocabulary for Practice: 10 useful words for the chosen topic, each with a meaning and a supporting
example sentence, shown as the conversation starts ("10 more" adds another batch without repeats).

Uses the same small fast model as the Instant coach's topic helper. Results are cached per topic, and the page
asks for them as soon as a topic is picked, so they are usually ready before the partner says hello.
"""
from collections import OrderedDict
from threading import Lock

from ..analysis.schema import clean
from ..config import settings
from ..llm import json_call

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["words"],
    "properties": {"words": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["word", "meaning", "example"],
        "properties": {
            "word": {"type": "string"},
            "meaning": {"type": "string", "description": "max 8 simple words"},
            "example": {"type": "string", "description": "a natural first-person sentence using the word, under 16 words"},
        }}}},
}

SYSTEM = """You help a {language} learner prepare to talk about a topic.
Give exactly {n} useful words or short phrases for talking about THIS topic in conversation: a mix of nouns, verbs,
adjectives and common phrases, a little above everyday level (good for a B1-B2 speaker), all different.
For each: a meaning in at most 8 simple words, and one natural example sentence (under 16 words, first person
where it fits) that uses the word exactly as written, so the learner can say it in the conversation.
Do not repeat any of these words: {exclude}"""

_cache: "OrderedDict[tuple, list]" = OrderedDict()
_lock = Lock()


def clean_words(raw: dict, exclude: list[str], n: int) -> list[dict]:
    skip = {e.strip().lower() for e in exclude}
    out = []
    for w in raw.get("words") or []:
        if not isinstance(w, dict):
            continue
        word = clean(w.get("word")).strip(" .,'\"")
        example = clean(w.get("example"))
        if not word or word.lower() in skip or not example:
            continue
        skip.add(word.lower())
        out.append({"word": word, "meaning": clean(w.get("meaning"))[:80], "example": example})
    return out[:n]


def topic_vocab(topic: str, exclude: list[str] | None = None, n: int = 10) -> list[dict]:
    topic = " ".join((topic or "").split())[:200] or "Small talk: my day so far"
    exclude = [e for e in (exclude or []) if e][:60]
    model = settings.vocab_model
    if not model:
        return []
    cache_key = (model, topic.lower(), tuple(sorted(e.lower() for e in exclude)), n)
    with _lock:
        if cache_key in _cache:
            _cache.move_to_end(cache_key)
            return _cache[cache_key]
    raw = json_call(model=model, name="topic_vocab", schema=SCHEMA, max_tokens=1400, fast=True,
                    system=SYSTEM.format(language=settings.language, n=n, exclude=", ".join(exclude) or "(none)"),
                    user=f"Topic: {topic}")
    words = clean_words(raw, exclude, n)
    with _lock:
        _cache[cache_key] = words
        while len(_cache) > 64:
            _cache.popitem(last=False)
    return words
