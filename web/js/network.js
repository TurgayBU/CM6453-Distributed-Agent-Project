/**
 * Ağ modu: Yerel / Tailscale
 * --------------------------
 * Yerel     : bütün ajanlar bu bilgisayarda (config.AGENT_ENDPOINTS).
 * Tailscale : ajanlar ekip arkadaşlarının bilgisayarlarında (config.TAILSCALE_ENDPOINTS).
 *             Kartta her ajan sahibinin çalıştıracağı komut ve ajanın durumu görünür.
 *
 * Veri: GET /api/system → network, POST /api/network {"mode": "local" | "tailscale"}.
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
    sw.querySelectorAll(".net-btn").forEach((btn) => {
        const active = btn.dataset.mode === net.mode;
        btn.setAttribute("aria-checked", String(active));
        btn.disabled = networkBusy;
        btn.className = "net-btn flex items-center gap-1.5 px-2.5 py-1.5 rounded-md transition-colors " +
            (active ? "bg-accent-purple text-[#fff] shadow-sm" : "text-gray-400 hover:text-white") +
            (networkBusy ? " opacity-60 cursor-wait" : "");
    });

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
