/**
 * Yapım ilerlemesi
 * ----------------
 * Son gönderilen gereksinimin yapımını canlı gösterir:
 * - İlerleme çubuğu: her adım bir parça (bekliyor / çalışıyor / bitti / başarısız)
 * - Akış: database → backend → frontend + testing → integration (S3-07 / S4-02 bağımlılık sırası)
 * - Üretilen dosyalar: ajanların TASK_RESULT ile gönderdiği kod, renklendirilmiş
 *
 * Veri: GET /api/progress (adımlar) ve GET /api/output/<task_id> (dosya içerikleri).
 */

const PROGRESS_POLL_RUNNING_MS = 1500;
const PROGRESS_POLL_IDLE_MS = 5000;

const STEP_STYLE = {
    database: { icon: "database", color: "text-emerald-400" },
    backend: { icon: "server", color: "text-cyan-400" },
    frontend: { icon: "layout", color: "text-blue-400" },
    testing: { icon: "test-tubes", color: "text-amber-400" },
    integration: { icon: "git-merge", color: "text-rose-400" },
};

const STATUS_VIEW = {
    pending: { text: "Bekliyor", pill: "bg-surface-600/70 text-gray-400", seg: "bg-surface-600", box: "border-surface-600/60" },
    in_progress: { text: "Çalışıyor", pill: "bg-blue-500/15 text-blue-400", seg: "seg-running", box: "border-blue-500/40 step-running" },
    done: { text: "Tamamlandı", pill: "bg-emerald-500/15 text-emerald-400", seg: "bg-emerald-500", box: "border-emerald-500/30" },
    failed: { text: "Başarısız", pill: "bg-rose-500/15 text-rose-400", seg: "bg-rose-500", box: "border-rose-500/35" },
};

const BUILD_STATE = {
    running: { text: "Yapılıyor", cls: "bg-blue-500/15 text-blue-400" },
    done: { text: "Tamamlandı", cls: "bg-emerald-500/15 text-emerald-400" },
    partial: { text: "Kısmen başarısız", cls: "bg-amber-500/15 text-amber-400" },
    failed: { text: "Başarısız", cls: "bg-rose-500/15 text-rose-400" },
};

const progressState = {
    data: null,
    fetchedAt: 0,
    requirementId: null,
    selected: null,        // {taskId, path}
    userPicked: false,     // kullanıcı dosya seçtiyse otomatik seçim yapma
    outputs: {},           // task_id -> /api/output cevabı (bitmiş görevler değişmez)
    renderedKey: "",
    timer: null,
};

