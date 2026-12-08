/**
 * App — Ana uygulama mantığı (Sprint 2 - S2-07)
 * ---------------------------------------------
 * Ajan durum izleme (frontend) canlı API entegrasyonu.
 * Anlık durum takibi, 5s periyodik yenileme ve dinamik kontroller.
 */

// ====== STATE ======
let currentView = "dashboard";
let currentTaskFilter = "all";
let autoRefreshTimer = null;
let isAutoRefreshActive = true;
const AUTO_REFRESH_INTERVAL_MS = 2000;

// ====== HELPERS ======
function renderIcons() {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
        try {
            window.lucide.createIcons();
        } catch (e) {
            console.warn("İkonlar çizilemedi:", e);
        }
    }
}

function escapeHtml(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function timeAgo(date) {
    if (!date || isNaN(date.getTime())) return "Bilinmiyor";
    const seconds = Math.floor((Date.now() - date.getTime()) / 1000);
    if (seconds < 5) return "az önce";
    if (seconds < 60) return `${seconds} sn önce`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes} dk önce`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours} saat önce`;
    const days = Math.floor(hours / 24);
    return `${days} gün önce`;
}

// ====== CONNECTION BADGE ======
function updateConnectionBadge(info) {
    const badge = document.getElementById("connection-badge");
    if (!badge) return;

    if (info.isMock) {
        badge.className = "flex items-center gap-2 px-3 py-1.5 rounded-full bg-amber-500/10 border border-amber-500/30";
        badge.title = "Panel sunucusuna bağlı değil; örnek veri gösteriliyor.";
        badge.innerHTML = `
            <span class="relative flex h-2 w-2">
                <span class="animate-ping absolute inline-flex h-full w-full rounded-full bg-amber-400 opacity-75"></span>
                <span class="relative inline-flex rounded-full h-2 w-2 bg-amber-400"></span>
            </span>
            <span class="text-xs text-amber-300 font-medium">Örnek veri</span>
        `;
    } else if (info.isConnected) {
        badge.className = "flex items-center gap-2 px-3 py-1.5 rounded-full bg-emerald-500/10 border border-emerald-500/30";
        badge.title = "Panel sunucusuna ve veritabanına bağlı.";
        badge.innerHTML = `
            <span class="relative flex h-2 w-2">
                <span class="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>
                <span class="relative inline-flex rounded-full h-2 w-2 bg-emerald-400"></span>
            </span>
            <span class="text-xs text-emerald-300 font-medium">Bağlı</span>
        `;
    } else {
        badge.className = "flex items-center gap-2 px-3 py-1.5 rounded-full bg-rose-500/10 border border-rose-500/30";
        badge.title = `Panel sunucusuna ulaşılamıyor (${info.lastError || "bağlantı yok"}); start.py çalışıyor mu?`;
        badge.innerHTML = `
            <span class="relative flex h-2 w-2">
                <span class="relative inline-flex rounded-full h-2 w-2 bg-rose-400"></span>
            </span>
            <span class="text-xs text-rose-300 font-medium">Bağlantı yok</span>
        `;
    }
}


// ====== AUTO REFRESH (ANLIK İZLEME) ======
function startAutoRefresh() {
    if (autoRefreshTimer) clearInterval(autoRefreshTimer);
    autoRefreshTimer = setInterval(async () => {
        if (!isAutoRefreshActive) return;
        if (currentView === "dashboard") {
            await loadDashboard(true);
        }
    }, AUTO_REFRESH_INTERVAL_MS);
}

function toggleAutoRefresh() {
    isAutoRefreshActive = !isAutoRefreshActive;
    const btn = document.getElementById("btn-auto-refresh");
    const label = document.getElementById("auto-refresh-text");
    if (!btn || !label) return;

    if (isAutoRefreshActive) {
        btn.className = "flex items-center gap-1.5 text-xs text-emerald-400 bg-emerald-500/10 border border-emerald-500/20 px-3 py-1.5 rounded-lg hover:bg-emerald-500/20 transition-colors";
        label.textContent = "Canlı İzleme (2s)";
        loadDashboard(true);
    } else {
        btn.className = "flex items-center gap-1.5 text-xs text-gray-400 bg-surface-700/60 border border-surface-600/40 px-3 py-1.5 rounded-lg hover:text-white transition-colors";
        label.textContent = "İzleme Duraklatıldı";
    }
}

