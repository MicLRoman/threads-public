// ── tiny helpers ─────────────────────────────────────────────
const $ = sel => document.querySelector(sel);
const $$ = sel => document.querySelectorAll(sel);

const fmt = n => {
  if (!n && n !== 0) return "0";
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + "M";
  if (n >= 1_000) return (n / 1_000).toFixed(1) + "k";
  return String(n);
};

const escapeHtml = s => (s || "")
  .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

const toast = (msg, type = "") => {
  const t = $("#toast");
  t.textContent = msg;
  t.className = `toast ${type}`;
  t.classList.remove("hidden");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => t.classList.add("hidden"), 3500);
};

const api = async (path, opts = {}) => {
  const r = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
};

// ── runtime config (filled from /api/config) ─────────────────
const CFG = { handle: "your_handle", brand: "Threads Lab" };

async function loadConfig() {
  try {
    const r = await api("/api/config");
    if (r.handle) CFG.handle = r.handle;
    if (r.brand) CFG.brand = r.brand;
  } catch (e) { /* keep defaults — the UI still works */ }
  $$(".js-handle").forEach(el => el.textContent = CFG.handle);
  $$(".js-brand").forEach(el => el.textContent = CFG.brand);
  $$(".js-handle-link").forEach(el => el.href = `https://www.threads.com/@${CFG.handle}`);
  document.title = `${CFG.brand}`;
}

// ── tabs ─────────────────────────────────────────────────────
function openTab(name) {
  const btn = document.querySelector(`.tab[data-tab="${name}"]`);
  const panel = $(`#tab-${name}`);
  if (!btn || !panel) return;
  $$(".tab").forEach(x => x.classList.remove("active"));
  $$(".tab-panel").forEach(x => x.classList.remove("active"));
  btn.classList.add("active");
  panel.classList.add("active");
  routeTab(name);
}

$$(".tab").forEach(t => {
  t.addEventListener("click", () => openTab(t.dataset.tab));
});

function routeTab(name) {
  if (name === "dashboard") loadDashboard();
  if (name === "viral") { loadViral(); loadKeywords(); }
  if (name === "my") loadMyPosts();
  if (name === "insights") { loadInsights(); loadVoice(); }
}

// ── SEED KEYWORDS ────────────────────────────────────────────
async function loadKeywords() {
  try {
    const kws = await api("/api/keywords");
    const list = $("#keywords-list");
    if (!kws.length) {
      list.innerHTML = `<span class="muted">no keywords yet — add some above so the daily cron can find viral posts for you.</span>`;
      return;
    }
    list.innerHTML = kws.map(k => `
      <span class="post-meta-item" style="margin-right: 6px; cursor: pointer;">
        ${escapeHtml(k.keyword)}
        <span style="opacity: 0.5; margin-left: 8px;" onclick="removeKeyword('${escapeHtml(k.keyword)}')">×</span>
      </span>
    `).join("");
  } catch (e) {
    toast(e.message, "error");
  }
}

async function addKeyword() {
  const kw = $("#new-keyword").value.trim();
  if (!kw) return toast("type a keyword first", "error");
  try {
    await api("/api/keywords/add", { method: "POST", body: { keyword: kw } });
    $("#new-keyword").value = "";
    loadKeywords();
  } catch (e) { toast(e.message, "error"); }
}

async function removeKeyword(kw) {
  if (!confirm(`Remove "${kw}"?`)) return;
  try {
    await api("/api/keywords/remove", { method: "POST", body: { keyword: kw } });
    loadKeywords();
  } catch (e) { toast(e.message, "error"); }
}

async function discoverNow() {
  const btn = $("#discover-btn");
  const status = $("#discover-status");
  btn.disabled = true;
  btn.textContent = "🔄 running…";
  status.innerHTML = "scraping each keyword…";
  try {
    const r = await api("/api/discover/now", { method: "POST" });
    const tried = (r.keywords_tried || []).map(k =>
      `<strong>${k.keyword}</strong>: ${k.scraped || 0} scraped`
    ).join(" · ");
    if (r.total_scraped > 0) {
      status.innerHTML = `✅ found <strong>${r.total_scraped}</strong> · ${tried}`;
      toast(`got ${r.total_scraped} viral posts`, "success");
      loadViral();
    } else {
      const hint = r.hint ? `<br><span style="color: var(--warning)">⚠ ${r.hint}</span>` : "";
      status.innerHTML = `${tried || r.error}${hint}`;
    }
  } catch (e) {
    status.innerHTML = `❌ ${e.message}`;
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "🚀 Discover viral posts NOW";
  }
}