function formatDuration(sec) {
    if (sec == null || isNaN(sec)) return "—";
    sec = Math.max(0, Math.floor(sec));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = String(sec % 60).padStart(2, "0");
    return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

function liveSeconds(base) {
    if (base == null) return null;
    return base + (Date.now() - progressState.fetchedAt) / 1000;
}

async function refreshProgress(force = false) {
    let data;
    try {
        const res = await fetch(`${API_BASE_URL}/progress`, { headers: { Accept: "application/json" } });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        data = await res.json();
    } catch (e) {
        scheduleProgress(PROGRESS_POLL_IDLE_MS);
        return;
    }
    progressState.data = data;
    progressState.fetchedAt = Date.now();
    renderProgress(force);
    if (window.renderBuildActions && data.requirement) renderBuildActions(data);
    scheduleProgress(data.requirement && !data.finished ? PROGRESS_POLL_RUNNING_MS : PROGRESS_POLL_IDLE_MS);
}

function scheduleProgress(ms) {
    clearTimeout(progressState.timer);
    progressState.timer = setTimeout(refreshProgress, ms);
}

function renderProgress(force) {
    const card = document.getElementById("build-card");
    const p = progressState.data;
    if (!card) return;
    if (!p || !p.requirement) {
        card.classList.add("hidden");
        progressState.requirementId = null;
        return;
    }
    card.classList.remove("hidden");

    if (progressState.requirementId !== p.requirement.id) {  // yeni gereksinim
        progressState.requirementId = p.requirement.id;
        progressState.selected = null;
        progressState.userPicked = false;
        progressState.outputs = {};
        progressState.renderedKey = "";
    }

    // Değişmeyen kısımları her yoklamada yeniden çizme (seçim, kaydırma bozulmasın)
    const key = JSON.stringify([p.steps.map((s) => [s.task_id, s.status, s.agent, s.reassigned_from, s.reassigned_to, s.summary, s.error, s.files.length, s.attempts, s.details, s.review]), p.conflicts || [], p.plan || null]);
    if (!force && key === progressState.renderedKey) {
        tickProgress();
        return;
    }
    progressState.renderedKey = key;

    const st = BUILD_STATE[p.state] || BUILD_STATE.running;
    const badge = document.getElementById("build-state");
    badge.textContent = st.text;
    badge.className = `text-[11px] font-medium px-2 py-0.5 rounded-full ${st.cls}`;
    const req = document.getElementById("build-requirement");
    req.textContent = p.requirement.text;
    req.title = p.requirement.text;
    document.getElementById("build-count").innerHTML =
        `<span class="text-gray-200">${p.done}/${p.total}</span> adım tamam` +
        (p.failed ? ` · <span class="text-rose-400">${p.failed} başarısız</span>` : "");

    renderBar(p);
    renderPipeline(p);
    let conflicts = document.getElementById("build-conflicts");
    if (!conflicts) {
        conflicts = document.createElement("section");
        conflicts.id = "build-conflicts";
        conflicts.className = "mt-3 text-sm";
        card.appendChild(conflicts);
    }
    conflicts.innerHTML = (p.conflicts || []).length ? '<h3 class="font-semibold mb-2">Conflict resolution (S4-07)</h3>' + p.conflicts.map(c => `<p class="mb-1"><strong>${escapeHtml(c.status)}</strong> · ${escapeHtml(c.category)} · ${escapeHtml(c.problem)} <span class="text-gray-400">(${escapeHtml(c.history.join(" → "))})</span></p>`).join("") : "";
    renderFiles(p);
    tickProgress();
    renderIcons();
}

function renderBar(p) {
    const bar = document.getElementById("build-bar");
    bar.setAttribute("aria-valuenow", String(p.percent));
    bar.setAttribute("aria-label", `Yapım ilerlemesi %${p.percent}`);
    bar.innerHTML = p.steps.map((s) => {
        const v = STATUS_VIEW[s.status] || STATUS_VIEW.pending;
        return `<div class="flex-1 rounded-full ${v.seg} transition-colors duration-500" title="${escapeHtml(s.label)}: ${v.text}"></div>`;
    }).join("");
}

function nowText(p) {
    const running = p.steps.filter((s) => s.status === "in_progress");
    if (running.length) {
        return running.map((s) =>
            `<span class="text-blue-400 font-medium">${escapeHtml(s.label)}</span> · ` +
            `<span class="font-mono">${escapeHtml(s.agent || "?")}</span>` +
            (s.model ? ` (${escapeHtml(s.model)})` : "") +
            ` çalışıyor <span class="font-mono tabular-nums" data-live="${escapeHtml(s.task_id)}">${formatDuration(liveSeconds(s.elapsed_seconds))}</span>`
        ).join(" &nbsp;·&nbsp; ");
    }
    if (!p.finished) return "Sıradaki görev ajanına gönderiliyor…";
    if (p.state === "done") return `Bütün adımlar tamamlandı · toplam ${formatDuration(p.elapsed_seconds)}`;
    const firstFail = p.steps.find((s) => s.status === "failed");
    return firstFail
        ? `<span class="text-rose-400">${escapeHtml(firstFail.label)} başarısız:</span> ${escapeHtml(shortError(firstFail.error))}`
        : "";
}

function shortError(text) {
    const t = String(text || "Sebep bildirilmedi");
    return t.length > 160 ? t.slice(0, 157) + "…" : t;
}

function testingDetail(s) {
    const d = s.details || {};
    if (d.tests_run == null) return "";
    const failed = d.failed || 0;
    const names = Array.isArray(d.failing_tests) ? d.failing_tests : [];
    const color = failed ? "text-amber-400" : "text-emerald-400";
    const skip = d.skipped ? ` <span class="text-gray-500">(${d.skipped} atlandı)</span>` : "";
    const list = names.length
        ? `<ul class="mt-1 space-y-0.5 text-[11px] font-mono text-rose-400/90">${names
            .map((n) => `<li class="truncate" title="${escapeHtml(n)}">✗ ${escapeHtml(n)}</li>`)
            .join("")}</ul>`
        : "";
    return `<div class="mt-2"><p class="text-[11px] font-medium ${color}">${d.passed ?? 0}/${d.tests_run} test geçti <span class="text-gray-500 font-normal">(${d.passed ?? 0}/${d.tests_run} tests passed)</span>${skip}</p>${list}</div>`;
}

async function rerunTests(taskId, btn) {
    const oldHtml = btn ? btn.innerHTML : "";
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = `<i data-lucide="loader" class="w-3 h-3 animate-spin"></i>Çalıştırılıyor…`;
        renderIcons();
    }
    try {
        const res = await fetch(`${API_BASE_URL}/tests/rerun`, {
            method: "POST",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ task_id: taskId }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
        delete progressState.outputs[taskId];
        await refreshProgress(true);
        if (window.pollEvents) pollEvents();
    } catch (e) {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = oldHtml;
            renderIcons();
        }
        alert(`Testler çalıştırılamadı: ${e.message}`);
    }
}