// ====== TEMA (açık varsayılan, koyu isteğe bağlı) ======
function applyTheme(dark) {
    document.documentElement.classList.toggle("dark", dark);
    const btn = document.getElementById("theme-toggle");
    if (btn) {
        btn.innerHTML = `<i data-lucide="${dark ? "sun" : "moon"}" class="w-4 h-4"></i>`;
        btn.title = dark ? "Açık temaya geç" : "Koyu temaya geç";
    }
    renderIcons();
}

function toggleTheme() {
    const dark = !document.documentElement.classList.contains("dark");
    try {
        localStorage.setItem("cm-theme", dark ? "dark" : "light");
    } catch (e) { /* tarayıcı depolamayı engelliyorsa sadece bu oturumda geçerli */ }
    applyTheme(dark);
}

// ====== INIT ======
document.addEventListener("DOMContentLoaded", async () => {
    ApiService.onConnectionChange(updateConnectionBadge);
    applyTheme(document.documentElement.classList.contains("dark"));

    try {
        await loadDashboard();
    } catch (e) {
        console.error("Başlangıç verisi yüklenemedi:", e);
    }

    startAutoRefresh();
});

// ====== VIEW SWITCHING ======
function switchView(view) {
    currentView = view;
    const views = ["dashboard", "tasks"];
    views.forEach((v) => {
        const el = document.getElementById(`view-${v}`);
        if (el) el.classList.toggle("hidden", v !== view);
    });

    // Update nav buttons
    document.querySelectorAll(".nav-btn").forEach((btn) => {
        const isActive = btn.id === `nav-${view}`;
        btn.classList.toggle("bg-surface-600", isActive);
        btn.classList.toggle("text-white", isActive);
        btn.classList.toggle("text-gray-400", !isActive);
    });

    // Load data for the view
    if (view === "dashboard") loadDashboard();
    if (view === "tasks") loadTasks();

    renderIcons();
}

function toggleMobileMenu() {
    const menu = document.getElementById("mobile-menu");
    menu.classList.toggle("hidden");
}

// ====== DASHBOARD ======
async function loadDashboard(isSilent = false) {
    const refreshIcon = document.getElementById("refresh-icon");
    if (!isSilent && refreshIcon) {
        refreshIcon.classList.add("animate-spin");
    }

    try {
        const agents = await ApiService.getAgents();
        const tasks = await ApiService.getTasks();
        const activities = await ApiService.getActivities();

        const timeBadge = document.getElementById("last-update-time");
        if (timeBadge) {
            const now = new Date();
            const timeStr = now.toTimeString().split(" ")[0];
            timeBadge.textContent = `Son kontrol: ${timeStr}`;
        }

        window.LAST_AGENTS = agents;
        renderAgentCards(agents);
        if (typeof renderSystemStrip === "function") renderSystemStrip(agents);
        // start.py ile çalışırken akışı control.js gerçek protokol mesajlarıyla doldurur
        if (window.SYSTEM_MANAGED !== true) renderActivities(activities);
    } catch (err) {
        console.error("Dashboard yüklenirken hata:", err);
    } finally {
        if (!isSilent && refreshIcon) {
            setTimeout(() => refreshIcon.classList.remove("animate-spin"), 400);
        }
    }
}

// Ajan rollerini ve görsel temalarını belirle
const CATEGORY_MAP = {
    master: { role: "Master Agent", icon: "crown", color: "purple" },
    scrum_master: { role: "Scrum Master", icon: "clipboard-list", color: "purple" },
    frontend: { role: "Frontend Agent", icon: "layout", color: "blue" },
    backend: { role: "Backend Agent", icon: "server", color: "cyan" },
    database: { role: "Database Agent", icon: "database", color: "emerald" },
    testing: { role: "Testing Agent", icon: "test-tubes", color: "amber" },
    integration: { role: "Integration Agent", icon: "git-merge", color: "rose" },
    team: { role: "Ekip bilgisayarı", icon: "laptop", color: "purple" },
};