// ── DASHBOARD ─────────────────────────────────────────────────
async function loadDashboard() {
  try {
    const d = await api("/api/dashboard");
    const aiBadge = $("#ai-badge");
    aiBadge.textContent = `ai: ${d.ai_backend}`;
    aiBadge.className = `badge ${d.ai_configured ? "ok" : "warn"}`;

    const bd = $("#bd-badge");
    bd.textContent = `scraper: ${d.brightdata_configured ? "bright data" : "manual"}`;
    bd.className = `badge ${d.brightdata_configured ? "ok" : "warn"}`;

    const s = d.summary;
    const acc = s.account;
    const accFollowers = acc ? fmt(acc.followers) : "—";

    $("#stats-grid").innerHTML = `
      <div class="stat-card">
        <div class="stat-label">Viral pool</div>
        <div class="stat-value">${fmt(s.viral_pool.total)}</div>
        <div class="stat-sub">${fmt(s.viral_pool.selling)} that sell</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">@${CFG.handle}</div>
        <div class="stat-value">${accFollowers}</div>
        <div class="stat-sub">followers</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Posts generated</div>
        <div class="stat-value">${fmt(s.my_posts_generated)}</div>
        <div class="stat-sub">${fmt(s.my_posts_posted)} posted</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Total views</div>
        <div class="stat-value">${fmt(s.total_views)}</div>
        <div class="stat-sub">${fmt(s.total_likes)} likes · ${fmt(s.total_replies)} replies</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Clicks → coconect.io</div>
        <div class="stat-value">${fmt(s.total_clicks)}</div>
        <div class="stat-sub">${fmt(s.total_signups)} signups</div>
      </div>
    `;

    // format performance table
    const fp = d.format_performance;
    if (fp && Object.keys(fp).length) {
      const rows = Object.entries(fp).map(([fmtName, v]) => `
        <tr>
          <td><strong>${fmtName}</strong></td>
          <td>${v.count}</td>
          <td>${v.avg_score}</td>
          <td>${fmt(v.avg_views)}</td>
          <td>${v.avg_replies}</td>
          <td>${fmt(v.total_clicks)}</td>
          <td>${fmt(v.total_signups)}</td>
        </tr>
      `).join("");
      $("#format-table tbody").innerHTML = rows;
    }
  } catch (e) {
    toast("Failed to load dashboard: " + e.message, "error");
  }
}

// ── VIRAL ────────────────────────────────────────────────────
async function loadViral() {
  try {
    const only = $("#only-selling").checked ? "?only_selling=1" : "";
    const viral = await api(`/api/viral${only}`);
    const list = $("#viral-list");
    if (!viral.length) {
      list.innerHTML = `<div class="card muted">No viral posts yet. Add some via URL, keyword search, or manual paste above.</div>`;
      return;
    }
    list.innerHTML = viral.map(renderViralCard).join("");
  } catch (e) {
    toast(e.message, "error");
  }
}

function renderViralCard(v) {
  const analysis = v.analysis_json ? JSON.parse(v.analysis_json) : null;
  return `
    <div class="post-card">
      <div class="post-meta">
        <span class="post-meta-item">@${escapeHtml(v.author_handle || "?")}</span>
        ${v.is_selling ? '<span class="post-meta-item selling">🛒 sells</span>' : ''}
        <span class="post-meta-item score">virality ${v.virality_score}</span>
        ${v.source ? `<span class="post-meta-item">${escapeHtml(v.source.split(":")[0])}</span>` : ''}
      </div>
      <div class="post-body">${escapeHtml(v.text)}</div>
      <div class="post-metrics">
        <span class="post-metric">👁 <strong>${fmt(v.views)}</strong></span>
        <span class="post-metric">❤️ <strong>${fmt(v.likes)}</strong></span>
        <span class="post-metric">💬 <strong>${fmt(v.replies)}</strong></span>
        <span class="post-metric">🔁 <strong>${fmt(v.reposts)}</strong></span>
      </div>
      ${analysis ? renderAnalysis(analysis) : ''}
      <div class="post-actions">
        ${!analysis ? `<button class="btn-ghost" onclick="analyzeViral(${v.id})">🧬 analyze funnel</button>` : ''}
        <button class="btn-ghost" onclick="generateFromViral(${v.id})">✍️ generate inspired by this</button>
      </div>
    </div>
  `;
}

function renderAnalysis(a) {
  return `
    <div class="post-analysis">
      <div class="post-analysis-row"><strong>hook:</strong> ${escapeHtml(a.hook || "—")}</div>
      <div class="post-analysis-row"><strong>format:</strong> ${escapeHtml(a.format || "—")}</div>
      <div class="post-analysis-row"><strong>trigger:</strong> ${escapeHtml(a.trigger || "—")}</div>
      <div class="post-analysis-row"><strong>cta:</strong> ${escapeHtml(a.cta_type || "—")}</div>
      <div class="post-analysis-row"><strong>selling:</strong> ${escapeHtml(a.selling_what || "—")}</div>
      <div class="post-analysis-row"><strong>funnel:</strong> ${escapeHtml(a.funnel_pattern || "—")}</div>
      <div class="post-analysis-row"><strong>why viral:</strong> ${escapeHtml(a.why_viral || "—")}</div>
    </div>
  `;
}

