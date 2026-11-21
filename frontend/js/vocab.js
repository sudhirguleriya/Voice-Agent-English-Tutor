// Practice: "Topic vocabulary". 10 words for the chosen topic, each with a meaning and a supporting sentence;
// "10 more" adds another batch. Fetched as soon as a topic is picked, so it's ready when the conversation starts.
// Words get a tick once you say them.
import { sayBtn } from "./speech.js";
import { $, esc, highlight, ICON, postJSON } from "./util.js";

const pending = new Map();   // topic -> Promise of the first 10 words (prefetch)
const state = { topic: "", words: [], used: new Set(), loading: false };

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
  Object.assign(state, { topic, words: [], used: new Set(), loading: true });
  render();
  prefetchVocab(topic);
  const words = await pending.get(topic);
  if (state.topic !== topic) return; // the topic changed meanwhile
  state.words = words;
  state.loading = false;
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
  $("#prVocab").innerHTML = `<p class="sub">Pick a topic: 10 useful words, each with an example sentence, appear here so you can use them in the conversation.</p>`;
  $("#prVocabCount").textContent = "";
}

function render() {
  const box = $("#prVocab");
  if (!state.topic) return renderEmpty();
  if (!state.words.length) {
    box.innerHTML = state.loading ? `<p class="loading">Finding useful words for “${esc(state.topic)}”…</p>`
      : `<p class="sub">Couldn't load words for this topic. <button type="button" class="linkbtn" id="vbRetry">Try again</button></p>`;
    $("#vbRetry")?.addEventListener("click", () => { pending.delete(state.topic); const t = state.topic; state.topic = ""; showVocab(t); });
    $("#prVocabCount").textContent = "";
    return;
  }
  const used = state.words.filter((w) => state.used.has(w.word)).length;
  $("#prVocabCount").textContent = `${used} of ${state.words.length} used`;
  box.innerHTML = state.words.map((w) => `<div class="vw ${state.used.has(w.word) ? "used" : ""}">
      <div class="top"><span class="w">${esc(w.word)}</span><span class="m">${esc(w.meaning)}</span>
        <span class="ok" title="You used it">${ICON.check(14)}</span>${sayBtn(w.word)}</div>
      <div class="ex"><span>${highlight(w.example, [w.word], "")}</span>${sayBtn(w.example)}</div></div>`).join("")
    + (state.words.length < 20 ? `<button type="button" class="btn small more-btn" id="vbMore" ${state.loading ? "disabled" : ""}>${state.loading ? "Loading…" : "10 more words"}</button>` : "");
  $("#vbMore")?.addEventListener("click", more);
}

renderEmpty();