function renderAgentCards(agents) {
    const grid = document.getElementById("agents-grid");
    if (!grid) return;
    // Master modeli seçilirken kartlar yeniden çizilirse açık seçim kutusu kapanır
    const active = document.activeElement;
    if (active && active.tagName === "SELECT" && grid.contains(active)) return;

    const colorMap = {
        purple: { bg: "bg-purple-500/15", text: "text-purple-400", border: "border-purple-500/20" },
        blue: { bg: "bg-blue-500/15", text: "text-blue-400", border: "border-blue-500/20" },
        cyan: { bg: "bg-cyan-500/15", text: "text-cyan-400", border: "border-cyan-500/20" },
        emerald: { bg: "bg-emerald-500/15", text: "text-emerald-400", border: "border-emerald-500/20" },
        amber: { bg: "bg-amber-500/15", text: "text-amber-400", border: "border-amber-500/20" },
        rose: { bg: "bg-rose-500/15", text: "text-rose-400", border: "border-rose-500/20" },
    };

    // Ekip modunda görevler "Ekip bilgisayarları" kartındaki bilgisayarlara gider; sabit
    // ajanlar (agent_esra, agent_merve, ...) kullanılmaz, eski durumlarıyla yanıltmasınlar
    const net = (typeof systemInfo !== "undefined" && systemInfo && systemInfo.network) || {};
    const teamMode = net.mode === "team";
    // Ekip modunda: Master + "Ekibe katıl" ile katılan bilgisayarlar
    const members = ((net.pool && net.pool.members) || []).map((m) => ({
        pool: true, category: "team", role: "Ekip bilgisayarı", agent_name: m.name,
        // ölçülmemiş modelde puanlar ortalama (60): kartta belirtilir
        model_name: m.measured === false ? `${m.model} · ölçülmemiş model, ortalama puan` : m.model,
        status: m.status, skills: m.skills || {}, ip: m.ip,
        current: m.current_task, done: m.done, failed: m.failed, avg: m.avg_seconds,
        last_heartbeat: m.last_seen_seconds != null ? new Date(Date.now() - m.last_seen_seconds * 1000).toISOString() : null,
    }));
    // Ekip modunda bilgisayarlar en üstteki "Ekip bilgisayarları" kartında; sayaçlar ve bu bölüm
    // gizlenen sabit ajanları saydığı için tekrar ve yanıltıcıydı
    // Kartlar yalnızca ekip modunda: Master her bilgisayarı (model, durum, görev) takip eder.
    // Yerel modda sabit ajan kartları ve sayaçlar işe yaramadığı için kaldırıldı.
    document.getElementById("agents-section")?.classList.toggle("hidden", !teamMode);
    if (!teamMode) return;
    const shown = [...agents.filter((a) => a.category === "master"), ...members];
    const badge = document.getElementById("agent-count-badge");
    if (badge) {
        const up = members.filter((m) => m.status !== "offline").length;
        badge.textContent = `${up}/${members.length} bilgisayar bağlı`;
    }
    const teamNote = teamMode && !members.length ? `
        <div class="sm:col-span-2 lg:col-span-2 glass-card rounded-xl p-5 flex items-start gap-3 text-sm text-gray-400">
            <i data-lucide="users" class="w-5 h-5 text-accent-purple shrink-0 mt-0.5"></i>
            <div>
                <p class="text-gray-200 font-medium">Ekip modu açık, henüz katılan bilgisayar yok</p>
                <p class="mt-1 text-xs">Ekip arkadaşları kendi panellerindeki <span class="text-gray-300">Ekibe katıl</span> kartından <span class="text-gray-300">Aktif et</span>'e bastığında bilgisayarları burada görünür ve görevler onlara gider. Sabit ajanlar (agent_esra, agent_merve, …) bu modda kullanılmadığı için gizlendi; görmek için sağ üstten <span class="text-gray-300">Yerel</span>'e geçin.</p>
            </div>
        </div>` : "";

    grid.innerHTML = shown
        .map((agent, idx) => {
            const cat = agent.category || "backend";
            const meta = CATEGORY_MAP[cat] || { role: agent.agent_name, icon: "bot", color: "purple" };
            const c = colorMap[agent.color || meta.color] || colorMap.purple;
            const statusClass = `status-${agent.status}`;
            const statusLabel = { online: "Çevrimiçi", busy: "Meşgul", offline: "Çevrimdışı" }[agent.status] || agent.status;
            
            // Son sinyal / kalp atışı
            let hbText = "Hiç";
            if (agent.last_heartbeat) {
                hbText = timeAgo(new Date(agent.last_heartbeat));
            } else if (agent.evaluated_at) {
                hbText = timeAgo(new Date(agent.evaluated_at));
            }

            // Yetenek skorları (hem mock hem DB formatı)
            let skillsObj = agent.skills;
            if (!skillsObj || typeof skillsObj !== "object" || Object.keys(skillsObj).length === 0) {
                skillsObj = {};
                if (agent.coding_score != null) skillsObj["coding"] = agent.coding_score;
                if (agent.reasoning_score != null) skillsObj["reasoning"] = agent.reasoning_score;
                if (agent.context_score != null) skillsObj["context"] = agent.context_score;
            }

            const skillBars = Object.entries(skillsObj)
                .filter(([, val]) => typeof val === "number")   // ölçülmemiş puan çizilmez
                .map(([skill, val]) => {
                    const skillName = {
                        coding: "Coding",
                        reasoning: "Reasoning",
                        context: "Context",
                        planning: "Planning",
                        ui_design: "UI Design",
                        api_design: "API Design",
                        testing: "Testing",
                        automation: "Automation",
                    }[skill] || skill;

                    return `
                        <div class="flex items-center gap-2">
                            <span class="text-[10px] text-gray-400 w-16 truncate">${escapeHtml(skillName)}</span>
                            <div class="flex-1 h-1.5 rounded-full bg-surface-600 overflow-hidden">
                                <div class="h-full rounded-full ${c.bg.replace('/15', '/80')}" style="width:${Math.min(100, Math.max(0, val))}%"></div>
                            </div>
                            <span class="text-[10px] text-gray-400 w-6 text-right font-mono">${val}</span>
                        </div>
                    `;
                })
                .join("");

            const agentIdentifier = agent.agent_name || agent.agent_id || agent.role;
            const manualStatusRow = () => `
                        <!-- Anlık Durum Değiştirici (Gerçek API Bağlantı Testi) -->
                        <div class="flex items-center justify-between pt-1">
                            <span class="text-[9px] text-gray-500 uppercase tracking-wider font-semibold">Durumu Değiştir</span>
                            <div class="inline-flex rounded-md p-0.5 bg-surface-700 border border-surface-600/50">
                                <button onclick="changeAgentStatus('${escapeHtml(agentIdentifier)}', 'online')"
                                        title="Çevrimiçi yap"
                                        class="px-2 py-0.5 text-[9px] rounded font-medium transition-all ${agent.status === 'online' ? 'bg-emerald-500/25 text-emerald-300 shadow-xs' : 'text-gray-400 hover:text-white'}">
                                    Online
                                </button>
                                <button onclick="changeAgentStatus('${escapeHtml(agentIdentifier)}', 'busy')"
                                        title="Meşgul yap"
                                        class="px-2 py-0.5 text-[9px] rounded font-medium transition-all ${agent.status === 'busy' ? 'bg-amber-500/25 text-amber-300 shadow-xs' : 'text-gray-400 hover:text-white'}">
                                    Meşgul
                                </button>
                                <button onclick="changeAgentStatus('${escapeHtml(agentIdentifier)}', 'offline')"
                                        title="Çevrimdışı yap"
                                        class="px-2 py-0.5 text-[9px] rounded font-medium transition-all ${agent.status === 'offline' ? 'bg-gray-600/40 text-gray-300 shadow-xs' : 'text-gray-400 hover:text-white'}">
                                    Offline
                                </button>
                            </div>
                        </div>
            `;
            const displayTitle = agent.role && agent.role !== agent.agent_name
                ? agent.role
                : (meta.role || agentIdentifier);
            // Master Agent, panelin çalıştığı bilgisayarda çalışır (veritabanındaki ajan adı
            // agent_mahmut olsa da): o bilgisayarın adı gösterilir
            const masterHere = cat === "master" && agent.managed !== undefined;
            const ownerName = masterHere ? `bu panel${net.device_name ? " (" + net.device_name + ")" : ""}` : agent.agent_name;
            const displaySubtitle = ownerName && ownerName !== displayTitle
                ? `${ownerName} · ${agent.model_name || "llama3.2"}`
                : (agent.model_name || "llama3.2");

            return `
                <div class="glass-card rounded-xl p-5 animate-slide-up transition-all duration-300 hover:scale-[1.01]" style="animation-delay:${0.03 + idx * 0.04}s">
                    <div class="flex items-start justify-between mb-4">
                        <div class="flex items-center gap-3">
                            <div class="w-10 h-10 rounded-lg ${c.bg} flex items-center justify-center">
                                <i data-lucide="${agent.icon || meta.icon}" class="w-5 h-5 ${c.text}"></i>
                            </div>
                            <div>
                                <h3 class="text-sm font-semibold">${escapeHtml(displayTitle)}</h3>
                                <p class="text-[10px] text-gray-400 font-mono">${escapeHtml(displaySubtitle)}</p>
                            </div>
                        </div>
                        <div class="flex items-center gap-2">
                            <div class="w-2.5 h-2.5 rounded-full ${statusClass}"></div>
                            <span class="text-[11px] font-medium ${agent.status === 'online' ? 'text-emerald-400' : (agent.status === 'busy' ? 'text-amber-400' : 'text-gray-400')}">${statusLabel}</span>
                        </div>
                    </div>

                    <!-- Skorlar & Yetenekler -->
                    <div class="space-y-1.5 mb-4">${skillBars || '<p class="text-[10px] text-gray-500">Bu model için puan ölçülmedi</p>'}</div>

                    <!-- Alt Bilgi & Hızlı Durum Yönetimi -->
                    <div class="pt-3 border-t border-surface-600/40 flex flex-col gap-2">
                        <div class="flex items-center justify-between text-[10px] text-gray-500">
                            <span>Son sinyal: <strong class="text-gray-400 font-normal">${escapeHtml(hbText)}</strong></span>
                            ${agent.current_task ? `<span class="text-amber-400 font-medium bg-amber-400/10 px-1.5 py-0.5 rounded font-mono" title="${escapeHtml(agent.current_task)}">Görev: ${escapeHtml(String(agent.current_task).slice(0, 8))}…</span>` : ""}
                        </div>

                        ${agentControlRow(agent, agentIdentifier, manualStatusRow)}
                    </div>
                </div>
            `;
        })
        .join("") + teamNote;

    renderIcons();
}

