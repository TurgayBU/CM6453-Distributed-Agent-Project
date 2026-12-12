/**
 * Kontrol paneli (start.py ile başlatılan sistem için)
 * ----------------------------------------------------
 * - Sistem durumu şeridi (ajan sunucuları, Ollama)
 * - Görev ver: gereksinim -> böl -> gerçek ajanlara dağıt (POST /api/run)
 * - Mesaj akışı: TASK_ASSIGN / TASK_ACK / TASK_RESULT / HEARTBEAT olayları (GET /api/events)
 * - Ajanları aç/kapat, demo'yu sıfırla
 *
 * Sunucu start.py olmadan açıldıysa (managed=false) form devre dışı kalır
 * ve mesaj akışında eski aktivite listesi gösterilir.
 */

window.SYSTEM_MANAGED = undefined;
let systemInfo = null;
let lastEventId = 0;
let runInProgress = false;

const EVENT_POLL_MS = 1500;
const SYSTEM_POLL_MS = 5000;

async function controlFetch(path, options = {}) {
    const res = await fetch(`${API_BASE_URL}${path}`, {
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
    return data;
}

// ====== SİSTEM DURUMU ======
async function loadSystem() {
    try {
        systemInfo = await controlFetch("/system");
    } catch (e) {
        systemInfo = { managed: false, offline: true };
    }
    const managed = Boolean(systemInfo.managed);
    const firstDetection = window.SYSTEM_MANAGED !== managed;
    window.SYSTEM_MANAGED = managed;

    document.getElementById("run-disabled-note").classList.toggle("hidden", managed);
    setRunEnabled(managed && !runInProgress);
    if (firstDetection && managed) {
        document.getElementById("activity-feed").innerHTML = "";
        lastEventId = 0;
        pollEvents();
        if (window.loadGithubStatus) loadGithubStatus();
    }
    document.getElementById("feed-mode").textContent = managed ? "canlı" : "örnek veri";

    // Ollama seçeneği
    const llm = systemInfo.llm || {};
    const ollamaInput = document.querySelector('input[name="llm-mode"][value="ollama"]');
    const ollamaText = document.getElementById("llm-ollama-text");
    if (ollamaInput && ollamaText) {
        ollamaInput.disabled = !llm.ollama;
        ollamaText.textContent = (llm.model ? `Ollama (${llm.model})` : "Ollama") + (llm.plan ? ` · plan: ${llm.plan}` : "");
        document.getElementById("llm-ollama-label").title = llm.ollama
            ? "Gerçek LLM ile görev bölme (30-90 sn sürebilir)"
            : "Ollama çalışmıyor veya erişilemiyor";
        document.getElementById("llm-ollama-label").classList.toggle("opacity-40", !llm.ollama);
        if (!llm.ollama && ollamaInput.checked) {
            document.querySelector('input[name="llm-mode"][value="mock"]').checked = true;
        } else if (llm.ollama && !window.LLM_CHOSEN) {
            ollamaInput.checked = true;   // Ollama hazırsa varsayılan gerçek model; sahte LLM yalnızca deneme için
        }
    }
    renderSystemStrip();
}

function chip(ok, icon, text, title = "") {
    const cls = ok === true
        ? "bg-emerald-500/10 border-emerald-500/25 text-emerald-300"
        : ok === false
            ? "bg-rose-500/10 border-rose-500/25 text-rose-300"
            : "bg-surface-700/60 border-surface-600/50 text-gray-300";
    return `<span class="flex items-center gap-1.5 px-2.5 py-1 rounded-full border ${cls}" title="${escapeHtml(title)}">
        <i data-lucide="${icon}" class="w-3.5 h-3.5"></i>${escapeHtml(text)}</span>`;
}

function renderSystemStrip(agents) {
    const strip = document.getElementById("system-strip");
    if (!strip || !systemInfo) return;
    if (!systemInfo.managed) {
        strip.innerHTML = chip(false, "power-off",
            systemInfo.offline ? "Sunucuya ulaşılamıyor" : "Sistem start.py ile başlatılmadı",
            "Proje klasöründe: python3 start.py");
        renderIcons();
        if (window.renderNetwork) renderNetwork([]);
        return;
    }
    const workers = (agents || window.LAST_AGENTS || []).filter((a) => a.endpoint);
    const up = workers.filter((a) => a.status !== "offline").length;
    const llm = systemInfo.llm || {};
    const net = systemInfo.network || {};
    const pool = net.pool || {};
    const agentChip = net.mode === "team"
        ? chip(pool.active > 0 ? true : false, "users", `Ekip: ${pool.active || 0} bilgisayar bağlı`)
        : chip(workers.length > 0 && up === workers.length ? true : (up === 0 ? false : null),
            "bot", `Ajanlar: ${up}/${workers.length} ayakta`);
    strip.innerHTML = [
        chip(true, "server", "Panel çalışıyor"),
        agentChip,
        chip(llm.ollama ? true : null, "brain",
            llm.ollama ? `Ollama hazır (${llm.model})` + (llm.plan ? ` · plan: ${llm.plan}` : "") : "Ollama kapalı · sahte LLM kullanılır",
            llm.ollama ? "" : "Gerçek LLM için Ollama'yı açın ve modeli indirin: ollama pull " + (llm.model || "")),
        chip(null, "database", "SQLite"),
    ].join("");
    renderIcons();
    if (window.renderNetwork) renderNetwork(workers);
}

// ====== MESAJ AKIŞI ======
const EVENT_STYLE = {
    assign: { icon: "send", color: "text-blue-400", label: "TASK_ASSIGN" },
    ack: { icon: "check-circle-2", color: "text-emerald-400", label: "TASK_ACK" },
    reject: { icon: "x-circle", color: "text-rose-400", label: "RET" },
    result: { icon: "package-check", color: "text-violet-400", label: "TASK_RESULT" },
    retry: { icon: "refresh-cw", color: "text-amber-400", label: "YENİDEN DENE" },
    reassign: { icon: "arrow-right-left", color: "text-cyan-400", label: "AKTARILDI" },
    loop_guard: { icon: "shield-alert", color: "text-orange-400", label: "DÖNGÜ KORUMA" },
    error: { icon: "alert-triangle", color: "text-rose-400", label: "HATA" },
    status: { icon: "heart-pulse", color: "text-emerald-400", label: "HEARTBEAT" },
    run: { icon: "play", color: "text-purple-400", label: "MASTER" },
    review: { icon: "shield-check", color: "text-sky-400", label: "REVIEW" },
    system: { icon: "settings", color: "text-gray-400", label: "SİSTEM" },
};
const STATUS_COLOR = { online: "text-emerald-400", busy: "text-amber-400", offline: "text-gray-500" };

async function pollEvents() {
    if (!window.SYSTEM_MANAGED) return;
    try {
        const events = await controlFetch(`/events?after=${lastEventId}`);
        if (events.length) {
            lastEventId = events[events.length - 1].id;
            prependEvents(events);
        }
    } catch (e) {
        /* sunucu kapandıysa loadSystem bunu gösterecek */
    }
}

function prependEvents(events) {
    const feed = document.getElementById("activity-feed");
    const html = events
        .slice()
        .reverse()
        .map((ev) => {
            const st = EVENT_STYLE[ev.kind] || EVENT_STYLE.system;
            let color = ev.kind === "status" ? STATUS_COLOR[ev.detail?.status] || st.color : st.color;
            if (ev.kind === "result" && ev.detail?.status === "failed") color = "text-rose-400";
            const time = new Date(ev.time).toLocaleTimeString("tr-TR");
            return `
            <div class="flex items-start gap-2.5 py-1.5 px-2 rounded-lg hover:bg-surface-700/40 animate-fade-in">
                <i data-lucide="${st.icon}" class="w-3.5 h-3.5 mt-0.5 shrink-0 ${color}"></i>
                <div class="min-w-0 flex-1">
                    <p class="text-[12px] text-gray-200 leading-snug break-words">${escapeHtml(ev.message)}</p>
                    <p class="text-[10px] text-gray-500 font-mono">${time} · ${st.label}</p>
                </div>
            </div>`;
        })
        .join("");
    feed.insertAdjacentHTML("afterbegin", html);
    while (feed.children.length > 200) feed.lastElementChild.remove();
    renderIcons();
}

// ====== GÖREV VER ======
// Sonuç alanı boşken bir şey gösterilmez (eski "Görevleri dağıt'a basınca ne olur?" anlatımı
// Sprint 2'nin puanlama akışını anlatıyordu, artık geçerli değil)
function renderHowItWorks() {
    const el = document.getElementById("run-result");
    if (el) el.innerHTML = "";
}

document.addEventListener("change", (e) => {
    if (e.target && e.target.name === "llm-mode") window.LLM_CHOSEN = true;
});

function setRunEnabled(enabled) {
    const btn = document.getElementById("btn-run");
    if (btn) btn.disabled = !enabled;
    const reset = document.getElementById("btn-reset");
    if (reset) reset.disabled = !window.SYSTEM_MANAGED;
}

function showRunError(message) {
    const el = document.getElementById("run-error");
    el.textContent = message || "";
    el.classList.toggle("hidden", !message);
}

document.addEventListener("input", (e) => {
    if (e.target && e.target.id === "requirement-input") showRunError("");
});

async function runRequirement() {
    const input = document.getElementById("requirement-input");
    const text = input.value.trim();
    if (text.length < 10) {
        showRunError("Gereksinim en az 10 karakter olmalı.");
        input.focus();
        return;
    }
    const mode = document.querySelector('input[name="llm-mode"]:checked')?.value || "mock";
    const buildMode = document.querySelector('input[name="build-mode"]:checked')?.value || "parca";
    showRunError("");
    runInProgress = true;
    setRunEnabled(false);
    const label = document.getElementById("btn-run-text");
    label.textContent = mode === "ollama" ? "Ollama görevleri bölüyor…" : "Dağıtılıyor…";
    document.getElementById("run-result").innerHTML = `
        <div class="text-sm text-gray-400 flex items-center gap-2">
            <i data-lucide="loader" class="w-4 h-4 animate-spin"></i>
            ${mode === "ollama" ? "Gerçek LLM çalışıyor, bu 30-90 saniye sürebilir. Mesaj akışından izleyebilirsiniz." : "Görevler ajanlara gönderiliyor…"}
        </div>`;
    renderIcons();
    try {
        const result = await controlFetch("/run", {
            method: "POST",
            body: JSON.stringify({ requirement: text, llm: mode, build_mode: buildMode }),
        });
        renderRunResult(result);
    } catch (e) {
        renderHowItWorks();
        showRunError(e.message);
    } finally {
        runInProgress = false;
        label.textContent = "Görevleri dağıt";
        setRunEnabled(Boolean(window.SYSTEM_MANAGED));
        pollEvents();
        loadDashboard(true);
        if (window.refreshProgress) refreshProgress(true);  // yapım kartı hemen görünsün
    }
}

const CATEGORY_STYLE = {
    frontend: { label: "Frontend", icon: "layout", color: "text-blue-400" },
    backend: { label: "Backend", icon: "server", color: "text-cyan-400" },
    database: { label: "Database", icon: "database", color: "text-emerald-400" },
    testing: { label: "Testing", icon: "test-tubes", color: "text-amber-400" },
    integration: { label: "Integration", icon: "git-merge", color: "text-rose-400" },
};

function weightBars(weights) {
    const names = { coding: "C", reasoning: "R", context: "X" };
    return Object.entries(names)
        .map(([key, short]) => {
            const pct = Math.round((weights[key] || 0) * 100);
            return `<span class="inline-flex items-center gap-1" title="${key}: %${pct}">
                <span class="text-[10px] text-gray-500 w-2">${short}</span>
                <span class="w-10 h-1.5 rounded-full bg-surface-600 overflow-hidden"><span class="block h-full bg-purple-400/80" style="width:${pct}%"></span></span>
            </span>`;
        })
        .join("");
}

function renderRunResult(result) {
    const rows = result.routes
        .map((r) => {
            const cat = CATEGORY_STYLE[r.category] || { label: r.category, icon: "bot", color: "text-gray-400" };
            const sent = r.status === "sent";
            const agentCell = (sent || r.status === "pending")
                ? `<span class="font-mono text-gray-200">${escapeHtml(r.agent)}</span>
                   <span class="text-[10px] text-gray-500 ml-1">skor ${r.score?.toFixed(1)}</span>`
                : `<span class="text-gray-500">—</span>`;
            const waiting = r.status === "pending";
            const statusCell = waiting
                ? `<span class="inline-flex text-[11px] font-medium px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-400">Bekliyor</span>`
                : sent
                ? `<span class="inline-flex text-[11px] font-medium px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-400">Gönderildi</span>`
                : `<span class="inline-flex text-[11px] font-medium px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-400">Başarısız</span>`;
            const why = waiting
                ? `<p class="text-[11px] text-amber-300/90 mt-1">\u00d6nce bitmeli: ${escapeHtml((r.waiting_for || []).join(", "))}</p>`
                : sent
                ? ""
                : `<p class="text-[11px] text-rose-300/90 mt-1">${escapeHtml(friendlyError(r.error))}</p>`;
            return `
            <tr class="border-b border-surface-600/30 align-top">
                <td class="py-2.5 pr-3"><span class="inline-flex items-center gap-1.5 ${cat.color} font-medium text-xs">
                    <i data-lucide="${cat.icon}" class="w-3.5 h-3.5"></i>${cat.label}</span></td>
                <td class="py-2.5 pr-3"><p class="text-sm text-gray-200">${escapeHtml(r.title)}</p>
                    <div class="flex gap-2 mt-1">${weightBars(r.weights || {})}</div>${why}</td>
                <td class="py-2.5 pr-3 text-xs whitespace-nowrap">${agentCell}</td>
                <td class="py-2.5 text-right">${statusCell}</td>
            </tr>`;
        })
        .join("");
    const llmLabel = result.llm === "ollama" ? "Ollama" : "sahte LLM";
    document.getElementById("run-result").innerHTML = `
        <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
            <p class="text-sm"><span class="text-emerald-400 font-semibold">${result.sent} gönderildi</span>
               ${result.waiting ? `&middot; <span class="text-amber-400 font-semibold">${result.waiting} bekliyor</span> ` : ""}${result.failed ? `· <span class="text-rose-400 font-semibold">${result.failed} başarısız</span>` : ""}
               <span class="text-gray-500 text-xs ml-1">(${llmLabel}, ${(result.duration_ms / 1000).toFixed(1)} sn)</span></p>
            <p class="text-[11px] text-gray-500">C = coding · R = reasoning · X = context ağırlığı</p>
        </div>
        ${(result.plan_parts || []).length ? `<p class="text-xs text-gray-300 mb-2"><span class="text-accent-cyan font-semibold">Parça parça yapım</span> · plan.md: ${result.plan_parts.map((p, i) => `${i + 1}. ${escapeHtml(p)}`).join(" → ")}</p>` : ""}
        <div class="overflow-x-auto"><table class="w-full text-left">
            <thead><tr class="text-[10px] uppercase tracking-wider text-gray-500 border-b border-surface-600/50">
                <th class="py-2 pr-3 font-medium">Kategori</th><th class="py-2 pr-3 font-medium">Alt görev</th>
                <th class="py-2 pr-3 font-medium">Seçilen ajan</th><th class="py-2 font-medium text-right">Durum</th></tr></thead>
            <tbody>${rows}</tbody></table></div>`;
    renderIcons();
}

function friendlyError(error) {
    if (!error) return "Bilinmeyen hata";
    if (error.includes("aday bulunamadı")) return "Bu kategoride müsait ajan yok (kapalı veya meşgul). Ajanı açın ya da demo'yu sıfırlayın.";
    if (error.includes("ulaşılamadı")) return "Ajana ulaşılamadı: " + error;
    if (error.includes("reddetti")) return error;
    return error;
}

async function resetDemo() {
    try {
        await controlFetch("/reset", { method: "POST" });
        renderHowItWorks();
        showRunError("");
        if (window.refreshProgress) refreshProgress(true);
    } catch (e) {
        showRunError(e.message);
    }
    pollEvents();
    loadDashboard(true);
}

async function togglePower(agentName, on) {
    try {
        await controlFetch("/agents/power", {
            method: "POST",
            body: JSON.stringify({ agent_name: agentName, on }),
        });
    } catch (e) {
        alert(`Hata: ${e.message}`);
    }
    pollEvents();
    loadDashboard(true);
}

// ====== BAŞLAT ======
document.addEventListener("DOMContentLoaded", () => {
    renderHowItWorks();
    loadSystem();
    setInterval(loadSystem, SYSTEM_POLL_MS);
    setInterval(pollEvents, EVENT_POLL_MS);
});


/* Gereksinim belgesi yükleme (.md, .txt): içerik kutuya gelir, kullanıcı görüp düzenleyebilir.
   Sürükle-bırak da çalışır. Büyük ya da metin olmayan dosyalar reddedilir. */
const REQUIREMENT_MAX_BYTES = 200 * 1024;
async function loadRequirementFile(file) {
    const upload = document.getElementById("requirement-upload");
    if (!file) return;
    const name = file.name || "belge";
    if (!/\.(md|markdown|txt)$/i.test(name) && !/^text\//.test(file.type || "")) {
        showRunError(`${name}: yalnızca .md ve .txt belgeleri yüklenebilir.`);
        if (upload) upload.value = "";
        return;
    }
    if (file.size > REQUIREMENT_MAX_BYTES) {
        showRunError(`${name} çok büyük (${Math.round(file.size / 1024)} KB); en fazla 200 KB.`);
        if (upload) upload.value = "";
        return;
    }
    const text = (await file.text()).replace(/\r\n/g, "\n").trim();
    const input = document.getElementById("requirement-input");
    input.value = text;
    input.rows = Math.min(18, Math.max(3, text.split("\n").length));
    const tag = document.getElementById("requirement-file");
    tag.textContent = `${name} · ${text.length.toLocaleString("tr-TR")} karakter`;
    tag.title = name;
    tag.classList.remove("hidden");
    showRunError("");
    if (upload) upload.value = "";   // aynı dosya yeniden seçilebilsin
}

(function setupRequirementDrop() {
    const input = document.getElementById("requirement-input");
    if (!input) return;
    ["dragenter", "dragover"].forEach(ev => input.addEventListener(ev, e => {
        if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
            e.preventDefault();
            input.classList.add("border-accent-purple");
        }
    }));
    ["dragleave", "drop"].forEach(ev => input.addEventListener(ev, () => input.classList.remove("border-accent-purple")));
    input.addEventListener("drop", e => {
        const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
        if (file) { e.preventDefault(); loadRequirementFile(file); }
    });
    input.addEventListener("input", () => {   // elle değiştirilince dosya etiketi artık geçerli değil
        const tag = document.getElementById("requirement-file");
        if (tag && !tag.classList.contains("hidden")) tag.textContent = tag.title + " · düzenlendi";
    });
})();
