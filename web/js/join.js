/**
 * Ekibe katıl
 * -----------
 * Bu bilgisayarı bir Master'ın ekibine ekler. Ekip arkadaşı kendi panelinde:
 *   1. Tailscale IP'sini ve cihaz adını görür (ad değiştirilebilir),
 *   2. Ollama'da yüklü modellerden birini seçer,
 *   3. "Aktif et"e basar → bilgisayarı Master'ın panelinde "Ekip bilgisayarları" kartında belirir.
 * Bağlantıyı bu bilgisayar açar (birkaç saniyede bir "iş var mı?" diye sorar); Master'ın bu
 * bilgisayara bağlanması gerekmez.
 *
 * Veri: GET /api/pool/local, POST /api/pool/local/start {master_url, name, model},
 *       POST /api/pool/local/stop. Yalnızca bu bilgisayardan çağrılabilir.
 */

const join = { state: null, busy: false, timer: null, error: "", form: {} };
const JOIN_FORM_KEY = "cm-join-form";

function joinSavedForm() {
    try { return JSON.parse(localStorage.getItem(JOIN_FORM_KEY) || "{}") || {}; } catch (e) { return {}; }
}

function joinSaveForm(form) {
    try { localStorage.setItem(JOIN_FORM_KEY, JSON.stringify(form)); } catch (e) { /* tarayıcı izin vermiyor */ }
}

async function loadJoinStatus(refresh = false) {
    if (!window.SYSTEM_MANAGED) { renderJoin(); return; }
    try {
        join.state = await controlFetch("/pool/local" + (refresh === true ? "?refresh=1" : ""));
    } catch (e) {
        join.state = null;
    }
    renderJoin();
    clearTimeout(join.timer);
    // Aktifken bağlantı ve görev durumu sık yenilensin
    join.timer = setTimeout(loadJoinStatus, join.state && join.state.active ? 3000 : 15000);
}

function joinReadForm() {
    const val = (id) => (document.getElementById(id) || {}).value;
    const form = {
        name: (val("join-name") || "").trim(),
        master_url: (val("join-master") || "").trim(),
        model: val("join-model") || "",
    };
    join.form = form;
    return form;
}

// Başka bir Master'ın ekibine katılmış bilgisayar yalnızca bağlantısını görür: Görev Ver, Mesaj
// Akışı ve Yapım Master'ın işidir, burada boş ve yanıltıcıydı.
function applyMemberView(st) {
    const member = !!(st && st.active && !st.team_mode_here);
    document.getElementById("master-area")?.classList.toggle("hidden", member);
    document.getElementById("system-strip")?.classList.toggle("hidden", member);
}