/**
 * Kartın alt satırı:
 * - start.py ile çalışırken: bu bilgisayardaki ajan için Aç/Kapat + kuyruk bilgisi,
 *   uzak ajan için adresi, Master için açıklama (durum gerçek heartbeat'ten gelir)
 * - Panel tek başına açıldıysa: eski manuel durum butonları
 */
function agentControlRow(agent, agentIdentifier, manualStatusRow) {
    if (agent.pool) {  // ekip modunda katılan bilgisayar
        const CAT = { database: "Veritabanı", backend: "Backend", frontend: "Frontend", testing: "Test",
                      integration: "Entegrasyon", review: "Kod incelemesi" };
        const cur = agent.current || {};
        const label = CAT[cur.category] || cur.category || "";
        const title = cur.title || "";
        const text = title.startsWith(label) ? title : `${label}: ${title}`;  // "Kod incelemesi: …" tekrarlanmasın
        const work = agent.current
            ? `<span class="text-amber-400 truncate" title="${escapeHtml(title)}">${escapeHtml(text)}</span>`
            : `<span>${agent.status === "offline" ? "Bağlı değil" : "Boşta, görev bekliyor"}</span>`;
        return `<div class="flex items-center justify-between gap-2 pt-1 text-[10px] text-gray-500">
            ${work}<span class="font-mono shrink-0">${escapeHtml(agent.ip || "")} · ${agent.done} bitti${agent.failed ? `, ${agent.failed} hata` : ""}${agent.avg != null ? ` · ort. ${agent.avg >= 60 ? (agent.avg / 60).toFixed(1) + " dk" : Math.round(agent.avg) + " sn"}` : ""}</span></div>`;
    }
    if (agent.managed === undefined) return manualStatusRow();
    if (agent.category === "master") {
        const opts = (masterModels.installed || []).map(m =>
            `<option value="${escapeHtml(m)}" ${m === masterModels.current ? "selected" : ""}>${escapeHtml(m)}</option>`).join("");
        const pick = opts
            ? `<label class="flex items-center gap-2">Master modeli
                 <select onchange="setMasterModel(this.value)" title="Planı yapan model (DGX kullanılamazsa)"
                         class="bg-surface-700 border border-surface-600 rounded px-1.5 py-0.5 text-[10px] text-gray-200 font-mono">${opts}</select></label>`
            : "";
        return `<div class="flex items-center justify-between gap-2 pt-1 text-[10px] text-gray-500">
            <span>Master Agent bu panelin çalıştığı bilgisayarda çalışır</span>${pick}</div>`;
    }
    if (!agent.managed) {
        return `<div class="flex items-center justify-between pt-1 text-[10px] text-gray-500">
            <span>Uzak ajan</span><span class="font-mono">${escapeHtml(agent.endpoint || "adres yok")}</span></div>`;
    }
    const name = escapeHtml(agentIdentifier);
    const queue = agent.queue ?? 0;
    const btn = (on, label, active, cls) => `
        <button onclick="togglePower('${name}', ${on})" class="px-2.5 py-0.5 text-[10px] rounded font-medium transition-all ${active ? cls : "text-gray-400 hover:text-white"}">${label}</button>`;
    return `<div class="flex items-center justify-between pt-1">
        <span class="text-[10px] text-gray-500">Kuyruk: <strong class="text-gray-300 font-medium">${queue} görev</strong> · <span class="font-mono">${escapeHtml(agent.endpoint || "")}</span></span>
        <div class="inline-flex rounded-md p-0.5 bg-surface-700 border border-surface-600/50" role="group" aria-label="Ajanı aç veya kapat">
            ${btn(true, "Açık", agent.running, "bg-emerald-500/25 text-emerald-300")}
            ${btn(false, "Kapalı", !agent.running, "bg-gray-600/40 text-gray-300")}
        </div></div>`;
}