function stepBox(s) {
    const v = STATUS_VIEW[s.status] || STATUS_VIEW.pending;
    const style = STEP_STYLE[s.category] || { icon: "bot", color: "text-gray-400" };
    const time = s.status === "in_progress"
        ? `<span class="font-mono tabular-nums" data-live="${escapeHtml(s.task_id)}">${formatDuration(liveSeconds(s.elapsed_seconds))}</span>`
        : s.elapsed_seconds != null ? `<span class="font-mono tabular-nums">${formatDuration(s.elapsed_seconds)}</span>` : "";
    let detail = "";
    const testReport = s.category === "testing" ? testingDetail(s) : "";
    if (s.status === "pending" && s.waiting_for.length) {
        detail = `<p class="text-[11px] text-gray-500 mt-2">Önce bitmeli: ${escapeHtml(s.waiting_for.join(", "))}</p>`;
    } else if (s.status === "in_progress") {
        const r = s.review;
        const doing = r && r.status === "sent" ? `Kod inceleniyor (tur ${r.round})`
            : r && r.rework_status === "sent" ? "İnceleme yorumlarına göre düzeltiliyor"
            : "Model kodu yazıyor ve kontrol ediliyor";
        detail = `<p class="text-[11px] text-blue-400/90 mt-2 flex items-center gap-1.5"><i data-lucide="loader" class="w-3 h-3 animate-spin"></i>${doing}</p>`;
    } else if (s.status === "failed") {
        detail = `<p class="text-[11px] text-rose-400/90 mt-2 line-clamp-3" title="${escapeHtml(s.error)}">${escapeHtml(shortError(s.error))}</p>${testReport}`;
    } else if (s.status === "done" && testReport) {
        detail = testReport;
    } else if (s.status === "done" && s.summary) {
        detail = `<p class="text-[11px] text-gray-400 mt-2 line-clamp-2" title="${escapeHtml(s.summary)}">${escapeHtml(s.summary)}</p>`;
    }
    const files = s.files.length
        ? `<button onclick="selectBuildFile('${escapeHtml(s.task_id)}', '${escapeHtml(s.files[0].path)}', true)" class="inline-flex items-center gap-1 text-[11px] text-cyan-400 hover:underline">
               <i data-lucide="file-code" class="w-3 h-3"></i>${s.files.length} dosya</button>`
        : "";
    const rerun = s.category === "testing" && s.files.length
        ? `<button onclick="rerunTests('${escapeHtml(s.task_id)}', this)" title="Run tests again (kayıtlı testleri güncel backend koduna karşı LLM'siz çalıştırır)" class="inline-flex items-center gap-1 text-[11px] text-amber-400 hover:underline disabled:opacity-50">
               <i data-lucide="rotate-cw" class="w-3 h-3"></i>Run tests again</button>`
        : "";
    const actions = (files || rerun) ? `<div class="mt-2 flex flex-wrap items-center gap-3">${files}${rerun}</div>` : "";
    const review = reviewLine(s);
    const meta = [s.agent ? `<span class="font-mono">${escapeHtml(s.agent)}</span>` : "", s.attempts > 1 ? `${s.attempts}. denemede` : "", time]
        .filter(Boolean).join(" · ");
    const toAgent = s.agent || s.reassigned_to;
    const reassignedBadge = s.reassigned_from && toAgent
        ? `<p class="text-[11px] text-cyan-400/90 mt-1 flex items-center gap-1"><i data-lucide="arrow-right-left" class="w-3 h-3 shrink-0"></i><span>${escapeHtml(s.reassigned_from)} → ${escapeHtml(toAgent)} aktarıldı</span></p>`
        : "";
    return `
        <div class="rounded-lg border bg-surface-700/40 p-3 transition-all duration-300 ${v.box}">
            <div class="flex items-center justify-between gap-2">
                <span class="inline-flex items-center gap-1.5 text-sm font-semibold ${style.color}">
                    <i data-lucide="${style.icon}" class="w-4 h-4"></i>${escapeHtml(s.label)}</span>
                <span class="text-[10px] font-medium px-2 py-0.5 rounded-full ${v.pill}">${v.text}</span>
            </div>
            <p class="text-xs text-gray-300 mt-1.5 truncate" title="${escapeHtml(s.title)}">${escapeHtml(s.title)}</p>
            <p class="text-[11px] text-gray-500 mt-0.5">${meta || "&nbsp;"}</p>
            ${reassignedBadge}${detail}${review}${actions}
        </div>`;
}