async function analyzeViral(id) {
  toast("analyzing…");
  try {
    await api(`/api/viral/${id}/analyze`, { method: "POST" });
    toast("done", "success");
    loadViral();
  } catch (e) { toast(e.message, "error"); }
}

async function scrapeUrl() {
  const url = $("#scrape-url").value.trim();
  if (!url) return toast("paste a URL first", "error");
  toast("scraping…");
  try {
    const r = await api("/api/viral/scrape-url", { method: "POST", body: { url } });
    if (r.ok) {
      $("#scrape-url").value = "";
      toast("scraped", "success");
      loadViral();
    } else {
      toast("couldn't scrape, try manual paste", "error");
    }
  } catch (e) { toast(e.message, "error"); }
}

async function scrapeKeyword() {
  const query = $("#scrape-keyword").value.trim();
  if (!query) return toast("type a keyword first", "error");
  toast("queued, scraping in background…");
  try {
    await api("/api/viral/scrape-keyword", { method: "POST", body: { query, limit: 15 } });
    $("#scrape-keyword").value = "";
    setTimeout(loadViral, 8000);
  } catch (e) { toast(e.message, "error"); }
}

// ── MANUAL MODAL ─────────────────────────────────────────────
function openManualModal() { $("#manual-modal").classList.remove("hidden"); }
function closeManualModal() { $("#manual-modal").classList.add("hidden"); }

async function submitManual() {
  const text = $("#m-text").value.trim();
  if (!text) return toast("paste post text", "error");
  try {
    await api("/api/viral/add", { method: "POST", body: {
      text,
      author: $("#m-author").value.trim(),
      source_url: $("#m-url").value.trim(),
      views: $("#m-views").value || 0,
      likes: $("#m-likes").value || 0,
      replies: $("#m-replies").value || 0,
      reposts: $("#m-reposts").value || 0,
    }});
    ["m-text","m-author","m-url","m-views","m-likes","m-replies","m-reposts"].forEach(id => $("#"+id).value = "");
    closeManualModal();
    toast("added", "success");
    loadViral();
  } catch (e) { toast(e.message, "error"); }
}

// ── GENERATE ─────────────────────────────────────────────────
let inspiredViralId = null;

async function generateFromViral(viralId) {
  inspiredViralId = viralId;
  openTab("generate");
  toast(`will use viral post #${viralId} as a template`, "success");
  generateBatch();
}

// ── POLISH A DRAFT ───────────────────────────────────────────
async function refineDraft(variants) {
  const draft = $("#refine-draft").value.trim();
  if (!draft) return toast("paste a draft first", "error");
  const format = $("#refine-format").value || null;
  const instructions = $("#refine-instructions").value.trim();
  const status = $("#refine-status");
  status.textContent = `polishing ${variants} variant${variants > 1 ? "s" : ""}…`;
  try {
    const r = await api("/api/refine", {
      method: "POST",
      body: { draft, format, instructions, variants },
    });
    if (r.ok && r.posts?.length) {
      const html = `<div style="margin-top: 12px;">
        <div class="muted" style="margin-bottom: 8px;">✨ <strong>${r.posts.length}</strong> variant${r.posts.length > 1 ? "s" : ""} of your draft — pick the best, give feedback on the rest:</div>
      </div>` + r.posts.map(p => renderGeneratedCard({...p, format: `polished·${p.format}`})).join("");
      $("#generated-list").insertAdjacentHTML("afterbegin", html);
      status.textContent = `✅ ${r.posts.length} variant${r.posts.length > 1 ? "s" : ""} added below`;
      toast(`polished ${r.posts.length} variant(s)`, "success");
    } else {
      status.textContent = "❌ " + (r.error || "no variants generated");
    }
  } catch (e) {
    status.textContent = "❌ " + e.message;
    toast(e.message, "error");
  }
}

// ── AUTONOMOUS BOT WORKFLOW ──────────────────────────────────────

async function startBot() {
  try {
    await api("/api/bot/start", { method: "POST" });
    toast("Bot woken up", "success");
    pollBotStatus(); // start polling immediately
  } catch (e) {
    toast(e.message, "error");
  }
}

async function submitBotFeedback() {
  const input = $("#bot-feedback-input");
  const btn = $("#bot-feedback-btn");
  const text = input.value.trim();
  if (!text) return;
  
  input.disabled = true;
  btn.disabled = true;
  
  try {
    await api("/api/bot/feedback", { method: "POST", body: { feedback_text: text } });
    input.value = "";
    toast("Feedback sent to bot. It is thinking...", "success");
    pollBotStatus();
  } catch (e) {
    toast(e.message, "error");
    input.disabled = false;
    btn.disabled = false;
  }
}

let botPollTimer = null;

