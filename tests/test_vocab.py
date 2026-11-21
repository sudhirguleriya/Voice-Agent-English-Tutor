"""Practice topic vocabulary: cleaning, exclusions, caching, and the endpoint (AI faked)."""
from fastapi.testclient import TestClient

from app.main import app
from app.practice_agent import vocab


def test_clean_words_drops_bad_items_and_exclusions():
    raw = {"words": [
        {"word": "itinerary.", "meaning": "a trip plan", "example": "I made an itinerary."},
        {"word": "Itinerary", "meaning": "dup", "example": "dup"},
        {"word": "scenic", "meaning": "pretty views", "example": ""},                   # no supporting sentence
        {"word": "unwind", "meaning": "relax", "example": "I went there to unwind."},  # excluded below
        {"word": "getaway", "meaning": "short holiday", "example": "It was a quick getaway."},
    ]}
    out = vocab.clean_words(raw, exclude=["Unwind"], n=10)
    assert [w["word"] for w in out] == ["itinerary", "getaway"]
    assert out[0] == {"word": "itinerary", "meaning": "a trip plan", "example": "I made an itinerary."}


def test_topic_vocab_is_cached_per_topic_and_exclusions(monkeypatch):
    calls = []

    def fake(**kw):
        calls.append(kw["user"])
        return {"words": [{"word": f"w{i}", "meaning": "m", "example": f"I use w{i}."} for i in range(12)]}

    vocab._cache.clear()
    monkeypatch.setattr(vocab, "json_call", fake)
    first = vocab.topic_vocab("A trip I enjoyed")
    assert len(first) == 10 and vocab.topic_vocab("a trip I enjoyed") == first and len(calls) == 1
    vocab.topic_vocab("A trip I enjoyed", exclude=[w["word"] for w in first])
    assert len(calls) == 2


def test_vocab_endpoint(monkeypatch):
    monkeypatch.setattr("app.api.routes.topic_vocab", lambda topic, exclude: [{"word": "itinerary", "meaning": "plan", "example": "I made an itinerary."}])
    r = TestClient(app).post("/api/vocab", json={"topic": "Travel", "exclude": []}).json()
    assert r == {"topic": "Travel", "words": [{"word": "itinerary", "meaning": "plan", "example": "I made an itinerary."}]}