// S4-04: kod incelemesi durumu (adımın altında tek satır)
function reviewLine(s) {
    const r = s.review;
    if (!r) return "";
    const back = r.sent_back ? ` · ${r.sent_back} kez düzeltmeye gönderildi` : "";
    const warn = r.warnings ? ` · ${r.warnings} uyarı` : "";
    const view = {
        sent: ["text-blue-400", "loader", `İnceleniyor (tur ${r.round})`],
        approved: ["text-emerald-400", "shield-check", `İnceleme: onaylandı${warn}${back}`],
        changes_requested: ["text-amber-400", "shield-alert",
            `İnceleme: ${r.serious} ciddi sorun → düzeltmesi için geri gönderildi${back}`],
        accepted_with_issues: ["text-rose-400", "shield-x",
            `İnceleme: ${r.serious} ciddi sorun kaldı (raporda)${back}`],
        skipped: ["text-gray-500", "shield", "İnceleme atlandı: review ajanı çalışmıyor"],
        error: ["text-gray-500", "shield", "İnceleme yapılamadı"],
    }[r.status];
    if (!view) return "";
    const [color, icon, text] = view;
    const title = [r.summary, r.rework_error].filter(Boolean).join(" · ");
    const open = r.report_path
        ? ` onclick="selectBuildFile('${escapeHtml(s.task_id)}', '${escapeHtml(r.report_path)}', true)" role="button"`
        : "";
    return `<p class="text-[11px] ${color} mt-2 flex items-center gap-1.5 ${r.report_path ? "cursor-pointer hover:underline" : ""}"
        title="${escapeHtml(title)}"${open}><i data-lucide="${icon}" class="w-3 h-3 shrink-0 ${r.status === "sent" ? "animate-spin" : ""}"></i>${escapeHtml(text)}</p>`;
}