async function pollBotStatus() {
  try {
    const r = await api("/api/bot/status");
    const badge = $("#bot-status-badge");
    const msg = $("#bot-status-msg");
    const err = $("#bot-error-msg");
    const input = $("#bot-feedback-input");
    const btn = $("#bot-feedback-btn");
    
    badge.textContent = r.state;
    msg.textContent = r.status_message;
    err.textContent = r.last_error ? `Error: ${r.last_error}` : "";

    renderStageLine(r.state);
    renderBotMetrics(r.metrics);

    // Update colors based on state
    if (r.state === "SLEEPING") badge.className = "badge muted";
    else if (r.state === "READY") badge.className = "badge success";
    else badge.className = "badge warn";
    
    // Manage input field state
    if (r.state === "READY") {
      input.disabled = false;
      btn.disabled = false;
      input.placeholder = "Give feedback to refine the posts...";
    } else {
      input.disabled = true;
      btn.disabled = true;
      input.placeholder = `Bot is ${r.state.toLowerCase()}...`;
    }
    
    // Render posts or skeletons
    const list = $("#generated-list");
    if (r.state === "THINKING" || r.state === "RESEARCHING") {
      list.innerHTML = `<div class="card muted text-center">Bot is busy... Generating 5 slots...<br><br>
        <div style="display: flex; gap: 10px; margin-top: 10px; opacity: 0.5;">
          <div style="flex: 1; height: 100px; background: var(--border); border-radius: 4px;"></div>
          <div style="flex: 1; height: 100px; background: var(--border); border-radius: 4px;"></div>
          <div style="flex: 1; height: 100px; background: var(--border); border-radius: 4px;"></div>
          <div style="flex: 1; height: 100px; background: var(--border); border-radius: 4px;"></div>
          <div style="flex: 1; height: 100px; background: var(--border); border-radius: 4px;"></div>
        </div>
      </div>`;
    } else if (r.posts && r.posts.length > 0) {
      list.innerHTML = r.posts.map(renderGeneratedCard).join("");
    } else if (r.state === "SLEEPING" && (!r.posts || r.posts.length === 0)) {
      list.innerHTML = `<div class="card muted text-center">No posts generated yet. Wake up the bot.</div>`;
    }
    
  } catch (e) {
    console.error("Bot poll error:", e);
  }
}

// Start polling if we are on the page
setInterval(() => {
  if (document.getElementById("tab-generate").classList.contains("active")) {
    pollBotStatus();
  }
}, 3000);

// ── Bot stage line + metrics + source rendering ──────────────
function renderStageLine(state) {
  const order = ["SLEEPING", "RESEARCHING", "THINKING", "READY"];
  const idx = order.indexOf(state);
  $$("#bot-stageline .stage").forEach(el => {
    const i = order.indexOf(el.dataset.stage);
    el.classList.remove("active", "done");
    if (i < idx) el.classList.add("done");
    else if (i === idx) el.classList.add("active");
  });
}

function renderBotMetrics(m) {
  const el = $("#bot-metrics");
  if (!el) return;
  if (!m || !Object.keys(m).length) { el.innerHTML = ""; return; }
  const items = [
    ["feed_fetched", "feed posts"], ["feed_new", "new"], ["analyzed", "analyzed"],
    ["viral_total", "in pool"], ["selling", "sell"], ["kb_insights", "KB insights"],
    ["voice_rules", "voice rules"], ["my_posts", "our posts"],
  ];
  el.innerHTML = items
    .filter(([k]) => m[k] != null)
    .map(([k, lbl]) => `<div class="metric"><div class="m-val">${fmt(m[k])}</div><div class="m-lbl">${lbl}</div></div>`)
    .join("");
}

// Real scraped posts the generation drew on — clickable links + exact stats.
function renderSources(sources, max = 5) {
  if (!Array.isArray(sources) || !sources.length) return "";
  const rows = sources.slice(0, max).map(s => {
    const handle = escapeHtml(s.handle || "?");
    const label = s.url
      ? `<a href="${escapeHtml(s.url)}" target="_blank" rel="noopener">@${handle}</a>`
      : `@${handle}`;
    const stat = `<span class="src-stat">${fmt(s.likes)}👍 ${fmt(s.replies)}💬 ${fmt(s.reposts)}🔁${s.virality != null ? " · vir " + s.virality : ""}</span>`;
    const prev = s.text_preview ? `<br><span class="src-stat">“${escapeHtml(s.text_preview)}”</span>` : "";
    return `<li class="src-item">${label} ${stat}${prev}</li>`;
  }).join("");
  return `<ul class="src-list">${rows}</ul>`;
}

function renderStatsChips(stats) {
  if (!stats || typeof stats !== "object") return "";
  const items = [
    ["feed_analyzed", "posts scanned"], ["selling", "that sell"],
    ["kb_insights", "KB insights"], ["voice_rules", "voice rules"], ["my_posts", "our posts"],
  ];
  return `<div class="bot-metrics" style="margin-top:8px;">` + items
    .filter(([k]) => stats[k] != null)
    .map(([k, lbl]) => `<div class="metric"><div class="m-val">${fmt(stats[k])}</div><div class="m-lbl">${lbl}</div></div>`)
    .join("") + `</div>`;
}