/**
 * Ajanın durumunu anlık değiştirir ve API üzerinden kaydeder
 */
async function changeAgentStatus(agentName, newStatus) {
    try {
        await ApiService.updateAgentStatus(agentName, newStatus);
        await loadDashboard(true);
    } catch (err) {
        console.error("Durum güncellenemedi:", err);
        alert(`Hata: ${err.message}`);
    }
}

function renderActivities(activities) {
    const feed = document.getElementById("activity-feed");
    if (!feed) return;

    const iconMap = {
        heartbeat: { icon: "heart-pulse", color: "text-emerald-400" },
        task_start: { icon: "play", color: "text-blue-400" },
        task_done: { icon: "check-circle-2", color: "text-emerald-400" },
        task_failed: { icon: "x-circle", color: "text-rose-400" },
        task_created: { icon: "plus-circle", color: "text-purple-400" },
        agent_online: { icon: "wifi", color: "text-emerald-400" },
        agent_offline: { icon: "wifi-off", color: "text-gray-500" },
        requirement: { icon: "message-square", color: "text-cyan-400" },
    };

    feed.innerHTML = activities
        .map((act) => {
            const ic = iconMap[act.type] || { icon: "info", color: "text-gray-400" };
            return `
                <div class="flex items-start gap-3 py-2 px-3 rounded-lg hover:bg-surface-700/40 transition-colors group">
                    <div class="w-7 h-7 rounded-full bg-surface-700 flex items-center justify-center shrink-0 mt-0.5 group-hover:bg-surface-600 transition-colors">
                        <i data-lucide="${ic.icon}" class="w-3.5 h-3.5 ${ic.color}"></i>
                    </div>
                    <div class="flex-1 min-w-0">
                        <p class="text-sm text-gray-300">${escapeHtml(act.message)}</p>
                        <p class="text-[10px] text-gray-600 mt-0.5">${timeAgo(new Date(act.time))}</p>
                    </div>
                </div>
            `;
        })
        .join("");

    renderIcons();
}