function renderJoin() {
    const card = document.getElementById("join-card");
    if (!card) return;
    const st = join.state;
    applyMemberView(st);
    if (!window.SYSTEM_MANAGED || !st) {
        card.classList.add("hidden");
        return;
    }
    card.classList.remove("hidden");
    // Kullanıcı yazarken kart yeniden çizilirse girdiği değer kaybolmasın
    if (card.contains(document.activeElement) && document.activeElement.tagName !== "BUTTON") return;

    const saved = { ...joinSavedForm(), ...join.form };
    const active = Boolean(st.active);
    const name = active ? st.name : (saved.name || st.device_name || "");
    // Master, sağ üstten "Ekip"i seçen kişidir: ağda bulunan açık ekipler listelenir. Hatırlanan
    // adres artık açık bir ekip değilse (ör. Master başkası oldu) bulunan ekip seçilir.
    const masters = st.masters || [];
    // Bu bilgisayar Master'sa (sağ üstte Ekip) kendi adresi kullanılır: tarayıcının hatırladığı eski
    // bir Master adresi (ör. başka bir ekip) kullanılırsa ekip arkadaşı hiç bağlanamaz (20261204).
    const savedOk = !st.team_mode_here && saved.master_url
        && (!masters.length || masters.some((m) => m.url === saved.master_url));
    const master = active ? st.master_url : (savedOk ? saved.master_url : (st.default_master || ""));
    const models = st.models || [];
    // Sprint 5: kodu yazan ajanlar qwen2.5-coder:7b ile doğrulandı (iskelet, geri bildirim, testler);
    // yüklüyse o seçili gelir. Başka bir model elle seçilebilir.
    const RECOMMENDED = "qwen2.5-coder:7b";
    const chosen = active ? st.model
        : (models.includes(RECOMMENDED) ? RECOMMENDED : (models.includes(saved.model) ? saved.model : models[0] || ""));
    const modelHint = models.includes(RECOMMENDED)
        ? `Önerilen: ${RECOMMENDED}`
        : `Önerilen model yüklü değil: terminalde <span class="font-mono">ollama pull ${RECOMMENDED}</span>`;

    const field = "w-full rounded-lg bg-surface-900/60 border border-surface-600/60 px-3 py-2 text-sm text-gray-100 " +
        "focus:outline-none focus:border-accent-purple/70 disabled:opacity-60";
    const options = models.length
        ? models.map((m) => `<option value="${escapeHtml(m)}" ${m === chosen ? "selected" : ""}>${escapeHtml(m)}</option>`).join("")
        : `<option value="">${st.ollama_ok ? "Ollama'da model yok" : "Ollama'ya ulaşılamadı"}</option>`;

    let statusLine = "";
    if (active) {
        const task = st.current_task
            ? `<span class="text-amber-300">Çalışıyor: ${escapeHtml(st.current_task.title || "")}</span>`
            : `<span class="text-emerald-300">Boşta, görev bekliyor</span>`;
        statusLine = st.connected && st.team_mode
            ? `<div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
                   <span class="flex items-center gap-1.5 text-emerald-300"><span class="inline-flex rounded-full h-2 w-2 bg-emerald-400"></span>Master'a bağlı</span>
                   ${task}
                   <span class="text-gray-500">${st.done || 0} görev bitti</span>
               </div>`
            : `<div class="flex items-start gap-2 text-xs text-amber-300">
                   <i data-lucide="loader" class="w-3.5 h-3.5 mt-0.5 shrink-0"></i>
                   <span>${escapeHtml(st.error || "Master'a bağlanılıyor…")}</span>
               </div>`;
    }
    const error = join.error
        ? `<p class="text-xs text-rose-300 mt-2">${escapeHtml(join.error)}</p>` : "";
    const noOllama = !st.ollama_ok
        ? `<p class="text-[11px] text-amber-300 mt-1">Ollama açık değil. Ollama'yı başlatıp <button onclick="loadJoinStatus(true)" class="underline hover:text-white">yenileyin</button>.</p>` : "";

    card.innerHTML = `
        <div class="flex flex-col md:flex-row md:items-start justify-between gap-3 mb-4">
            <div>
                <h2 class="text-lg font-semibold flex items-center gap-2">
                    <i data-lucide="user-plus" class="w-5 h-5 text-accent-purple"></i>Ekibe katıl
                </h2>
                <p class="text-xs text-gray-500 mt-1">Bu bilgisayarı Master'ın ekibine ekler. Master, boşta olduğunuzda size uygun görevleri gönderir; görev seçtiğiniz modelle bu bilgisayarda çalışır.</p>
            </div>
            <div class="flex flex-wrap gap-2 text-xs shrink-0">
                <span class="flex items-center gap-1.5 px-2.5 py-1 rounded-full border border-surface-600/50 bg-surface-700/60 text-gray-300" title="Bu bilgisayarın Tailscale adresi">
                    <i data-lucide="network" class="w-3.5 h-3.5"></i><span class="font-mono">${escapeHtml(st.ip || "Tailscale IP'si yok")}</span></span>
                <span class="flex items-center gap-1.5 px-2.5 py-1 rounded-full border border-surface-600/50 bg-surface-700/60 text-gray-300" title="Cihaz adı">
                    <i data-lucide="laptop" class="w-3.5 h-3.5"></i>${escapeHtml(st.device_name || "")}</span>
            </div>
        </div>
        <div class="grid grid-cols-1 md:grid-cols-[1fr_1.2fr_1.2fr_auto] gap-3 items-end">
            <label class="block">
                <span class="text-[11px] text-gray-400">Görünecek ad</span>
                <input id="join-name" class="${field} mt-1" value="${escapeHtml(name)}" maxlength="40" ${active ? "disabled" : ""}>
            </label>
            <label class="block">
                <span class="text-[11px] text-gray-400">Master adresi</span>
                <input id="join-master" class="${field} mt-1 font-mono" value="${escapeHtml(master)}" ${active ? "disabled" : ""}>
            </label>
            <label class="block">
                <span class="text-[11px] text-gray-400">Model (Ollama)</span>
                <select id="join-model" class="${field} mt-1" ${active || !models.length ? "disabled" : ""}>${options}</select>
                <span class="block text-[10px] text-gray-500 mt-1">${modelHint}</span>
            </label>
            ${active
                ? `<button onclick="leaveTeam()" ${join.busy ? "disabled" : ""}
                       class="flex items-center justify-center gap-2 px-4 py-2 rounded-lg text-sm font-medium bg-surface-600 hover:bg-surface-700 border border-surface-600 text-gray-100 disabled:opacity-60">
                       <i data-lucide="square" class="w-4 h-4"></i>Durdur</button>`
                : `<button onclick="joinTeam()" ${join.busy || !models.length ? "disabled" : ""}
                       class="flex items-center justify-center gap-2 px-4 py-2 rounded-lg text-sm font-medium bg-accent-purple hover:opacity-90 text-[#fff] disabled:opacity-50">
                       <i data-lucide="power" class="w-4 h-4"></i>Aktif et</button>`}
        </div>
        ${active ? "" : mastersRow(st, masters, master)}
        ${noOllama}
        ${statusLine ? `<div class="mt-3 rounded-lg border border-surface-600/50 bg-surface-700/30 px-3 py-2">${statusLine}</div>` : ""}
        ${error}`;
    renderIcons();
}