function renderGeneratedCard(p) {
  let expHtml = "";
  let expObj = p.explanation;
  if (typeof expObj === "string") {
    try { expObj = JSON.parse(expObj); } catch(e) {}
  }

  if (typeof expObj === "object" && expObj !== null) {
    const nSrc = Array.isArray(expObj.sources) ? expObj.sources.length : 0;
    const st = expObj.stats || {};
    const grounding = nSrc
      ? `<div class="post-analysis-row src-stat">📊 grounded in ${nSrc} scraped posts · ${fmt(st.feed_analyzed || 0)} in pool · ${fmt(st.voice_rules || 0)} voice rules</div>`
      : "";
    expHtml = `
      <div class="post-analysis" style="margin-top: 10px;">
        <div class="post-analysis-row"><strong>🔄 Similar:</strong> ${escapeHtml(expObj.similar_posts || "N/A")}</div>
        ${grounding}
        ${renderSources(expObj.sources, 2)}
        <div class="post-analysis-row src-stat" style="margin-top:6px;">⛶ Expand for the full breakdown (research, format comparison, KB, our experience)</div>
      </div>
    `;
  } else if (expObj) {
    expHtml = `<div class="post-analysis" style="margin-top: 10px;"><div class="post-analysis-row"><strong>💡 why this works:</strong> ${escapeHtml(String(expObj))}</div></div>`;
  }

  // Store the full object stringified in a data attribute so the modal can read it
  const rawData = encodeURIComponent(JSON.stringify(p));

  return `
    <div class="post-card" id="my-post-${p.id}" data-raw="${rawData}">
      <div class="post-meta">
        <span class="post-meta-item format">${escapeHtml(p.format)}</span>
        <span class="post-meta-item">#${p.id}</span>
        ${p.is_top_pick ? `<span class="post-meta-item selling" style="background: var(--accent); color: #fff;">🔥 AI TOP PICK</span>` : ''}
      </div>
      <div class="post-body">${escapeHtml(p.content)}</div>
      ${expHtml}
      ${p.top_pick_explanation ? `<div class="post-analysis" style="margin-top: 6px; border-left-color: var(--accent);"><div class="post-analysis-row"><strong>🏆 top pick:</strong> ${escapeHtml(p.top_pick_explanation)}</div></div>` : ''}
      <div class="post-actions">
        <button class="btn" onclick="copyPost(${p.id}, this)">📋 copy</button>
        <button class="btn-ghost" onclick="openScheduleModal(${p.id})">🗓️ schedule</button>
        <button class="btn-ghost" onclick="openExpandModal(${p.id})">⛶ Expand</button>
        <button class="btn-ghost" onclick="quickFeedback(${p.id}, 'good')">👍 nail it</button>
        <button class="btn-ghost" onclick="openFeedbackModal(${p.id})">👎 fix this</button>
        <button class="btn-ghost" onclick="openStatsModal(${p.id})">📊 stats</button>
      </div>
    </div>
  `;
}

function copyPost(id, btn) {
  const card = $(`#my-post-${id} .post-body`);
  const text = card.textContent;
  navigator.clipboard.writeText(text).then(() => {
    const orig = btn.textContent;
    btn.textContent = "✓ copied";
    setTimeout(() => btn.textContent = orig, 1500);
  });
}

// ── MY POSTS ─────────────────────────────────────────────────
async function loadMyPosts() {
  try {
    const only = $("#only-posted").checked ? "?only_posted=1" : "";
    const posts = await api(`/api/my-posts${only}`);
    const list = $("#my-list");
    if (!posts.length) {
      list.innerHTML = `<div class="card muted">No posts yet. Generate some on the Generate tab.</div>`;
      return;
    }
    list.innerHTML = posts.map(renderMyPostCard).join("");
  } catch (e) { toast(e.message, "error"); }
}

function renderMyPostCard(p) {
  const hasStats = p.posted;
  return `
    <div class="post-card" id="my-post-${p.id}">
      <div class="post-meta">
        <span class="post-meta-item format">${escapeHtml(p.format || "?")}</span>
        <span class="post-meta-item">#${p.id}</span>
        ${hasStats ? `<span class="post-meta-item score">score ${p.score?.toFixed(0) || 0}</span>` : '<span class="post-meta-item">draft</span>'}
      </div>
      <div class="post-body">${escapeHtml(p.content)}</div>
      ${p.explanation ? `<div class="post-analysis" style="margin-top: 10px;"><div class="post-analysis-row"><strong>💡 why this works:</strong> ${escapeHtml(p.explanation)}</div></div>` : ''}
      ${hasStats ? `
        <div class="post-metrics">
          <span class="post-metric">👁 <strong>${fmt(p.views)}</strong></span>
          <span class="post-metric">❤️ <strong>${fmt(p.likes)}</strong></span>
          <span class="post-metric">💬 <strong>${fmt(p.replies)}</strong></span>
          <span class="post-metric">🔁 <strong>${fmt(p.reposts)}</strong></span>
          <span class="post-metric">🔗 <strong>${fmt(p.clicks)}</strong></span>
          <span class="post-metric">✅ <strong>${fmt(p.signups)}</strong></span>
        </div>
      ` : ''}
      <div class="post-actions">
        <button class="btn" onclick="copyPost(${p.id}, this)">📋 copy</button>
        ${!p.posted ? `<button class="btn-ghost" onclick="openScheduleModal(${p.id})">🗓️ schedule</button>` : ''}
        <button class="btn-ghost" onclick="openStatsModal(${p.id})">📊 ${hasStats ? "update" : "submit"} stats</button>
        ${hasStats ? `<button class="btn-ghost" onclick="learnFromPost(${p.id})">🧠 extract insights</button>` : ''}
      </div>
    </div>
  `;
}

