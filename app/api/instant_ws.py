"""WebSocket for the Instant coach (separate from /ws/session).

Client -> server
    {"type": "start"}
    {"type": "window", "utt": 3, "seq": 2, "final": false, "duration_ms": 4100} + next frame: WAV bytes
        While you talk, the browser sends the current sentence so far (last ~8 s) about every 2 s;
        "final": true is the whole sentence when you pause.
    {"type": "topic", "text": "Planning a trip to Goa"}   set or change the topic (also allowed in "start")
    {"type": "stop"}

Server -> client
    {"type": "topic", "topic", "words": [{"word", "meaning"}], "sentences": [...]}
        topic helper: sent after a topic is set, after the first sentence, then every few sentences
    {"type": "session", "session_id"}
    {"type": "transcript", "utt", "seq", "final", "text", "speaker"}
    {"type": "fix", "id", "utt", "wrong", "right", "why", "category", "times_seen"}
    {"type": "fixed", "id"}                 you said the right form after the correction
    {"type": "summary", "summary"}          after stop (same review as other sessions)
    {"type": "error", "message"}

Windows are processed concurrently (at most 3 at a time) so a slow check never holds up the next one; a result
for an older window of a sentence is dropped if a newer one already came back. Every correction is shown once
per sentence. Sentences and their corrections are saved when the session ends.
"""
import asyncio
import json
import logging
import time
from collections import deque

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..audio import speaker
from ..audio.stt import get_stt, is_noise
from ..instant.coach import apply_fixes, check, key, same_fix, self_corrected, topic_help
from ..llm import friendly
from ..patterns import engine as patterns
from ..storage import repo
from ..summary.summarize import build_summary

log = logging.getLogger("instant")
router = APIRouter()
OPEN_FIX_SECONDS = 30  # how long a correction waits for the speaker to fix it
TOPIC_EVERY = 3        # refresh the topic helper after this many new sentences


