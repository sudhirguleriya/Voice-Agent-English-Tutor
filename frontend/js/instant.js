// Instant coach: corrections while you are still talking. Separate from Live/Practice (own socket, own state).
import { Mic, Partials } from "./mic.js";
import { attachMic, sayBtn } from "./speech.js";
import { $, cap, esc, fmtClock, ICON, showError, store } from "./util.js";

const WINDOW_EVERY_MS = 2000;   // send the sentence so far this often while you keep talking
const PAUSE_MS = 800;           // a shorter pause than Live ends a sentence here

export const instant = {
  state: "idle", ws: null, mic: null, partials: null, id: null,
  elapsed: 0, resumedAt: 0, timer: null, levels: [],
  fixes: new Map(), lines: new Map(), current: null, chime: store.get("chime", true),
  topic: "", help: null, used: new Set(),   // topic helper
  onSummary: null, onState: null,
};
const live = () => instant.state === "running" || instant.state === "paused";

// ---------------------------------------------------------------- lifecycle
export async function startInstant() {
  if (instant.state !== "idle") return;
  Object.assign(instant, { state: "connecting", id: null, elapsed: 0, fixes: new Map(), lines: new Map(), current: null,
                           help: null, used: new Set() });
  instant.topic = $("#inTopic").value.trim();
  resetView();
  if (instant.topic) renderTopic(true);
  render();
  setStatus("Connecting…", "One moment");
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/instant`);
  instant.ws = ws;
  ws.onmessage = (e) => onMessage(JSON.parse(e.data));
  ws.onclose = () => { if (live() || instant.state === "connecting") { showError("Lost connection to the server."); teardown(); } };
  const opened = await new Promise((res) => { ws.onopen = () => res(true); setTimeout(() => res(false), 8000); });
  if (!opened) { showError("Couldn't connect to the Voice Coach server."); teardown(); return; }
  ws.send(JSON.stringify({ type: "start", topic: instant.topic || null }));

  instant.mic = new Mic({
    silenceMs: PAUSE_MS, windowEveryMs: WINDOW_EVERY_MS,
    onWindow: (wav, ms, utt, seq) => send(wav, ms, utt, seq, false),
    onSegment: (wav, ms, utt, seq) => send(wav, ms, utt, seq, true),
    onLevel: pushLevel,
    onSpeaking: (on) => { $("#inMic").classList.toggle("hearing", on); if (!on) instant.partials?.sentenceDone(); },
  });
  if (!(await openMic())) { ws.close(); teardown(); return; }
  attachMic(instant.mic); // speaker buttons mute the mic while they play, so the clip isn't coached
  instant.state = "running";
  instant.resumedAt = Date.now();
  instant.timer = setInterval(() => ($("#inTimer").textContent = fmtClock(now())), 500);
  render();
}

async function openMic() {
  try {
    await instant.mic.start();
    instant.onState?.({ micName: instant.mic.stream?.getAudioTracks()[0]?.label || "Default microphone" });
  } catch (e) {
    showError("Microphone blocked: " + e.message + ". Allow the mic for this page and try again.");
    instant.onState?.({ micError: true });
    return false;
  }
  instant.partials = new Partials(showWords);
  instant.partials.start();
  return true;
}

export async function pauseInstant() {
  if (instant.state === "running") {
    instant.mic.stop();
    instant.partials?.stop();
    instant.elapsed += Date.now() - instant.resumedAt;
    instant.state = "paused";
  } else if (instant.state === "paused") {
    if (!(await openMic())) return;
    instant.resumedAt = Date.now();
    instant.state = "running";
  }
  render();
}

export function endInstant() {
  if (!live()) return;
  if (instant.state === "running") instant.mic.stop(); // flushes the sentence in progress
  instant.partials?.stop();
  clearInterval(instant.timer);
  instant.state = "finishing";
  render();
  setStatus("Saving your session…", "Writing the review");
  try { instant.ws.send(JSON.stringify({ type: "stop" })); } catch { teardown(); }
  setTimeout(() => { if (instant.state === "finishing") { const id = instant.id; teardown(); if (id) instant.onSummary?.(id); } }, 90000);
}

export function primaryInstant() {
  if (instant.state === "idle") return startInstant();
  if (live()) return pauseInstant();
}

function teardown() {
  try { instant.mic?.stop(); } catch {}
  instant.partials?.stop();
  clearInterval(instant.timer);
  try { instant.ws?.close(); } catch {}
  Object.assign(instant, { state: "idle", ws: null, mic: null, partials: null });
  attachMic(null);
  pushLevel(0, true);
  render();
}

function send(wav, ms, utt, seq, final) {
  const ws = instant.ws;
  if (!ws || ws.readyState !== 1) return;
  ws.send(JSON.stringify({ type: "window", utt, seq, final, duration_ms: ms }));
  ws.send(wav);
}

const now = () => instant.elapsed + (instant.state === "running" ? Date.now() - instant.resumedAt : 0);

// ---------------------------------------------------------------- server messages
function onMessage(m) {
  if (m.type === "session") instant.id = m.session_id;
  else if (m.type === "transcript") onTranscript(m);
  else if (m.type === "fix") onFix(m);
  else if (m.type === "fixed") onFixed(m.id);
  else if (m.type === "topic") { instant.help = m; markUsed(); renderTopic(); }
  else if (m.type === "summary") {
    const id = m.summary?.id ?? null;
    teardown();
    if (id) instant.onSummary?.(id); else setStatus("Nothing was said", "Press the mic to start again");
  } else if (m.type === "error") showError(m.message);
}

function onTranscript(m) {
  const prev = instant.lines.get(m.utt);
  if (prev && prev.seq > m.seq) return;
  instant.lines.set(m.utt, { text: m.text, seq: m.seq, final: m.final, speaker: m.speaker });
  renderWords();
  if (m.speaker === "me" && markUsed()) renderTopic();
}

// ---------------------------------------------------------------- topic helper
const norm = (s) => ` ${String(s || "").toLowerCase().replace(/[^a-z0-9' ]+/g, " ").replace(/\s+/g, " ").trim()} `;

// a suggested word counts as "used" once it appears in something you said (any of its word forms: "-s/-ed/-ing")
function markUsed() {
  const said = norm([...instant.lines.values()].filter((l) => l.speaker === "me").map((l) => l.text).join(" "));
  let changed = false;
  for (const w of instant.help?.words || []) {
    const base = norm(w.word).trim();
    const stem = base.length > 4 ? base.replace(/(ing|ed|es|s)$/, "") : base;
    if (!instant.used.has(w.word) && stem.length > 2 && new RegExp(`\\b${stem.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`).test(said)) {
      instant.used.add(w.word);
      changed = true;
    }
  }
  return changed;
}

function renderTopic(loading = false) {
  const body = $("#inTopicBody"), name = $("#inTopicName"), h = instant.help;
  name.hidden = !(h?.topic || instant.topic);
  name.textContent = h?.topic || instant.topic || "";
  if (loading || (!h && instant.topic && instant.state !== "idle")) {
    body.innerHTML = `<p class="loading">Finding useful words for “${esc(instant.topic)}”…</p>`;
    return;
  }
  if (!h) {
    body.innerHTML = `<p class="sub">Type a topic, or just start talking: 5 useful words and a few sentences about your topic appear here.</p>`;
    return;
  }
  const usedN = h.words.filter((w) => instant.used.has(w.word)).length;
  body.innerHTML = `
    <div class="group"><span class="label">5 words to use${usedN ? ` · ${usedN} used` : ""}</span>
      ${h.words.map((w) => `<div class="tw ${instant.used.has(w.word) ? "used" : ""}"><span class="w">${esc(w.word)}</span>
        <span class="m">${esc(w.meaning)}</span><span class="ok" title="You used it">${ICON.check(14)}</span>${sayBtn(w.word)}</div>`).join("")}</div>
    ${h.sentences.length ? `<div class="group"><span class="label">You could say</span>
      ${h.sentences.map((s) => `<div class="next">${ICON.arrow("#4F46E5", 16)}<span>${esc(s)}</span>${sayBtn(s)}</div>`).join("")}</div>` : ""}`;
}

$("#inTopicForm").onsubmit = (e) => {
  e.preventDefault();
  instant.topic = $("#inTopic").value.trim();
  if (instant.state === "running" || instant.state === "paused") {
    instant.ws?.send(JSON.stringify({ type: "topic", text: instant.topic }));
    if (instant.topic) renderTopic(true);
  } else {
    $("#inTopicBody").innerHTML = instant.topic
      ? `<p class="sub">Got it: “${esc(instant.topic)}”. Words and sentences appear when you start.</p>`
      : `<p class="sub">Topic cleared. It will be detected from what you say.</p>`;
  }
};

function onFix(f) {
  instant.fixes.set(f.id, { ...f, fixed: false });
  instant.current = f.id;
  showHero(true);
  addListItem(f);
  updateStats();
  if (instant.chime) chime();
}

function onFixed(id) {
  const f = instant.fixes.get(id);
  if (!f) return;
  f.fixed = true;
  const row = $(`#inList [data-fix="${id}"]`);
  if (row) { row.classList.add("fixed"); row.querySelector(".state-chip").outerHTML = `<span class="state-chip ok">${ICON.check(12)} Fixed by you</span>`; }
  if (instant.current === id) showHero(true);
  updateStats();
}

// ---------------------------------------------------------------- view
function resetView() {
  $("#inList").innerHTML = `<p class="empty">Corrections appear here as you talk. Each one is shown once.</p>`;
  $("#inWords").innerHTML = `<p class="empty">Your words appear here as you speak.</p>`;
  $("#inMeta").textContent = "";
  showHero();
  updateStats();
  pushLevel(0, true);
  renderTopic();
}

function showHero(pop = false) {
  const box = $("#inHero"), f = instant.fixes.get(instant.current);
  if (!f) {
    box.className = "card hero idle";
    box.innerHTML = instant.state === "running" || instant.state === "paused"
      ? `<p class="sub">Listening for mistakes. Just keep talking.</p>`
      : `<p class="sub">Start, then talk normally. If you slip, the fix shows up here in big letters.</p>`;
    return;
  }
  box.className = "card hero " + (f.fixed ? "fixed" : "fix") + (pop ? " pop" : "");
  box.innerHTML = `<span class="say-label">${f.fixed ? `${ICON.check(14)} You fixed it` : "Say instead"}</span>
    <div class="big"><s>${esc(f.wrong)}</s>${ICON.arrow("#5F6672", 26)}${f.right ? `<b>${esc(f.right)}</b>` : `<span class="rm">leave it out</span>`}</div>
    <div class="why-line">${esc(f.why)} <span class="tag">${cap(f.category)}</span>${f.times_seen > 1 ? `<span class="tag rep">${f.times_seen}× so far</span>` : ""}</div>`;
}

function addListItem(f) {
  const box = $("#inList");
  box.querySelector(".empty")?.remove();
  box.insertAdjacentHTML("afterbegin", `<div class="mistake new" data-fix="${f.id}">
    <div class="fix"><s>${esc(f.wrong)}</s>${ICON.arrow("#5F6672")}${f.right ? `<b>${esc(f.right)}</b>` : `<span class="rm">leave it out</span>`}
      <span class="tag">${cap(f.category)}</span><span class="state-chip">Say it again</span></div>
    <span class="why">${f.times_seen > 1 ? `<span class="tag rep">${f.times_seen}× so far</span> ` : ""}${esc(f.why)} · ${fmtClock(now())}</span></div>`);
}

function updateStats() {
  const all = [...instant.fixes.values()], fixed = all.filter((f) => f.fixed).length;
  $("#inCount").textContent = all.length;
  $("#inFixed").textContent = fixed;
  $("#inRate").textContent = all.length ? Math.round((fixed / all.length) * 100) + "%" : "–";
  $("#inMeta").textContent = all.length ? `${all.length} so far` : "";
}

function renderWords(partial = instant.partialText) {
  const lines = [...instant.lines.entries()].sort((a, b) => a[0] - b[0]).slice(-6);
  const box = $("#inWords");
  if (!lines.length && !partial) return;
  box.innerHTML = lines.map(([, l]) => `<p class="said"${l.speaker !== "me" ? ' style="opacity:.5"' : ""}>${l.speaker !== "me" ? "Someone else: " : ""}${esc(l.text)}</p>`).join("")
    + (partial ? `<p class="now">${esc(partial)}<span class="caret"></span></p>` : "");
  box.scrollTop = box.scrollHeight;
}
function showWords(text) { instant.partialText = text; renderWords(text); }

function setStatus(main, sub) { $("#inStatus").textContent = main; if (sub !== undefined) $("#inSub").textContent = sub; }

export function render() {
  const st = instant.state, mic = $("#inMic"), pause = $("#inPause"), end = $("#inEnd");
  mic.classList.toggle("on", st === "running");
  mic.classList.toggle("paused", st === "paused");
  mic.disabled = st === "connecting" || st === "finishing";
  mic.setAttribute("aria-label", st === "idle" ? "Start instant coaching" : st === "paused" ? "Resume" : "Pause");
  pause.hidden = end.hidden = !live();
  pause.innerHTML = st === "paused" ? `${ICON.play}<span>Resume</span>` : `${ICON.pause}<span>Pause</span>`;
  $("#inDot").className = "dot" + (st === "running" ? " live" : st === "paused" ? " paused" : "");
  if (st === "running") setStatus("Coaching you live", "Talk normally; fixes appear below");
  else if (st === "paused") setStatus("Paused", "Press Resume or Space to continue");
  else if (st === "idle") { setStatus("Ready", "Press the mic or Space to start"); $("#inTimer").textContent = fmtClock(instant.elapsed); }
  if (!instant.current) showHero();
  instant.onState?.({ state: st, mode: "instant" });
}

function pushLevel(v, reset = false) {
  const n = 30;
  if (reset) instant.levels = new Array(n).fill(0);
  else { instant.levels.unshift(v); instant.levels.length = n; }
  const box = $("#inWave");
  if (box.children.length !== n) box.innerHTML = "<span></span>".repeat(n);
  [...box.children].forEach((b, i) => {
    b.style.height = Math.max(4, Math.min(42, 4 + (instant.levels[i] || 0) * 42 * 1.6)) + "px";
    b.className = i > n * 0.75 ? "old" : "";
  });
}

// a short, soft two-note chime. The mic is NOT muted for it (that would cut the sentence you are in the middle
// of); the browser's echo cancellation keeps it out of the recording.
let audioCtx = null;
function chime() {
  try {
    audioCtx ||= new AudioContext();
    const t = audioCtx.currentTime;
    [[660, 0], [880, 0.09]].forEach(([f, d]) => {
      const o = audioCtx.createOscillator(), g = audioCtx.createGain();
      o.frequency.value = f; o.type = "sine";
      g.gain.setValueAtTime(0.0001, t + d); g.gain.exponentialRampToValueAtTime(0.06, t + d + 0.02); g.gain.exponentialRampToValueAtTime(0.0001, t + d + 0.18);
      o.connect(g).connect(audioCtx.destination); o.start(t + d); o.stop(t + d + 0.2);
    });
  } catch {}
}

$("#inChime").checked = instant.chime;
$("#inChime").onchange = (e) => store.set("chime", (instant.chime = e.target.checked));
resetView(); // empty-state placeholders and a flat waveform before the first session
// the mic button is wired in main.js (it first checks that nothing else is listening)
$("#inPause").onclick = () => pauseInstant();
$("#inEnd").onclick = () => endInstant();