// ====== TASKS ======
async function loadTasks() {
    const tasks = await ApiService.getTasks(currentTaskFilter);
    renderTasks(tasks);
}

function filterTasks(filter) {
    currentTaskFilter = filter;

    document.querySelectorAll(".task-filter-btn").forEach((btn) => {
        const isActive = btn.dataset.filter === filter;
        btn.classList.toggle("bg-surface-600", isActive);
        btn.classList.toggle("text-white", isActive);
        btn.classList.toggle("text-gray-400", !isActive);
    });

    loadTasks();
}

function renderTasks(tasks) {
    const tbody = document.getElementById("tasks-tbody");
    if (!tbody) return;

    const statusBadge = (status) => {
        const map = {
            done: { label: "Tamamlandı", cls: "bg-emerald-500/15 text-emerald-400" },
            in_progress: { label: "Devam Ediyor", cls: "bg-amber-500/15 text-amber-400" },
            pending: { label: "Bekliyor", cls: "bg-gray-500/15 text-gray-400" },
            failed: { label: "Başarısız", cls: "bg-rose-500/15 text-rose-400" },
        };
        const s = map[status] || map.pending;
        return `<span class="inline-flex text-[11px] font-medium px-2.5 py-1 rounded-full ${s.cls}">${s.label}</span>`;
    };

    const typeLabel = (type) => {
        const m = {
            frontend: { label: "Frontend", cls: "text-blue-400" },
            backend: { label: "Backend", cls: "text-cyan-400" },
            database: { label: "Database", cls: "text-emerald-400" },
            testing: { label: "Testing", cls: "text-amber-400" },
            integration: { label: "Integration", cls: "text-rose-400" },
        };
        const t = m[type] || { label: type, cls: "text-gray-400" };
        return `<span class="${t.cls} font-medium">${escapeHtml(t.label)}</span>`;
    };

    tbody.innerHTML = tasks
        .map(
            (task) => `
        <tr class="border-b border-surface-600/30 hover:bg-surface-700/30 transition-colors">
            <td class="py-3.5 px-4 sm:px-5">
                <div>
                    <span class="text-xs font-mono text-gray-500">${escapeHtml(task.task_id)}</span>
                    <p class="text-sm">${escapeHtml(task.description || task.title || "")}</p>
                </div>
            </td>
            <td class="py-3.5 px-4 sm:px-5 hidden sm:table-cell text-xs">${typeLabel(task.task_type || task.category)}</td>
            <td class="py-3.5 px-4 sm:px-5">${statusBadge(task.status)}</td>
            <td class="py-3.5 px-4 sm:px-5 hidden md:table-cell text-xs text-gray-400">${escapeHtml(task.assigned_agent || "—")}</td>
            <td class="py-3.5 px-4 sm:px-5 hidden lg:table-cell text-xs text-gray-500">${timeAgo(new Date(task.created_at))}</td>
        </tr>`
        )
        .join("");

    if (tasks.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="5" class="py-12 text-center text-gray-500 text-sm">
                    <i data-lucide="inbox" class="w-8 h-8 mx-auto mb-2 text-gray-600"></i>
                    Bu filtrede görev bulunamadı.
                </td>
            </tr>`;
        renderIcons();
    }
}

// ====== REFRESH ======
async function refreshData() {
    if (currentView === "dashboard") await loadDashboard();
    else if (currentView === "tasks") await loadTasks();
}



/* Master modeli seçimi: bu bilgisayarda yüklü Ollama modelleri (ör. qwen2.5-coder:7b ile tek model) */
let masterModels = { current: "", installed: [] };
async function loadMasterModels() {
    try {
        const r = await fetch("/api/master/models");
        if (r.ok) masterModels = await r.json();
    } catch (e) { /* panel tek başına açıldıysa seçim kutusu görünmez */ }
}
async function setMasterModel(model) {
    try {
        const r = await fetch("/api/master/model", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ model }) });
        const data = await r.json();
        if (!r.ok) throw new Error(data.error || "Model değiştirilemedi");
        masterModels = data;
        await loadDashboard(true);
    } catch (e) {
        alert(e.message);
        await loadMasterModels();
        await loadDashboard(true);
    }
}
loadMasterModels().then(() => loadDashboard(true));
