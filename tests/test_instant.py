"""Instant coach: precision guards, self-correction detection, and the WebSocket flow (AI faked)."""
from fastapi.testclient import TestClient

from app.api import instant_ws
from app.audio import stt as stt_mod
from app.instant.coach import apply_fixes, clean_fixes, self_corrected
from app.main import app
from app.storage import repo
from tests.test_api import wav


# ---------------------------------------------------------------- pure helpers
def test_clean_fixes_keeps_only_real_well_formed_fixes():
    raw = {"fixes": [
        {"wrong": "I go", "right": "I went", "why": "past tense after yesterday", "category": "tense", "rule": "Past simple (go -> went)"},
        {"wrong": "she don't", "right": "she doesn't", "why": "x", "category": "subject_verb_agreement", "rule": "third person"},  # not said
        {"wrong": "market", "right": "market", "why": "no-op", "category": "article", "rule": "x"},
        {"wrong": "to market", "right": "to the market", "why": "the for known places", "category": "nonsense", "rule": ""},
        {"wrong": "I go", "right": "I went", "why": "duplicate", "category": "tense", "rule": "past simple"},
    ]}
    out = clean_fixes(raw, "Yesterday I go to market and buy vegetables")
    assert [(f["wrong"], f["right"]) for f in out] == [("I go", "I went"), ("to market", "to the market")]
    assert out[0]["rule"] == "past simple" and out[1]["category"] == "other"


def test_self_correction_same_sentence_and_later():
    fix = {"wrong": "I go", "right": "I went"}
    assert not self_corrected(fix, "Yesterday I go to the market", same_sentence=True)
    assert self_corrected(fix, "Yesterday I go, sorry, I went to the market", same_sentence=True)
    assert self_corrected(fix, "Then I went home", same_sentence=False)
    assert not self_corrected(fix, "Then we go home", same_sentence=False)
    # the right form contains the wrong one ("market" -> "the market"): must come after it
    art = {"wrong": "market", "right": "the market"}
    assert not self_corrected(art, "I went to market", same_sentence=True)
    assert self_corrected(art, "I went to market, to the market", same_sentence=True)


def test_same_mistake_with_more_context_is_one_fix():
    from app.instant.coach import same_fix
    assert same_fix({"wrong": "go", "right": "went"}, {"wrong": "He go", "right": "He went"})
    assert not same_fix({"wrong": "go", "right": "went"}, {"wrong": "buy", "right": "bought"})
    assert not same_fix({"wrong": "have", "right": "has"}, {"wrong": "have two car", "right": "have two cars"})


def test_topic_help_is_cleaned():
    from app.instant.coach import clean_topic_help
    raw = {"topic": "  Planning a trip  ", "sentences": ["I booked the flights.", " ", "We need an itinerary.", "x", "y"],
           "words": [{"word": "itinerary.", "meaning": "a plan of your trip"}, {"word": "Itinerary", "meaning": "dup"},
                     {"word": "", "meaning": "empty"}, {"word": "book", "meaning": "reserve"},
                     {"word": "luggage", "meaning": "bags"}, {"word": "layover", "meaning": "stop"},
                     {"word": "sightseeing", "meaning": "visiting places"}, {"word": "sixth", "meaning": "too many"}]}
    h = clean_topic_help(raw)
    assert h["topic"] == "Planning a trip"
    assert [w["word"] for w in h["words"]] == ["itinerary", "book", "luggage", "layover", "sightseeing"]
    assert h["sentences"] == ["I booked the flights.", "We need an itinerary.", "x"]


def test_topic_helper_on_start_and_after_first_sentence(monkeypatch):
    calls = []

    def fake_topic(said, hint):
        calls.append((list(said), hint))
        return {"topic": hint or "Weekend", "words": [{"word": "itinerary", "meaning": "trip plan"}], "sentences": ["We left early."]}

    stt_mod.set_stt(Script(["We go to Goa last week"]))
    monkeypatch.setattr(instant_ws, "topic_help", fake_topic)
    monkeypatch.setattr(instant_ws, "check", lambda *a: [])
    monkeypatch.setattr(instant_ws.speaker, "classify", lambda w: ("me", None))
    monkeypatch.setattr(instant_ws, "build_summary", lambda sid: {"id": sid})
    monkeypatch.setattr(instant_ws.patterns, "maybe_run", lambda: None)
    c = TestClient(app)
    with c.websocket_connect("/ws/instant") as ws:
        ws.send_json({"type": "start", "topic": "Trip to Goa"})
        ws.receive_json()                                    # session
        first = collect(ws, "topic")
        assert first[-1]["topic"] == "Trip to Goa" and first[-1]["words"][0]["word"] == "itinerary"
        ws.send_json({"type": "window", "utt": 1, "seq": 1, "final": True, "duration_ms": 2000}); ws.send_bytes(wav())
        collect(ws, "transcript")
        ws.send_json({"type": "topic", "text": "Beach holidays"})
        again = collect(ws, "topic")
        assert again[-1]["topic"] == "Beach holidays"
        ws.send_json({"type": "stop"})
        collect(ws, "summary")
    assert calls[0] == ([], "Trip to Goa")
    assert calls[-1] == (["We go to Goa last week"], "Beach holidays")
    assert repo.list_sessions()[0]["topic"] == "Trip to Goa"   # the chosen topic is kept on the session