// Plan kartı: planı kim yaptı. RAIF DGX'te yapıldıysa iş numarası ve süresi; DGX denendi ama
// olmadıysa sebebi (Master yerel modelle planladı).
function planBox(plan) {
    const where = plan.where || "local";
    const head = where === "raif" ? "RAIF DGX" : where === "file" ? "Hazır analiz" : "Yerel model";
    const meta = [
        plan.model ? `<span class="font-mono">${escapeHtml(plan.model)}</span>` : "",
        where === "raif" && plan.job ? `iş ${escapeHtml(String(plan.job))}` : "",
        where === "file" && plan.name ? `<span class="font-mono">${escapeHtml(plan.name)}</span>` : "",
        plan.total_seconds != null ? `<span class="font-mono tabular-nums">${formatDuration(plan.total_seconds)}</span>` : "",
    ].filter(Boolean).join(" · ");
    const what = [
        (plan.tables || []).length ? `${plan.tables.length} tablo: ${plan.tables.join(", ")}` : "",
        (plan.parts || []).length ? `${plan.parts.length} parça` : "",
        plan.endpoints ? `${plan.endpoints} endpoint` : "",
    ].filter(Boolean).join(" · ");
    const dgx = where === "raif"
        ? `<p class="text-[11px] text-purple-400 mt-2 flex items-center gap-1.5"><i data-lucide="cpu" class="w-3 h-3 shrink-0"></i>Analiz üniversitenin DGX Spark'ında${plan.seconds != null ? ` (${Math.round(plan.seconds)} sn)` : ""}</p>`
        : plan.raif_error
            ? `<p class="text-[11px] text-amber-400 mt-2 line-clamp-3" title="${escapeHtml(plan.raif_error)}">DGX kullanılamadı, yerel modelle planlandı: ${escapeHtml(plan.raif_error)}</p>`
            : "";
    return `
        <div class="flex flex-col gap-2"><div class="rounded-lg border bg-surface-700/40 p-3 ${STATUS_VIEW.done.box}">
            <div class="flex items-center justify-between gap-2">
                <span class="inline-flex items-center gap-1.5 text-sm font-semibold text-purple-400">
                    <i data-lucide="crown" class="w-4 h-4"></i>Plan</span>
                <span class="text-[10px] font-medium px-2 py-0.5 rounded-full ${STATUS_VIEW.done.pill}">Tamamlandı</span>
            </div>
            <p class="text-xs text-gray-300 mt-1.5">Master · ${head}</p>
            <p class="text-[11px] text-gray-500 mt-0.5">${meta || "&nbsp;"}</p>
            ${what ? `<p class="text-[11px] text-gray-400 mt-2 line-clamp-3" title="${escapeHtml(what)}">${escapeHtml(what)}</p>` : ""}
            ${dgx}
        </div></div>`;
}

function arrow() {
    return `<div class="flex items-center justify-center text-gray-500 md:px-2" aria-hidden="true">
        <i data-lucide="chevron-right" class="w-4 h-4 hidden md:block"></i>
        <i data-lucide="chevron-down" class="w-4 h-4 md:hidden"></i></div>`;
}

function renderPipeline(p) {
    document.getElementById("build-now").innerHTML = nowText(p);
    const by = {};
    p.steps.forEach((s) => { (by[s.category] = by[s.category] || []).push(s); });
    const col = (cats) => `<div class="flex flex-col gap-2">${cats.flatMap((c) => (by[c] || []).map(stepBox)).join("")}</div>`;
    // database → backend → (frontend + testing) → integration; bilinmeyen kategori
    // gelirse ortadaki sütuna eklenir. Integration adımı yoksa (eski yapım) son ok çizilmez.
    const fixed = ["database", "backend", "integration"];
    const middle = Object.keys(by).filter((c) => !fixed.includes(c));
    let html = (p.plan ? planBox(p.plan) + arrow() : "") + col(["database"]) + arrow() + col(["backend"]) + arrow() + col(middle);
    if (by.integration) html += arrow() + col(["integration"]);
    const el = document.getElementById("build-pipeline");
    // sütun sayısı: (plan) + database + backend + orta + (integration); aralarda oklar
    const cols = 3 + (p.plan ? 1 : 0) + (by.integration ? 1 : 0);
    const GRID = {
        3: "md:grid-cols-[1fr_auto_1fr_auto_1fr]",
        4: "md:grid-cols-[1fr_auto_1fr_auto_1fr_auto_1fr]",
        5: "md:grid-cols-[1fr_auto_1fr_auto_1fr_auto_1fr_auto_1fr]",
    };
    Object.entries(GRID).forEach(([n, cls]) => el.classList.toggle(cls, Number(n) === cols));
    el.innerHTML = html;
}