class InstantSession:
    def __init__(self, ws: WebSocket, session_id: int):
        self.ws, self.session_id = ws, session_id
        self.sem = asyncio.Semaphore(3)
        self.tasks: set[asyncio.Task] = set()
        self.started: dict[int, int] = {}       # utt -> newest seq that started processing
        self.done: dict[int, int] = {}          # utt -> newest seq whose transcript was shown
        self.final_text: dict[int, str] = {}    # utt -> final transcript (only the speaker's own sentences)
        self.shown: dict[int, dict] = {}        # utt -> {key: fix}
        self.open: list[dict] = []              # corrections waiting to be fixed
        self.context: deque[str] = deque(maxlen=3)
        self.next_id = 1
        self.closed = False
        # topic helper
        self.topic_hint: str | None = None
        self.said: list[str] = []               # the speaker's finished sentences, for detecting the topic
        self.since_topic = 0
        self.topic_sent = False
        self.topic_running = False
        self.topic_again = False

    async def send(self, msg: dict):
        if not self.closed:
            try:
                await self.ws.send_text(json.dumps(msg))
            except Exception:
                self.closed = True

    def submit(self, utt: int, seq: int, final: bool, wav: bytes):
        t = asyncio.create_task(self.process(utt, seq, final, wav))
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)

    async def process(self, utt: int, seq: int, final: bool, wav: bytes):
        async with self.sem:
            if not final and self.started.get(utt, -1) > seq:
                return  # a newer window of this sentence is already on its way
            self.started[utt] = max(seq, self.started.get(utt, -1))
            try:
                text, (who, _score) = await asyncio.gather(asyncio.to_thread(get_stt().transcribe, wav),
                                                           asyncio.to_thread(speaker.classify, wav))
            except Exception as e:
                if final:
                    await self.send({"type": "error", "message": "Speech to text: " + friendly(e)})
                return
            if is_noise(text):
                return
            if not final and self.done.get(utt, -1) > seq:
                return  # stale: a newer transcript of this sentence was already shown
            self.done[utt] = max(seq, self.done.get(utt, -1))
            await self.send({"type": "transcript", "utt": utt, "seq": seq, "final": final, "text": text, "speaker": who})
            if who != "me":
                return  # someone else talking: shown, never corrected
            await self.detect_self_corrections(utt, text)
            if final:
                self.final_text[utt] = text
                self.said.append(text)
                self.since_topic += 1
                if not self.topic_sent or self.since_topic >= TOPIC_EVERY:
                    self.refresh_topic()
            try:
                fixes = await asyncio.to_thread(check, text, list(self.context), repo.known_rules())
            except Exception as e:
                log.warning("instant check failed: %s", e)
                if final:
                    await self.send({"type": "error", "message": "Checking: " + friendly(e)})
                fixes = []
            if final:
                self.context.append(text)
            seen_before = repo.rule_counts([f["rule"] for f in fixes])
            shown = self.shown.setdefault(utt, {})
            for f in fixes:
                if key(f) in shown or any(same_fix(f, s) for s in shown.values()):
                    continue
                f = {**f, "id": self.next_id, "utt": utt, "at": time.time(), "fixed": False}
                self.next_id += 1
                shown[key(f)] = f
                self.open.append(f)
                await self.send({"type": "fix", **{k: f[k] for k in ("id", "utt", "wrong", "right", "why", "category")},
                                 "times_seen": seen_before.get(f["rule"], 0) + 1})

    # ------------------------------------------------------------ topic helper
    def set_topic(self, text: str | None):
        self.topic_hint = (text or "").strip()[:200] or None
        if self.topic_hint or self.said:
            self.refresh_topic()

    def refresh_topic(self):
        """One request at a time; a refresh asked for meanwhile runs right after (with the newest input)."""
        if self.topic_running:
            self.topic_again = True
            return
        self.topic_running = True
        # kept out of self.tasks on purpose: ending the session never waits for the topic helper
        self.topic_task = asyncio.create_task(self._topic())

    async def _topic(self):
        try:
            while True:
                self.topic_again = False
                self.since_topic = 0
                try:
                    help_ = await asyncio.to_thread(topic_help, list(self.said), self.topic_hint)
                    if help_["words"] or help_["sentences"]:
                        self.topic_sent = True
                        await self.send({"type": "topic", **help_})
                except Exception as e:
                    log.info("topic helper failed: %s", e)  # optional feature: stay quiet
                if not self.topic_again or self.closed:
                    return
        finally:
            self.topic_running = False

    async def detect_self_corrections(self, utt: int, text: str):
        now = time.time()
        self.open = [f for f in self.open if not f["fixed"] and now - f["at"] < OPEN_FIX_SECONDS]
        for f in self.open:
            if f["utt"] <= utt and self_corrected(f, text, same_sentence=f["utt"] == utt):
                f["fixed"] = True
                await self.send({"type": "fixed", "id": f["id"]})

    def persist(self):
        """Save each finished sentence with its corrections (feeds Sessions and My Focus Areas)."""
        for utt, text in sorted(self.final_text.items()):
            fixes = list(self.shown.get(utt, {}).values())
            u = repo.add_utterance(self.session_id, "me", text)
            mistakes = [{"original": f["wrong"], "corrected": f["right"], "category": f["category"], "rule": f["rule"],
                         "explanation": f["why"] + (" (you corrected yourself)" if f["fixed"] else "")} for f in fixes]
            repo.save_analysis(u["id"], apply_fixes(text, fixes), mistakes, {})

    async def finish(self, send_summary: bool):
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        self.persist()
        repo.end_session(self.session_id)
        if send_summary and self.final_text:
            try:
                summary = await asyncio.to_thread(build_summary, self.session_id)
                await self.send({"type": "summary", "summary": summary})
            except Exception as e:
                await self.send({"type": "error", "message": "Writing the summary: " + friendly(e)})
        elif send_summary:
            await self.send({"type": "summary", "summary": None})
        if not self.final_text:
            repo.delete_session(self.session_id)  # nothing was said: don't keep an empty session
        asyncio.get_running_loop().run_in_executor(None, patterns.maybe_run)


@router.websocket("/ws/instant")
async def instant_socket(ws: WebSocket):
    await ws.accept()
    sess: InstantSession | None = None
    header: dict | None = None
    try:
        while True:
            msg = await ws.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                if sess and header is not None and len(msg["bytes"]) >= 8000:
                    sess.submit(int(header.get("utt", 0)), int(header.get("seq", 0)), bool(header.get("final")), msg["bytes"])
                header = None
                continue
            data = json.loads(msg.get("text") or "{}")
            kind = data.get("type")
            if kind == "start" and not sess:
                topic = (data.get("topic") or "").strip()[:200] or None
                sess = InstantSession(ws, repo.create_session("instant", topic))
                await sess.send({"type": "session", "session_id": sess.session_id})
                if topic:
                    sess.set_topic(topic)
            elif kind == "window" and sess:
                header = data
            elif kind == "topic" and sess:
                sess.set_topic(data.get("text"))
            elif kind == "stop" and sess:
                await sess.finish(send_summary=True)
                sess = None
                break
    except WebSocketDisconnect:
        pass
    finally:
        if sess:
            sess.closed = True
            await sess.finish(send_summary=False)