def test_apply_fixes():
    fixes = [{"wrong": "I go", "right": "I went"}, {"wrong": "vegetable", "right": "vegetables"}]
    assert apply_fixes("Yesterday I go and buy vegetable", fixes) == "Yesterday I went and buy vegetables"


# ---------------------------------------------------------------- websocket flow
class Script:
    name, streaming = "fake", False

    def __init__(self, texts):
        self.texts = list(texts)

    def transcribe(self, data):
        return self.texts.pop(0)


def fake_check(text, context, rules):
    out = []
    if "I go" in text:
        out.append({"wrong": "I go", "right": "I went", "why": "past tense", "category": "tense", "rule": "past simple"})
    if "two car" in text:
        out.append({"wrong": "two car", "right": "two cars", "why": "plural after two", "category": "plural", "rule": "plurals"})
    return out


def collect(ws, until):
    msgs = []
    while True:
        m = ws.receive_json()
        msgs.append(m)
        if m["type"] == until:
            return msgs


def test_instant_session_flags_once_detects_fix_and_saves(monkeypatch):
    # window 1 (mid-sentence) -> the final version of the same sentence -> a later sentence that fixes it
    stt_mod.set_stt(Script(["Yesterday I go", "Yesterday I go to market, I went to market", "I have two car"]))
    monkeypatch.setattr(instant_ws, "check", fake_check)
    monkeypatch.setattr(instant_ws.speaker, "classify", lambda w: ("me", None))
    monkeypatch.setattr(instant_ws, "build_summary", lambda sid: {**repo.get_session(sid), "all_mistakes": []})
    monkeypatch.setattr(instant_ws.patterns, "maybe_run", lambda: None)

    c = TestClient(app)
    with c.websocket_connect("/ws/instant") as ws:
        ws.send_json({"type": "start"})
        sid = ws.receive_json()["session_id"]
        ws.send_json({"type": "window", "utt": 1, "seq": 1, "final": False, "duration_ms": 2000}); ws.send_bytes(wav())
        first = collect(ws, "fix")
        assert first[-1]["wrong"] == "I go" and first[-1]["right"] == "I went"
        ws.send_json({"type": "window", "utt": 1, "seq": 2, "final": True, "duration_ms": 4000}); ws.send_bytes(wav())
        second = collect(ws, "fixed")                    # said "I went" after "I go" in the same sentence
        assert second[-1]["id"] == first[-1]["id"]
        assert not any(m["type"] == "fix" for m in second)   # the same mistake is never shown twice
        ws.send_json({"type": "window", "utt": 2, "seq": 1, "final": True, "duration_ms": 2000}); ws.send_bytes(wav())
        third = collect(ws, "fix")
        assert third[-1]["right"] == "two cars"
        ws.send_json({"type": "stop"})
        collect(ws, "summary")

    s = repo.get_session(sid)
    assert s["mode"] == "instant" and [u["text"] for u in s["utterances"]] == [
        "Yesterday I go to market, I went to market", "I have two car"]
    m1 = s["utterances"][0]["mistakes"][0]
    assert m1["corrected"] == "I went" and "corrected yourself" in m1["explanation"]
    assert s["utterances"][1]["corrected"] == "I have two cars"


def test_empty_instant_session_is_not_kept(monkeypatch):
    monkeypatch.setattr(instant_ws.patterns, "maybe_run", lambda: None)
    c = TestClient(app)
    with c.websocket_connect("/ws/instant") as ws:
        ws.send_json({"type": "start"})
        sid = ws.receive_json()["session_id"]
        ws.send_json({"type": "stop"})
        assert ws.receive_json() == {"type": "summary", "summary": None}
    assert repo.get_session(sid) is None
