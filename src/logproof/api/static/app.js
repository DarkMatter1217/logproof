const $ = (id) => document.getElementById(id);
let current = null;      // session currently open
let lastExplanation = null;

function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function getJSON(url, opts) {
  const res = await fetch(url, opts);
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  return res.json();
}

async function refreshStream() {
  try {
    const s = await getJSON("/stream");
    if (s.lines_read === undefined) { $("stream-stats").textContent = s.message || "No replay yet."; return; }
    $("stream-stats").textContent =
      `${s.running ? "Running" : "Stopped"} | ${Number(s.lines_read).toLocaleString()} lines read at ` +
      `${Math.round(s.rate_actual || 0).toLocaleString()} lines/s | log time ${s.current_log_ts || "-"} | ` +
      `scored ${Number(s.sessions_closed).toLocaleString()} times, ${Number(s.sessions_flagged).toLocaleString()} sessions flagged | ` +
      `decision ${Number(s.mean_decision_ms || 0).toFixed(2)} ms`;
    $("recent-lines").textContent = s.recent_lines.map((l) => `L${l.line_id} ${l.ts.replace("T", " ")} ${l.level} ${l.content}`).join("\n");
    // Leave the list alone under the mouse, or a click can land on a row that was just replaced.
    if (!$("flagged").matches(":hover")) $("flagged").innerHTML = s.flagged.map((f) =>
      `<li data-block="${esc(f.block_id)}"><span>${esc(f.block_id)}</span><span>${f.n_lines} lines</span></li>`).join("");
  } catch (e) {
    $("stream-stats").textContent = "Stream unavailable: " + e.message;
  }
}

let wanted = null;       // last session the user asked for

// The newest stored explanation for the chosen variant.
function storedExplanation() {
  return current.explanations.findLast((x) => x.variant === $("variant").value);
}

async function openSession(blockId) {
  wanted = blockId;
  $("claims").innerHTML = "";
  $("explain-status").textContent = "";
  lastExplanation = null;
  let session;
  try {
    session = await getJSON(`/sessions/${encodeURIComponent(blockId)}`);
  } catch (e) {
    if (wanted !== blockId) return;
    current = null;
    $("session-title").textContent = e.message;
    $("session-meta").textContent = $("session-lines").innerHTML = "";
    $("controls").hidden = $("lines-title").hidden = true;
    return;
  }
  if (wanted !== blockId) return;  // another session was opened in the meantime
  current = session;
  $("session-title").textContent = current.block_id;
  $("session-meta").textContent =
    `${current.n_lines} lines, ${current.first_ts.replace("T", " ")} to ${current.last_ts.replace("T", " ")} | ` +
    `detector: ${current.flagged ? "flagged" : "not flagged"} (score ${current.anomaly_score.toFixed(3)}) | dataset label: ${current.label}`;
  $("controls").hidden = false;
  $("lines-title").hidden = false;
  renderLines([]);
  showVariant();
}

function renderLines(cited, focus = []) {
  const set = new Set(cited), f = new Set(focus);
  $("session-lines").innerHTML = current.lines.map((l) =>
    `<tr id="L${l.line_id}" class="${set.has(l.line_id) ? "cited" : ""} ${f.has(l.line_id) ? "focus" : ""} ${l.level !== "INFO" ? "warn" : ""}">` +
    `<td class="id">L${l.line_id}</td><td class="ts">${l.ts.replace("T", " ")}</td><td class="lvl">${l.level}</td>` +
    `<td>${esc(l.content)}</td></tr>`).join("");
}

function renderClaims() {
  const showHidden = $("show-hidden").checked;
  const claims = lastExplanation.claims.filter((c) => c.shown || showHidden);
  $("claims").innerHTML = claims.map((c, i) => {
    const failed = (c.reasons || []).filter((r) => !r.passed).map((r) => esc(r.detail));
    return `<li class="${c.verdict} ${c.shown ? "" : "hidden-claim"}" data-i="${i}">` +
      `<span class="tag ${c.verdict}-tag">${c.verdict}${c.shown ? "" : " (hidden)"}</span><span class="claim-text">${esc(c.claim)}</span> ` +
      `<span class="cites">${c.cited_line_ids.map((x) => "L" + x).join(" ")}</span>` +
      (failed.length ? `<div class="reasons">${failed.join("; ")}</div>` : "") + `</li>`;
  }).join("") || "<li>No claims to show.</li>";
  const allCited = lastExplanation.claims.filter((c) => c.shown).flatMap((c) => c.cited_line_ids);
  renderLines(allCited);
  [...$("claims").querySelectorAll("li[data-i]")].forEach((li) => li.addEventListener("click", () => {
    const c = claims[Number(li.dataset.i)];
    renderLines(allCited, c.cited_line_ids);
    const first = c.cited_line_ids[0];
    if (first && $("L" + first)) $("L" + first).scrollIntoView({ block: "center", behavior: "smooth" });
  }));
  const hidden = lastExplanation.claims.filter((c) => !c.shown).length;
  $("explain-status").textContent = `${lastExplanation.claims.length - hidden} shown, ${hidden} hidden by the checker (${lastExplanation.model})`;
}

function showVariant() {
  lastExplanation = storedExplanation() || null;
  if (lastExplanation) { renderClaims(); return; }
  $("claims").innerHTML = "";
  $("explain-status").textContent = "";
  renderLines([]);
}

async function explain() {
  if (!current) return;
  const blockId = current.block_id;
  $("explain-status").textContent = "Asking the LLM (this can take a while on a local model)...";
  $("explain-btn").disabled = true;
  try {
    const out = await getJSON("/analyze", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ block_id: blockId, variant: $("variant").value, explain: "always" }),
    });
    if (wanted !== blockId) return;  // the user moved on to another session
    lastExplanation = out.results[0].explanation;
    if (lastExplanation.variant === $("variant").value) renderClaims();
    // All four variants are stored now, so switching between them needs no new call.
    const session = await getJSON(`/sessions/${encodeURIComponent(blockId)}`);
    if (wanted !== blockId) return;
    current = session;
    showVariant();
  } catch (e) {
    if (wanted === blockId) $("explain-status").textContent = "Failed: " + e.message;
  } finally {
    $("explain-btn").disabled = false;
  }
}

$("flagged").addEventListener("click", (e) => {
  const li = e.target.closest("li[data-block]");
  if (li) openSession(li.dataset.block);
});
$("lookup").addEventListener("submit", (e) => { e.preventDefault(); openSession($("block-input").value.trim()); });
$("explain-btn").addEventListener("click", explain);
$("show-hidden").addEventListener("change", () => lastExplanation && renderClaims());
$("variant").addEventListener("change", () => current && showVariant());

refreshStream();
setInterval(refreshStream, 2000);
