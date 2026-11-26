/**
 * Ağ modu: Yerel / Ekip (/ Tailscale)
 * ------------------------------------
 * Yerel     : bütün ajanlar bu bilgisayarda (config.AGENT_ENDPOINTS).
 * Ekip      : görevler ekip arkadaşlarının "Ekibe katıl" ile eklediği bilgisayarlarda
 *             çalışır; Master her görevi o an boşta olan, modeli en uygun bilgisayara verir.
 *             Kartta katılan bilgisayarlar, modelleri ve ellerindeki görev görünür.
 * Tailscale : (eski) sabit ajan adresleri, join.py ile. Yalnızca bu moddayken seçicide görünür.
 *
 * Veri: GET /api/system → network, POST /api/network {"mode": "local" | "team" | "tailscale"}.
 */

let networkBusy = false;

function networkInfo() {
    return (typeof systemInfo !== "undefined" && systemInfo && systemInfo.network) || null;
}

function renderNetwork(workers) {
    const sw = document.getElementById("network-switch");
    const card = document.getElementById("network-card");
    if (!sw || !card) return;
    const net = networkInfo();
    if (!window.SYSTEM_MANAGED || !net) {
        sw.classList.add("hidden");
        sw.classList.remove("flex");
        card.classList.add("hidden");
        return;
    }
    sw.classList.remove("hidden");
    sw.classList.add("flex");
    const modes = net.modes || ["local", "tailscale"];
    sw.querySelectorAll(".net-btn").forEach((btn) => {
        btn.hidden = !modes.includes(btn.dataset.mode);
        const active = btn.dataset.mode === net.mode;
        btn.setAttribute("aria-checked", String(active));
        btn.disabled = networkBusy;
        btn.className = "net-btn flex items-center gap-1.5 px-2.5 py-1.5 rounded-md transition-colors " +
            (active ? "bg-accent-purple text-[#fff] shadow-sm" : "text-gray-400 hover:text-white") +
            (networkBusy ? " opacity-60 cursor-wait" : "");
    });

    if (net.mode === "team") {
        card.classList.remove("hidden");
        renderTeamCard(card, net);
        return;
    }
    if (net.mode !== "tailscale") {
        card.classList.add("hidden");
        return;
    }
    card.classList.remove("hidden");
    const byName = {};
    (workers || window.LAST_AGENTS || []).forEach((a) => { byName[a.agent_name] = a; });

    const warning = net.warning
        ? `<div class="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-300 text-xs p-3 mb-4">
               <i data-lucide="alert-triangle" class="w-4 h-4 shrink-0 mt-0.5"></i><span>${escapeHtml(net.warning)}</span></div>`
        : "";

    const rows = net.agents.map((a) => {
        const live = byName[a.agent_name] || {};
        const status = live.status || "offline";
        const dot = { online: "bg-emerald-400", busy: "bg-amber-400", offline: "bg-gray-500" }[status] || "bg-gray-500";
        const label = { online: "Çevrimiçi", busy: "Meşgul", offline: "Bağlı değil" }[status] || status;
        const where = a.remote
            ? `<span class="font-mono">${escapeHtml(a.endpoint.replace("http://", ""))}</span>`
            : `bu bilgisayarda <span class="font-mono">(${escapeHtml(a.endpoint.replace("http://", ""))})</span>`;
        const command = a.command
            ? `<div class="mt-2 flex items-stretch gap-1.5">
                   <code class="flex-1 min-w-0 overflow-x-auto whitespace-nowrap rounded-md bg-surface-900/70 border border-surface-600/50 px-2.5 py-1.5 text-[11px] text-gray-300">python3 join.py</code>
                   <button onclick="copyNetworkCommand(this, '${escapeHtml(a.agent_name)}', true)" title="Komutu kopyala"
                           class="shrink-0 flex items-center gap-1 px-2 rounded-md text-[11px] text-gray-400 hover:text-white bg-surface-600/60 hover:bg-surface-600">
                       <i data-lucide="copy" class="w-3 h-3"></i><span>Kopyala</span></button>
               </div>
               <details class="mt-1.5 text-[11px] text-gray-500">
                   <summary class="cursor-pointer select-none hover:text-gray-300">Elle başlatma komutu</summary>
                   <div class="mt-1.5 flex items-stretch gap-1.5">
                       <code class="flex-1 min-w-0 overflow-x-auto whitespace-nowrap rounded-md bg-surface-900/70 border border-surface-600/50 px-2.5 py-1.5 text-gray-300">${escapeHtml(a.command)}</code>
                       <button onclick="copyNetworkCommand(this, '${escapeHtml(a.agent_name)}', false)" title="Komutu kopyala"
                               class="shrink-0 flex items-center gap-1 px-2 rounded-md text-gray-400 hover:text-white bg-surface-600/60 hover:bg-surface-600">
                           <i data-lucide="copy" class="w-3 h-3"></i><span>Kopyala</span></button>
                   </div>
               </details>`
            : "";
        return `
            <div class="rounded-lg border border-surface-600/50 bg-surface-700/30 p-3">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex items-center gap-2 min-w-0">
                        <span class="inline-flex rounded-full h-2 w-2 ${dot}"></span>
                        <span class="text-sm font-semibold font-mono">${escapeHtml(a.agent_name)}</span>
                        <span class="text-[11px] text-gray-500">${escapeHtml(a.category || "")} · ${escapeHtml(a.model || "")}</span>
                    </div>
                    <span class="text-[11px] ${status === "offline" ? "text-gray-500" : "text-emerald-400"}">${label}</span>
                </div>
                <p class="text-[11px] text-gray-500 mt-1">${where}</p>
                ${command}
            </div>`;
    }).join("");

    const remote = net.agents.filter((a) => a.remote);
    const up = remote.filter((a) => (byName[a.agent_name] || {}).status && byName[a.agent_name].status !== "offline").length;
    card.innerHTML = `
        <div class="flex flex-col sm:flex-row sm:items-start justify-between gap-2 mb-4">
            <div>
                <h2 class="text-lg font-semibold flex items-center gap-2">
                    <i data-lucide="network" class="w-5 h-5 text-accent-purple"></i>Tailscale bağlantısı
                </h2>
                <p class="text-xs text-gray-500 mt-1">Ajan sahipleri proje klasöründe <span class="font-mono">python3 join.py</span> çalıştırır (ya da <span class="font-mono">python3 join.py --kisayol</span> ile masaüstüne koyduğu kısayola çift tıklar). Ajan kim olduğunu Tailscale adresinden anlar, gerekli ayarları yapar ve bağlanınca durumu yeşile döner.</p>
            </div>
            <div class="text-xs text-gray-400 sm:text-right shrink-0">
                <p>Panel adresi: <span class="font-mono text-gray-200">${escapeHtml(net.panel_url)}</span></p>
                <p class="mt-0.5"><span class="text-gray-200 font-medium">${up}/${remote.length}</span> uzak ajan bağlı</p>
            </div>
        </div>
        ${warning}
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-2">${rows}</div>
        <p class="text-[11px] text-gray-500 mt-3">Kurulum ayrıntıları: <span class="font-mono">docs/tailscale-setup.md</span></p>`;
    renderIcons();
}