function mastersRow(st, masters, current) {
    if (st.team_mode_here) {
        return `<p class="text-[11px] text-gray-500 mt-2">Bu bilgisayar şu an bir ekibin Master'ı (sağ üstte Ekip seçili). Kendi ekibinize katılabilirsiniz; başka bir ekibe katılmak için önce sağ üstten Yerel'e geçin.</p>`;
    }
    const chips = masters.map((m) => {
        const on = m.url === current;
        return `<button type="button" onclick="pickMaster('${escapeHtml(m.url)}')"
                    class="flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-[11px] transition-colors
                           ${on ? "border-accent-purple/70 bg-accent-purple/15 text-gray-100" : "border-surface-600/60 bg-surface-700/40 text-gray-300 hover:border-accent-purple/50"}">
                    <i data-lucide="crown" class="w-3 h-3"></i>${escapeHtml(m.name)}
                    <span class="font-mono text-gray-500">${escapeHtml(m.ip)}</span>
                    <span class="text-gray-500">· ${m.members} bilgisayar</span></button>`;
    }).join("");
    return `
        <div class="flex flex-wrap items-center gap-2 mt-3">
            <span class="text-[11px] text-gray-400">Açık ekipler:</span>
            ${chips || `<span class="text-[11px] text-amber-300">Ağda açık ekip bulunamadı. Master olacak kişi kendi panelinde sağ üstten <span class="font-medium">Ekip</span>'i seçmeli.</span>`}
            <button type="button" onclick="loadJoinStatus(true)" class="text-[11px] text-gray-400 underline hover:text-gray-200">Yenile</button>
        </div>`;
}

function pickMaster(url) {
    const input = document.getElementById("join-master");
    if (input) input.value = url;
    joinReadForm();
    renderJoin();
}

async function joinTeam() {
    if (join.busy) return;
    const form = joinReadForm();
    if (!form.model) { join.error = "Bir model seçin."; renderJoin(); return; }
    join.busy = true;
    join.error = "";
    joinSaveForm(form);
    try {
        join.state = await controlFetch("/pool/local/start", { method: "POST", body: JSON.stringify(form) });
        join.form = {};
    } catch (e) {
        join.error = `Ekibe katılınamadı: ${e.message}`;
    } finally {
        join.busy = false;
        loadJoinStatus();
    }
}

async function leaveTeam() {
    if (join.busy) return;
    join.busy = true;
    try {
        join.state = await controlFetch("/pool/local/stop", { method: "POST", body: "{}" });
    } catch (e) {
        join.error = `Durdurulamadı: ${e.message}`;
    } finally {
        join.busy = false;
        loadJoinStatus();
    }
}

// Panel start.py ile açıldıysa kartı göster (SYSTEM_MANAGED loadSystem ile belirlenir)
(function waitForSystem() {
    if (window.SYSTEM_MANAGED === undefined) { setTimeout(waitForSystem, 300); return; }
    loadJoinStatus();
})();