// ====== ÜRETİLEN DOSYALAR ======
function allFiles(p) {
    return p.steps.flatMap((s) => s.files.map((f) => ({ ...f, step: s })));
}

function renderFiles(p) {
    const files = allFiles(p);
    const list = document.getElementById("build-files");
    document.getElementById("build-files-count").textContent = files.length ? `${files.length} dosya` : "";

    if (!files.length) {
        const mock = p.steps.some((s) => (s.summary || "").startsWith("Sahte LLM"));
        list.innerHTML = "";
        document.getElementById("build-viewer").innerHTML = `
            <div class="rounded-lg border border-dashed border-surface-600 p-6 text-center text-xs text-gray-500">
                ${mock
                    ? "Sahte LLM modunda ajanlar kod üretmez, yalnızca akış denenir. Gerçek çıktılar için Ollama'yı seçin."
                    : p.finished
                        ? "Bu yapımda dosya üretilmedi."
                        : "Ajanlar bitirdikçe ürettikleri dosyalar burada görünecek."}
            </div>`;
        return;
    }

    // Kullanıcı seçmediyse en son biten adımın ilk dosyasını göster
    const sel = progressState.selected;
    const stillThere = sel && files.some((f) => f.step.task_id === sel.taskId && f.path === sel.path);
    if (!stillThere || !progressState.userPicked) {
        const latest = files[files.length - 1];
        const firstOfLatest = files.find((f) => f.step.task_id === latest.step.task_id);
        progressState.selected = { taskId: firstOfLatest.step.task_id, path: firstOfLatest.path };
    }

    list.innerHTML = p.steps.filter((s) => s.files.length).map((s) => {
        const style = STEP_STYLE[s.category] || { icon: "bot", color: "text-gray-400" };
        return `
            <p class="text-[10px] uppercase tracking-wider text-gray-500 pt-1 flex items-center gap-1.5">
                <i data-lucide="${style.icon}" class="w-3 h-3 ${style.color}"></i>${escapeHtml(s.label)}</p>
            ${s.files.map((f) => {
                const active = progressState.selected.taskId === s.task_id && progressState.selected.path === f.path;
                return `<button onclick="selectBuildFile('${escapeHtml(s.task_id)}', '${escapeHtml(f.path)}', true)"
                    class="w-full text-left px-2.5 py-1.5 rounded-md text-xs flex items-center justify-between gap-2 transition-colors
                    ${active ? "bg-accent-purple/15 text-purple-300" : "text-gray-300 hover:bg-surface-700"}">
                    <span class="font-mono truncate">${escapeHtml(f.path)}</span>
                    <span class="text-[10px] text-gray-500 shrink-0">${f.lines} satır</span></button>`;
            }).join("")}`;
    }).join("");
    showSelectedFile();
}