// ── SYNC MY ENTIRE PROFILE (one click) ──────────────────────
async function syncProfile() {
  const status = $("#sync-status");
  status.innerHTML = `🔄 scraping <strong>@${CFG.handle}</strong> profile, finding posts...`;
  try {
    const r = await api("/api/account/sync", { method: "POST", body: { handle: CFG.handle, limit: 20 } });
    if (r.ok) {
      const errs = r.errors?.length ? ` · ${r.errors.length} failed` : "";
      status.innerHTML = `✅ imported <strong>${r.imported}</strong> of ${r.found_codes} posts${errs}`;
      toast(`synced ${r.imported} posts`, "success");
      loadMyPosts();
      loadDashboard();
    } else {
      status.innerHTML = `❌ ${r.error || "sync failed"}`;
      toast(r.error, "error");
    }
  } catch (e) {
    status.innerHTML = `❌ ${e.message}`;
    toast(e.message, "error");
  }
}

function toggleManualImport() {
  const el = $("#manual-import");
  el.style.display = el.style.display === "none" ? "block" : "none";
}

// ── IMPORT MY POSTS ──────────────────────────────────────────
async function importMyOne() {
  const raw = $("#import-urls").value.trim();
  const url = raw.split("\n")[0].trim();
  if (!url) return toast("paste at least one URL", "error");
  $("#import-status").textContent = "scraping…";
  try {
    const r = await api("/api/my-posts/import-url", { method: "POST", body: { url } });
    if (r.ok) {
      $("#import-status").textContent = `imported · ${fmt(r.views)} views · ${fmt(r.likes)} likes · ${fmt(r.replies)} replies`;
      toast("imported", "success");
      $("#import-urls").value = $("#import-urls").value.split("\n").slice(1).join("\n");
      loadMyPosts();
    } else {
      $("#import-status").textContent = "failed: " + r.error;
      toast(r.error, "error");
    }
  } catch (e) {
    $("#import-status").textContent = "failed: " + e.message;
    toast(e.message, "error");
  }
}

async function importMyBulk() {
  const raw = $("#import-urls").value.trim();
  if (!raw) return toast("paste at least one URL", "error");
  const urls = raw.split("\n").map(s => s.trim()).filter(Boolean);
  $("#import-status").textContent = `queued ${urls.length} URLs, scraping in background…`;
  try {
    const r = await api("/api/my-posts/import-bulk", { method: "POST", body: { urls } });
    if (r.ok) {
      toast(`queued ${r.queued} URLs`, "success");
      // Poll my-posts list every 4s for 30s to show progress
      let polls = 0;
      const interval = setInterval(() => {
        loadMyPosts();
        polls++;
        if (polls >= 8) {
          clearInterval(interval);
          $("#import-status").textContent = "done. check the list below.";
        }
      }, 4000);
    } else {
      $("#import-status").textContent = "failed: " + r.error;
      toast(r.error, "error");
    }
  } catch (e) {
    $("#import-status").textContent = "failed: " + e.message;
    toast(e.message, "error");
  }
}

// ── FEEDBACK ON GENERATED POSTS ──────────────────────────────
let feedbackPid = null;

async function quickFeedback(pid, sentiment) {
  try {
    const r = await api(`/api/my-posts/${pid}/feedback`, {
      method: "POST",
      body: { sentiment, feedback_text: sentiment === "good" ? "loved it" : "" },
    });
    toast(sentiment === "good" ? "👍 noted — model will write more like this" : "noted", "success");
  } catch (e) { toast(e.message, "error"); }
}

function openFeedbackModal(pid) {
  feedbackPid = pid;
  $("#fb-pid").textContent = pid;
  $("#fb-text").value = "";
  $("#feedback-modal").classList.remove("hidden");
  setTimeout(() => $("#fb-text").focus(), 50);
}

function closeFeedbackModal() {
  feedbackPid = null;
  $("#feedback-modal").classList.add("hidden");
}

