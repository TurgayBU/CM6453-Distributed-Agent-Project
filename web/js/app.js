/**
 * App — Ana uygulama mantığı
 */

// ====== STATE ======
let currentView = "dashboard";
let currentTaskFilter = "all";

// ====== HELPERS ======
// Lucide CDN'den yüklenemezse (ağ, eklenti, CDN kesintisi) "lucide is not defined"
// hatası tüm sayfayı durduruyordu. Artık ikonlar olmadan da sayfa çalışır.
function renderIcons() {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
        try {
            window.lucide.createIcons();
        } catch (e) {
            console.warn("İkonlar çizilemedi:", e);
        }
    }
}

// Kullanıcı girdisi / API verisi innerHTML'e basılmadan önce kaçışlanır (XSS önlemi).
function escapeHtml(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

// ====== INIT ======
document.addEventListener("DOMContentLoaded", async () => {
    renderIcons();
    try {
        await loadDashboard();
    } catch (e) {
        console.error("Başlangıç verisi yüklenemedi:", e);
    }
});

// ====== VIEW SWITCHING ======
function switchView(view) {
    currentView = view;
    const views = ["dashboard", "tasks", "requirements"];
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
    if (view === "requirements") loadRequirementsFrame();

    renderIcons();
}

function toggleMobileMenu() {
    const menu = document.getElementById("mobile-menu");
    menu.classList.toggle("hidden");
}

// ====== DASHBOARD ======
async function loadDashboard() {
    const agents = await ApiService.getAgents();
    const tasks = await ApiService.getTasks();
    const activities = await ApiService.getActivities();

    // Update KPIs
    document.getElementById("kpi-total-agents").textContent = agents.length;
    document.getElementById("kpi-online").textContent = agents.filter((a) => a.status === "online" || a.status === "busy").length;
    document.getElementById("kpi-tasks").textContent = tasks.filter((t) => t.status === "in_progress" || t.status === "pending").length;
    document.getElementById("kpi-completed").textContent = tasks.filter((t) => t.status === "done").length;

    renderAgentCards(agents);
    renderActivities(activities);
}

function renderAgentCards(agents) {
    const grid = document.getElementById("agents-grid");
    const colorMap = {
        purple: { bg: "bg-purple-500/15", text: "text-purple-400", border: "border-purple-500/20" },
        blue: { bg: "bg-blue-500/15", text: "text-blue-400", border: "border-blue-500/20" },
        cyan: { bg: "bg-cyan-500/15", text: "text-cyan-400", border: "border-cyan-500/20" },
        emerald: { bg: "bg-emerald-500/15", text: "text-emerald-400", border: "border-emerald-500/20" },
        amber: { bg: "bg-amber-500/15", text: "text-amber-400", border: "border-amber-500/20" },
        rose: { bg: "bg-rose-500/15", text: "text-rose-400", border: "border-rose-500/20" },
    };

    grid.innerHTML = agents
        .map((agent, idx) => {
            const c = colorMap[agent.color] || colorMap.purple;
            const statusClass = `status-${agent.status}`;
            const statusLabel = { online: "Çevrimiçi", busy: "Meşgul", offline: "Çevrimdışı" }[agent.status];
            const hbText = agent.last_heartbeat ? timeAgo(new Date(agent.last_heartbeat)) : "Hiç";
            const skillBars = Object.entries(agent.skills)
                .map(
                    ([skill, val]) =>
                        `<div class="flex items-center gap-2">
                            <span class="text-[10px] text-gray-500 w-16 truncate">${escapeHtml(skill)}</span>
                            <div class="flex-1 h-1.5 rounded-full bg-surface-600 overflow-hidden">
                                <div class="h-full rounded-full ${c.bg.replace('/15', '/60')}" style="width:${val}%"></div>
                            </div>
                            <span class="text-[10px] text-gray-500 w-6 text-right">${val}</span>
                        </div>`
                )
                .join("");

            return `
                <div class="glass-card rounded-xl p-5 animate-slide-up transition-all duration-300 hover:scale-[1.02]" style="animation-delay:${0.05 + idx * 0.05}s">
                    <div class="flex items-start justify-between mb-4">
                        <div class="flex items-center gap-3">
                            <div class="w-10 h-10 rounded-lg ${c.bg} flex items-center justify-center">
                                <i data-lucide="${agent.icon}" class="w-5 h-5 ${c.text}"></i>
                            </div>
                            <div>
                                <h3 class="text-sm font-semibold">${escapeHtml(agent.role)}</h3>
                                <p class="text-[10px] text-gray-500">${escapeHtml(agent.model_name)}</p>
                            </div>
                        </div>
                        <div class="flex items-center gap-2">
                            <div class="w-2.5 h-2.5 rounded-full ${statusClass}"></div>
                            <span class="text-[11px] text-gray-400">${statusLabel}</span>
                        </div>
                    </div>
                    <div class="space-y-1.5 mb-4">${skillBars}</div>
                    <div class="flex items-center justify-between text-[10px] text-gray-600 pt-3 border-t border-surface-600/40">
                        <span>Son sinyal: ${hbText}</span>
                        ${agent.current_task ? `<span class="text-amber-400 font-medium">Görev: ${escapeHtml(agent.current_task)}</span>` : ""}
                    </div>
                </div>
            `;
        })
        .join("");

    renderIcons();
}

function renderActivities(activities) {
    const feed = document.getElementById("activity-feed");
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

// ====== REQUIREMENTS (S1-04) ======
// requirements.html'i index içinde gösterir. Sayfa ilk kez açılınca yüklenir.
function loadRequirementsFrame() {
    const frame = document.getElementById("requirements-frame");
    if (frame && !frame.getAttribute("src")) frame.src = frame.dataset.src;
}

// Gömülü sayfa yüksekliğini bildirir; iframe'in kendi kaydırma çubuğu olmaz.
window.addEventListener("message", (event) => {
    const data = event.data;
    if (!data || data.type !== "requirements:height") return;
    const frame = document.getElementById("requirements-frame");
    if (frame && event.source === frame.contentWindow) {
        frame.style.height = Math.max(400, Math.ceil(data.height)) + "px";
    }
});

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
                    <p class="text-sm">${escapeHtml(task.description)}</p>
                </div>
            </td>
            <td class="py-3.5 px-4 sm:px-5 hidden sm:table-cell text-xs">${typeLabel(task.task_type)}</td>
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

// ====== UTILITIES ======
function timeAgo(date) {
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

async function refreshData() {
    if (currentView === "dashboard") await loadDashboard();
    else if (currentView === "tasks") await loadTasks();
}