const CATEGORY_LABEL = { database: "Veritabanı", backend: "Backend", frontend: "Frontend", testing: "Test", integration: "Entegrasyon", review: "Kod incelemesi" };

function renderTeamCard(card, net) {
    const pool = net.pool || { members: [], waiting: 0, active: 0 };
    const warning = net.warning
        ? `<div class="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-300 text-xs p-3 mb-4">
               <i data-lucide="alert-triangle" class="w-4 h-4 shrink-0 mt-0.5"></i><span>${escapeHtml(net.warning)}</span></div>`
        : "";
    const rows = pool.members.map((m) => {
        const dot = { online: "bg-emerald-400", busy: "bg-amber-400", offline: "bg-gray-500" }[m.status] || "bg-gray-500";
        const label = { online: "Boşta", busy: "Çalışıyor", offline: "Bağlı değil" }[m.status] || m.status;
        const labelColor = { online: "text-emerald-400", busy: "text-amber-300", offline: "text-gray-500" }[m.status] || "text-gray-500";
        const task = m.current_task
            ? `<p class="text-[11px] text-gray-300 mt-1.5 truncate" title="${escapeHtml(m.current_task.title || "")}">
                   <span class="text-gray-500">${escapeHtml(CATEGORY_LABEL[m.current_task.category] || m.current_task.category || "")}:</span>
                   ${escapeHtml(m.current_task.title || "")}</p>`
            : (m.queued ? `<p class="text-[11px] text-gray-400 mt-1.5">Görevi alıyor…</p>` : "");
        const seen = m.status === "offline" && m.last_seen_seconds != null
            ? ` · ${Math.round(m.last_seen_seconds)} sn önce` : "";
        return `
            <div class="rounded-lg border border-surface-600/50 bg-surface-700/30 p-3 ${m.status === "offline" ? "opacity-60" : ""}">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <div class="flex items-center gap-2 min-w-0">
                        <span class="inline-flex rounded-full h-2 w-2 ${dot}"></span>
                        <span class="text-sm font-semibold">${escapeHtml(m.name)}</span>
                        <span class="text-[11px] text-gray-500 font-mono truncate">${escapeHtml(m.model || "")}</span>
                    </div>
                    <span class="text-[11px] ${labelColor}">${label}${seen}</span>
                </div>
                <p class="text-[11px] text-gray-500 mt-1">
                    <span class="font-mono">${escapeHtml(m.ip || "IP bilinmiyor")}</span>${m.platform ? " · " + escapeHtml(m.platform) : ""}
                    · ${m.done} görev bitti${m.failed ? `, <span class="text-rose-300">${m.failed} başarısız</span>` : ""}
                </p>
                ${task}
            </div>`;
    }).join("");
    const empty = `
        <div class="rounded-lg border border-dashed border-surface-600/70 p-5 text-center">
            <i data-lucide="user-plus" class="w-6 h-6 mx-auto text-gray-500"></i>
            <p class="text-sm text-gray-300 mt-2">Henüz katılan bilgisayar yok</p>
            <p class="text-xs text-gray-500 mt-1 max-w-md mx-auto">Ekip arkadaşları projeyi kendi bilgisayarlarında <span class="font-mono">python3 start.py</span> ile açar, paneldeki <span class="text-gray-300">Ekibe katıl</span> kartında "Açık ekipler" listesinden bu bilgisayarı${net.device_name ? ` (<span class="text-gray-300">${escapeHtml(net.device_name)}</span>)` : ""} seçer, modelini seçip <span class="text-gray-300">Aktif et</span>'e basar. Bilgisayarları birkaç saniye içinde burada belirir.</p>
        </div>`;
    card.innerHTML = `
        <div class="flex flex-col sm:flex-row sm:items-start justify-between gap-2 mb-4">
            <div>
                <h2 class="text-lg font-semibold flex items-center gap-2">
                    <i data-lucide="users" class="w-5 h-5 text-accent-purple"></i>Ekip bilgisayarları
                </h2>
                <p class="text-xs text-gray-500 mt-1">Master Agent gereksinimi böler; her alt görevi o an boşta olan ve modeli o işe en uygun bilgisayara verir. Boşta bilgisayar yoksa görev sırada bekler.</p>
            </div>
            <div class="text-xs text-gray-400 sm:text-right shrink-0">
                <p>Master adresi: <span class="font-mono text-gray-200">${escapeHtml(net.panel_url || "")}</span></p>
                <p class="mt-0.5"><span class="text-gray-200 font-medium">${pool.active}</span> bilgisayar bağlı${pool.waiting ? ` · <span class="text-amber-300">${pool.waiting} görev sırada</span>` : ""}</p>
            </div>
        </div>
        ${warning}
        ${pool.members.length ? `<div class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-2">${rows}</div>` : empty}`;
    renderIcons();
}

async function setNetworkMode(mode) {
    const net = networkInfo();
    if (networkBusy || !net || net.mode === mode) return;
    networkBusy = true;
    renderNetwork();
    try {
        systemInfo.network = await controlFetch("/network", {
            method: "POST",
            body: JSON.stringify({ mode }),
        });
        showRunError("");
    } catch (e) {
        showRunError(`Ağ modu değiştirilemedi: ${e.message}`);
    } finally {
        networkBusy = false;
        await loadSystem();
        loadDashboard(true);
        pollEvents();
    }
}

async function copyNetworkCommand(btn, name, short) {
    const net = networkInfo();
    const agent = net && net.agents.find((a) => a.agent_name === name);
    if (!agent || !agent.command) return;
    try {
        await navigator.clipboard.writeText(short ? "python3 join.py" : agent.command);
        const label = btn.querySelector("span");
        if (label) { label.textContent = "Kopyalandı"; setTimeout(() => { label.textContent = "Kopyala"; }, 1500); }
    } catch (e) { /* pano izni yoksa sessizce geç */ }
}
