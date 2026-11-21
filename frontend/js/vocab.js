// Practice: topic vocabulary (left column). 10 words for the chosen topic as compact chips; hover or tap a word
// to see its meaning and a supporting sentence below the list. "10 more" adds another batch (max 20).
// Fetched as soon as a topic is picked, so it's ready when the conversation starts. Said words get a tick.
import { sayBtn } from "./speech.js";
import { $, esc, highlight, ICON, postJSON } from "./util.js";

const pending = new Map();   // topic -> Promise of the first 10 words (prefetch)
const state = { topic: "", words: [], used: new Set(), loading: false, selected: null };

function fetchWords(topic, exclude = []) {
  return postJSON("/api/vocab", { topic, exclude }).then((r) => r.words || []);
}

// start loading early (topic chip clicked / typed); safe to call often
export function prefetchVocab(topic) {
  topic = (topic || "").trim();
  if (!topic || pending.has(topic)) return;
  const p = fetchWords(topic).catch(() => { pending.delete(topic); return []; });
  pending.set(topic, p);
}

export async function showVocab(topic) {
  topic = (topic || "").trim();
  if (!topic) { renderEmpty(); return; }
  if (topic === state.topic && state.words.length) { render(); return; }
  Object.assign(state, { topic, words: [], used: new Set(), loading: true, selected: null });
  render();
  prefetchVocab(topic);
  const words = await pending.get(topic);
  if (state.topic !== topic) return; // the topic changed meanwhile
  state.words = words;
  state.loading = false;
  state.selected = words[0]?.word || null;
  render();
}

async function more() {
  const topic = state.topic;
  state.loading = true;
  render();
  try {
    const extra = await fetchWords(topic, state.words.map((w) => w.word));
    if (state.topic === topic) state.words = state.words.concat(extra).slice(0, 20);
  } catch {}
  state.loading = false;
  render();
}

// tick the words the learner actually said (word forms like "booked" for "book" count too)
export function markVocabUsed(text) {
  const said = ` ${String(text || "").toLowerCase().replace(/[^a-z0-9' ]+/g, " ")} `;
  let changed = false;
  for (const w of state.words) {
    const base = w.word.toLowerCase().replace(/[^a-z0-9' ]+/g, " ").trim();
    const stem = base.length > 4 ? base.replace(/(ing|ed|es|s)$/, "") : base;
    if (!state.used.has(w.word) && stem.length > 2 && said.includes(` ${stem}`)) { state.used.add(w.word); changed = true; }
  }
  if (changed) render();
}

function renderEmpty() {
  $("#prVocab").innerHTML = `<p class="sub">Pick a topic: 10 useful words appear here.</p>`;
  $("#prVocabCount").textContent = "";
  $("#prVocabDetail").innerHTML = "";
}

function renderDetail() {
  const w = state.words.find((x) => x.word === state.selected);
  $("#prVocabDetail").innerHTML = w
    ? `<span class="w">${esc(w.word)}${sayBtn(w.word)}</span><span>${esc(w.meaning)}</span>
       <span class="ex"><span>“${highlight(w.example, [w.word], "")}”</span>${sayBtn(w.example)}</span>`
    : `<span>Hover or tap a word to see its meaning and an example sentence.</span>`;
}

function render() {
  const box = $("#prVocab");
  if (!state.topic) return renderEmpty();
  if (!state.words.length) {
    box.innerHTML = state.loading ? `<p class="sub">Finding useful words…</p>`
      : `<p class="sub">Couldn't load words. <button type="button" class="linkbtn" id="vbRetry">Try again</button></p>`;
    $("#vbRetry")?.addEventListener("click", () => { pending.delete(state.topic); const t = state.topic; state.topic = ""; showVocab(t); });
    $("#prVocabCount").textContent = "";
    $("#prVocabDetail").innerHTML = "";
    return;
  }
  const used = state.words.filter((w) => state.used.has(w.word)).length;
  $("#prVocabCount").textContent = `${used}/${state.words.length}`;
  box.innerHTML = state.words.map((w) => `<button type="button" class="vchip ${state.used.has(w.word) ? "used" : ""}"
      data-word="${esc(w.word)}" aria-pressed="${w.word === state.selected}" title="${esc(w.meaning)}">
      <span class="ok" aria-label="used">${ICON.check(13)}</span><span>${esc(w.word)}</span></button>`).join("")
    + (state.words.length < 20 ? `<button type="button" class="btn small more-btn" id="vbMore" ${state.loading ? "disabled" : ""}>${state.loading ? "Loading…" : "10 more words"}</button>` : "");
  $("#vbMore")?.addEventListener("click", more);
  renderDetail();
}

// hover (mouse) or tap/focus (touch, keyboard) a word to see its details
function select(e) {
  const chip = e.target.closest(".vchip");
  if (!chip || chip.dataset.word === state.selected) return;
  state.selected = chip.dataset.word;
  document.querySelectorAll("#prVocab .vchip").forEach((c) => c.setAttribute("aria-pressed", String(c === chip)));
  renderDetail();
}
$("#prVocab").addEventListener("mouseover", select);
$("#prVocab").addEventListener("focusin", select);
$("#prVocab").addEventListener("click", select);

renderEmpty();