async function submitFeedbackOnly() {
  if (!feedbackPid) return;
  const text = $("#fb-text").value.trim();
  if (!text) return toast("type what's wrong with it", "error");
  try {
    const r = await api(`/api/my-posts/${feedbackPid}/feedback`, {
      method: "POST",
      body: { sentiment: "bad", feedback_text: text },
    });
    const extra = r.rules_added ? ` · ${r.rules_added} voice rule(s) learned` : "";
    toast(`feedback saved${extra}`, "success");
    closeFeedbackModal();
  } catch (e) { toast(e.message, "error"); }
}

async function submitFeedbackAndRegenerate() {
  if (!feedbackPid) return;
  const text = $("#fb-text").value.trim();
  if (!text) return toast("type what's wrong with it", "error");
  const pid = feedbackPid;
  closeFeedbackModal();
  toast("regenerating with your feedback…");
  try {
    const r = await api(`/api/my-posts/${pid}/regenerate`, {
      method: "POST",
      body: { feedback_text: text },
    });
    if (r.ok) {
      // Insert the new post above the old one in the generated list
      const card = renderGeneratedCard({
        id: r.new_id,
        format: r.format,
        content: r.content,
      });
      const oldCard = $(`#my-post-${pid}`);
      if (oldCard && oldCard.parentNode) {
        oldCard.insertAdjacentHTML("beforebegin", card);
        oldCard.style.opacity = "0.4";
      } else {
        $("#generated-list").insertAdjacentHTML("afterbegin", card);
      }
      toast("✨ new version above", "success");
    } else {
      toast(r.error || "regen failed", "error");
    }
  } catch (e) { toast(e.message, "error"); }
}

// ── VOICE PROFILE ────────────────────────────────────────────
async function loadVoice() {
  try {
    const rules = await api("/api/voice");
    const list = $("#voice-list");
    if (!rules.length) {
      list.innerHTML = `<div class="muted">No voice rules yet. Hit the "Re-learn" button to analyze your @${CFG.handle} posts, or use 👎 on generated posts to teach the model.</div>`;
      return;
    }
    list.innerHTML = rules.map(r => `
      <div class="insight-item">
        <div class="insight-text">${escapeHtml(r.rule)}</div>
        <div class="insight-conf">${(r.confidence * 100).toFixed(0)}% · ${escapeHtml(r.source || '')}</div>
        <button class="btn-ghost" style="padding: 2px 8px;" onclick="deleteVoiceRule(${r.id})">×</button>
      </div>
    `).join("");
  } catch (e) { toast(e.message, "error"); }
}

async function learnVoice() {
  toast("analyzing your posts + feedback…");
  try {
    const r = await api("/api/voice/learn", { method: "POST" });
    const fromPosts = r.from_posts?.rules_added || 0;
    const fromFb = r.from_feedback?.rules_added || 0;
    toast(`learned ${fromPosts + fromFb} new rule(s) · ${r.current_rules} total`, "success");
    loadVoice();
  } catch (e) { toast(e.message, "error"); }
}

async function addVoiceRule() {
  const rule = $("#new-voice-rule").value.trim();
  if (!rule) return toast("type a rule", "error");
  try {
    await api("/api/voice/add", { method: "POST", body: { rule } });
    $("#new-voice-rule").value = "";
    loadVoice();
    toast("rule added", "success");
  } catch (e) { toast(e.message, "error"); }
}

async function deleteVoiceRule(id) {
  if (!confirm("Remove this rule?")) return;
  try {
    await api(`/api/voice/${id}`, { method: "DELETE" });
    loadVoice();
  } catch (e) { toast(e.message, "error"); }
}

// ── STATS MODAL ──────────────────────────────────────────────
let currentStatsPid = null;

function openStatsModal(pid) {
  currentStatsPid = pid;
  $("#s-pid").textContent = pid;
  ["s-views","s-likes","s-replies","s-reposts","s-clicks","s-signups","s-notes"].forEach(id => $("#"+id).value = "");
  $("#stats-modal").classList.remove("hidden");
}
function closeStatsModal() {
  currentStatsPid = null;
  $("#stats-modal").classList.add("hidden");
}

async function submitStats() {
  if (!currentStatsPid) return;
  try {
    const r = await api(`/api/my-posts/${currentStatsPid}/stats`, {
      method: "POST",
      body: {
        views: $("#s-views").value || 0,
        likes: $("#s-likes").value || 0,
        replies: $("#s-replies").value || 0,
        reposts: $("#s-reposts").value || 0,
        clicks: $("#s-clicks").value || 0,
        signups: $("#s-signups").value || 0,
        notes: $("#s-notes").value || null,
      },
    });
    toast(`saved · score ${r.score.toFixed(0)}`, "success");
    closeStatsModal();
    // Auto-extract insights
    api(`/api/my-posts/${currentStatsPid || 'x'}/learn`, { method: "POST" }).catch(()=>{});
    loadMyPosts();
  } catch (e) { toast(e.message, "error"); }
}

async function learnFromPost(pid) {
  toast("extracting insights…");
  try {
    const r = await api(`/api/my-posts/${pid}/learn`, { method: "POST" });
    toast(`${r.insights_saved} insight(s) saved`, "success");
  } catch (e) { toast(e.message, "error"); }
}