function selectBuildFile(taskId, path, byUser) {
    progressState.selected = { taskId, path };
    if (byUser) progressState.userPicked = true;
    if (progressState.data) renderFiles(progressState.data);
    renderIcons();
    if (byUser) document.getElementById("build-viewer").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

const LANG_BY_EXT = { py: "python", sql: "sql", js: "javascript", html: "xml", htm: "xml", css: "css", json: "json", md: "markdown", sh: "bash" };

function highlight(code, path) {
    const lang = LANG_BY_EXT[(path.split(".").pop() || "").toLowerCase()];
    if (window.hljs && lang && window.hljs.getLanguage(lang)) {
        try { return window.hljs.highlight(code, { language: lang, ignoreIllegals: true }).value; } catch (e) { /* düz metin */ }
    }
    return escapeHtml(code);
}

async function showSelectedFile() {
    const sel = progressState.selected;
    const viewer = document.getElementById("build-viewer");
    if (!sel) return;
    let out = progressState.outputs[sel.taskId];
    if (!out) {
        viewer.innerHTML = `<div class="text-xs text-gray-500 p-4 flex items-center gap-2"><i data-lucide="loader" class="w-3.5 h-3.5 animate-spin"></i>Dosya yükleniyor…</div>`;
        renderIcons();
        try {
            const res = await fetch(`${API_BASE_URL}/output/${encodeURIComponent(sel.taskId)}`);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            out = await res.json();
            if (out.status) progressState.outputs[sel.taskId] = out;  // bitmiş görevin çıktısı değişmez
        } catch (e) {
            viewer.innerHTML = `<p class="text-xs text-rose-400 p-4">Dosya alınamadı: ${escapeHtml(e.message)}</p>`;
            return;
        }
        if (progressState.selected !== sel) return;  // bu arada başka dosya seçildi
    }
    const code = out.files[sel.path] ?? "";
    const lines = code.replace(/\n$/, "").split("\n").length;
    const numbers = Array.from({ length: lines }, (_, i) => i + 1).join("\n");
    const step = (progressState.data?.steps || []).find((s) => s.task_id === sel.taskId);
    viewer.innerHTML = `
        <div class="rounded-lg border border-surface-600/60 overflow-hidden">
            <div class="flex flex-wrap items-center justify-between gap-2 px-3 py-2 bg-surface-700/60 border-b border-surface-600/60">
                <div class="min-w-0">
                    <p class="font-mono text-xs text-gray-200 truncate">${escapeHtml(sel.path)}</p>
                    <p class="text-[11px] text-gray-500">${escapeHtml(step ? step.label : out.category)}${out.model ? " · " + escapeHtml(out.model) : ""}${out.attempts ? ` · ${out.attempts}. denemede` : ""}${out.summary ? " · " + escapeHtml(out.summary) : ""}</p>
                </div>
                <div class="flex items-center gap-1.5 shrink-0">
                    <button onclick="copyBuildFile()" class="flex items-center gap-1 text-[11px] text-gray-400 hover:text-white px-2 py-1 rounded-md bg-surface-600/60 hover:bg-surface-600"><i data-lucide="copy" class="w-3 h-3"></i><span id="copy-label">Kopyala</span></button>
                    <button onclick="downloadBuildFile()" class="flex items-center gap-1 text-[11px] text-gray-400 hover:text-white px-2 py-1 rounded-md bg-surface-600/60 hover:bg-surface-600"><i data-lucide="download" class="w-3 h-3"></i>İndir</button>
                </div>
            </div>
            <div class="code-view flex text-[12px] leading-[1.6] font-mono overflow-auto" style="max-height: 520px;">
                <pre class="ln text-right pl-3 pr-3 py-3 select-none">${numbers}</pre>
                <pre class="py-3 pr-4 text-gray-200 min-w-0"><code>${highlight(code, sel.path)}</code></pre>
            </div>
        </div>`;
    renderIcons();
}

function currentFileContent() {
    const sel = progressState.selected;
    const out = sel && progressState.outputs[sel.taskId];
    return out ? out.files[sel.path] ?? "" : "";
}

async function copyBuildFile() {
    try {
        await navigator.clipboard.writeText(currentFileContent());
        const label = document.getElementById("copy-label");
        if (label) { label.textContent = "Kopyalandı"; setTimeout(() => { label.textContent = "Kopyala"; }, 1500); }
    } catch (e) { /* pano izni yoksa sessizce geç */ }
}

function downloadBuildFile() {
    const sel = progressState.selected;
    if (!sel) return;
    const blob = new Blob([currentFileContent()], { type: "text/plain;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = sel.path.split("/").pop();
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// ====== SAYAÇLAR ======
function tickProgress() {
    const p = progressState.data;
    if (!p || !p.requirement) return;
    const el = document.getElementById("build-elapsed");
    if (el) el.textContent = formatDuration(p.finished ? p.elapsed_seconds : liveSeconds(p.elapsed_seconds));
    document.querySelectorAll("[data-live]").forEach((node) => {
        const s = p.steps.find((x) => x.task_id === node.dataset.live);
        if (s && s.status === "in_progress") node.textContent = formatDuration(liveSeconds(s.elapsed_seconds));
    });
}

document.addEventListener("DOMContentLoaded", () => {
    refreshProgress(true);
    setInterval(tickProgress, 1000);
});