// ── INSIGHTS ─────────────────────────────────────────────────
async function loadInsights() {
  try {
    const ins = await api("/api/insights");
    if (!ins.length) {
      $("#insights-list").innerHTML = `<div class="muted">No insights yet. Submit stats on your posts and click "extract insights" to populate.</div>`;
      return;
    }
    $("#insights-list").innerHTML = ins.map(i => `
      <div class="insight-item">
        <div class="insight-text">${escapeHtml(i.insight)}</div>
        <div class="insight-conf">${(i.confidence * 100).toFixed(0)}%</div>
      </div>
    `).join("");
  } catch (e) { toast(e.message, "error"); }
}

// ── ACCOUNT REFRESH ─────────────────────────────────────────
async function refreshAccount() {
  toast(`refreshing @${CFG.handle}…`);
  try {
    const r = await api(`/api/account/refresh?handle=${encodeURIComponent(CFG.handle)}`);
    if (r.ok) toast(`${r.followers} followers · ${r.post_count} posts`, "success");
    else toast(r.error || "refresh failed", "error");
    loadDashboard();
  } catch (e) { toast(e.message, "error"); }
}

// ── BOOT ─────────────────────────────────────────────────────
// Land on the Generate tab — that's the thing people open this for.
loadConfig().then(() => openTab("generate"));

// ── Expand Fullscreen Modal ───────────────────────────────────
function openExpandModal(id) {
  const el = document.getElementById(`my-post-${id}`);
  if (!el) return;
  const rawData = el.getAttribute("data-raw");
  if (!rawData) return;
  
  const p = JSON.parse(decodeURIComponent(rawData));
  
  document.getElementById("expand-post-content").textContent = p.content;
  
  let expObj = p.explanation;
  if (typeof expObj === "string") {
    try { expObj = JSON.parse(expObj); } catch(e) {}
  }
  
  let expHtml = "";
  if (typeof expObj === "object" && expObj !== null) {
    // Real numbers first (the "больше цифр" the research is grounded in)
    if (expObj.stats) expHtml += renderStatsChips(expObj.stats);

    const point = (ico, title, txt) =>
      txt ? `<div class="exp-point"><b>${ico} ${title}</b>${escapeHtml(txt)}</div>` : "";
    expHtml += point("🔄", "Похожие посты", expObj.similar_posts);

    // Real clickable source posts the analysis references
    if (Array.isArray(expObj.sources) && expObj.sources.length) {
      expHtml += `<div class="exp-point"><b>🔗 Посты-источники (${expObj.sources.length})</b>${renderSources(expObj.sources, 8)}</div>`;
    }

    expHtml += point("🔬", "Данные из Feed-парсера", expObj.deep_research_insights);
    expHtml += point("🆚", "Сравнение форматов в ленте", expObj.format_comparison);
    expHtml += point("🧠", "Как говорят эксперты", expObj.expert_opinion);
    expHtml += point("📚", "База знаний", expObj.knowledge_base);
    expHtml += point("📈", "Наш опыт", expObj.our_experience);
  } else if (expObj) {
    expHtml = escapeHtml(String(expObj));
  }

  if (p.top_pick_explanation) {
    expHtml += `<div style="margin-top: 20px; padding: 12px; background: rgba(0,200,150,0.1); border-left: 4px solid var(--accent); border-radius: 4px;">
      <strong>🏆 Why Top Pick:</strong> ${escapeHtml(p.top_pick_explanation)}
    </div>`;
  }
  
  document.getElementById("expand-explanation").innerHTML = expHtml;
  document.getElementById("expand-modal").classList.remove("hidden");
}

function closeExpandModal() {
  document.getElementById("expand-modal").classList.add("hidden");
}

let scheduleTargetPostId = null;

function openScheduleModal(pid) {
  scheduleTargetPostId = pid;
  document.getElementById("sch-pid").innerText = pid;
  document.getElementById("sch-time").value = "";
  document.getElementById("schedule-modal").classList.remove("hidden");
}

function closeScheduleModal() {
  scheduleTargetPostId = null;
  document.getElementById("schedule-modal").classList.add("hidden");
}

async function submitSchedule() {
  if (!scheduleTargetPostId) return;
  const timeVal = document.getElementById("sch-time").value;
  if (!timeVal) return alert("Please select a time");

  // convert to UTC ISO string
  const d = new Date(timeVal);
  const scheduledAt = d.toISOString();

  try {
    const res = await fetch(`/api/my-posts/${scheduleTargetPostId}/schedule`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ scheduled_at: scheduledAt })
    });
    const data = await res.json();
    if (data.ok) {
      showToast("Post scheduled successfully!");
      closeScheduleModal();
      fetchMyPosts(); // refresh
    } else {
      alert("Error scheduling: " + (data.error || "Unknown"));
    }
  } catch(e) {
    alert("Error: " + e);
  }
}
