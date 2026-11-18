/**
 * Üretilen proje: klasör, zip indirme ve kullanıcının kendi GitHub hesabına gönderme
 * ----------------------------------------------------------------------------------
 * - Yapım kartındaki "Üretilen dosyalar" başlığının yanındaki düğmeler.
 * - GitHub girişi device flow ile: panel bir kod gösterir, kullanıcı
 *   github.com/login/device sayfasında kodu girer. Token tarayıcıya hiç gelmez;
 *   paneli çalıştıran bilgisayarın belleğinde durur.
 *
 * Veri: GET /api/github/status, POST /api/github/{login,cancel,logout,publish},
 *       GET /api/project.zip, ilerleme cevabındaki "project" alanı.
 */

const gh = {
    status: null,
    busy: false,
    message: null,      // {kind: "ok" | "error", html}
    pollTimer: null,
    lastProgress: null,
};

async function ghFetch(path, options = {}) {
    const res = await fetch(`${API_BASE_URL}${path}`, {
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
        const err = new Error(data.error || `HTTP ${res.status}`);
        err.status = res.status;
        throw err;
    }
    return data;
}

async function loadGithubStatus() {
    if (!window.SYSTEM_MANAGED) return;
    try {
        gh.status = await ghFetch("/github/status");
    } catch (e) {
        gh.status = { configured: false, error: e.message };
    }
    if (gh.lastProgress) renderBuildActions(gh.lastProgress);
}

function fmtExpiry(ts) {
    if (!ts) return "";
    const mins = Math.max(0, Math.round((ts * 1000 - Date.now()) / 60000));
    return mins >= 60 ? `${Math.floor(mins / 60)} sa ${mins % 60} dk` : `${mins} dk`;
}

function actionButton(label, icon, onclick, { primary = false, disabled = false, title = "" } = {}) {
    const cls = primary
        ? "bg-gradient-to-r from-accent-purple to-accent-blue text-[#fff] hover:opacity-90"
        : "bg-surface-700/70 text-gray-300 hover:text-white hover:bg-surface-600 border border-surface-600/60";
    return `<button onclick="${onclick}" ${disabled ? "disabled" : ""} title="${escapeHtml(title)}"
        class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-all ${cls}
        ${disabled ? "opacity-50 cursor-not-allowed" : ""}">
        <i data-lucide="${icon}" class="w-3.5 h-3.5"></i>${escapeHtml(label)}</button>`;
}

function renderBuildActions(p) {
    gh.lastProgress = p;
    const box = document.getElementById("build-actions");
    const note = document.getElementById("build-project-note");
    if (!box || !note) return;
    const project = (p && p.project) || {};
    const hasFiles = (project.files || []).length > 0;
    const reqId = p && p.requirement ? p.requirement.id : null;
    const parts = [];

    if (hasFiles) {
        parts.push(`<a href="${API_BASE_URL}/project.zip?requirement_id=${reqId}" download
            class="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-surface-700/70 text-gray-300 hover:text-white hover:bg-surface-600 border border-surface-600/60">
            <i data-lucide="download" class="w-3.5 h-3.5"></i>Projeyi indir (.zip)</a>`);
    }

    const st = gh.status;
    if (st && st.configured) {
        if (st.logged_in) {
            const repo = project.github;
            const finished = p && p.finished;
            if (hasFiles) {
                parts.push(actionButton(repo ? "GitHub'a güncellemeyi gönder" : "GitHub'a gönder", "upload-cloud",
                    `publishToGithub(${reqId})`, {
                        primary: true,
                        disabled: gh.busy || !finished,
                        title: finished ? `${st.login} hesabına ${repo ? "yeni commit" : "yeni bir repo açarak"} gönderir`
                                        : "Yapım bitince gönderilebilir",
                    }));
            }
            parts.push(`<span class="flex items-center gap-1.5 pl-2 pr-1 py-1 rounded-lg text-xs bg-surface-700/40 border border-surface-600/50"
                title="Oturum ${fmtExpiry(st.expires_at)} sonra bitiyor${st.remembered ? " · bu bilgisayarda hatırlanıyor" : ""}">
                ${st.avatar_url ? `<img src="${escapeHtml(st.avatar_url)}" alt="" class="w-4 h-4 rounded-full">` : `<i data-lucide="github" class="w-3.5 h-3.5"></i>`}
                <span class="font-medium text-gray-200">${escapeHtml(st.login)}</span>
                <button onclick="logoutGithub()" class="ml-1 px-1.5 py-0.5 rounded text-[11px] text-gray-400 hover:text-white hover:bg-surface-600">Çıkış</button>
            </span>`);
        } else {
            parts.push(actionButton("GitHub ile giriş yap", "github", "openGithubModal()",
                { title: "Üretilen projeyi kendi GitHub hesabına göndermek için" }));
        }
    }
    box.innerHTML = parts.join("");

    // Alt satır: klasör yolu, gönderim sonucu ya da hata
    const lines = [];
    if (project.path) {
        lines.push(`Klasör: <span class="font-mono text-gray-300">${escapeHtml(project.path)}</span>` +
            (project.files.includes("run.py") ? ` · çalıştırmak için <span class="font-mono">python3 run.py</span>` : ""));
    }
    if (project.github) {
        lines.push(`GitHub: <a href="${escapeHtml(project.github.html_url)}" target="_blank" rel="noopener"
            class="text-cyan-400 hover:underline font-mono">${escapeHtml(project.github.full_name)}</a>` +
            (project.github.last_commit_url ? ` · <a href="${escapeHtml(project.github.last_commit_url)}" target="_blank" rel="noopener" class="text-cyan-400 hover:underline">son commit</a>` : ""));
    }
    if (gh.message) {
        lines.push(`<span class="${gh.message.kind === "error" ? "text-rose-400" : "text-emerald-400"}">${gh.message.html}</span>`);
    } else if (st && st.error && !st.logged_in && !st.pending) {
        lines.push(`<span class="text-amber-400">${escapeHtml(st.error)}</span>`);
    }
    note.innerHTML = lines.join("<br>");
    note.classList.toggle("hidden", lines.length === 0);
    renderIcons();
}

// ====== GÖNDERME ======
async function publishToGithub(reqId) {
    if (gh.busy) return;
    gh.busy = true;
    gh.message = { kind: "ok", html: "GitHub'a gönderiliyor…" };
    renderBuildActions(gh.lastProgress);
    try {
        const r = await ghFetch("/github/publish", { method: "POST", body: JSON.stringify({ requirement_id: reqId }) });
        gh.message = {
            kind: "ok",
            html: `${r.created ? "Yeni repo açıldı" : "Repoya yeni commit gönderildi"}: ` +
                `<a href="${escapeHtml(r.html_url)}" target="_blank" rel="noopener" class="underline">${escapeHtml(r.full_name)}</a> (${r.files} dosya)`,
        };
    } catch (e) {
        gh.message = { kind: "error", html: `GitHub'a gönderilemedi: ${escapeHtml(e.message)}` };
        if (e.status === 401) loadGithubStatus();
    } finally {
        gh.busy = false;
        if (window.refreshProgress) await refreshProgress(true);
        renderBuildActions(gh.lastProgress);
    }
}

async function logoutGithub() {
    try {
        gh.status = await ghFetch("/github/logout", { method: "POST", body: "{}" });
    } catch (e) { /* durum yeniden yüklenecek */ }
    gh.message = null;
    loadGithubStatus();
}

// ====== GİRİŞ PENCERESİ ======
function setModal(html) {
    document.getElementById("gh-modal-body").innerHTML = html;
    renderIcons();
}

function openGithubModal() {
    const modal = document.getElementById("gh-modal");
    modal.classList.remove("hidden");
    modal.classList.add("flex");
    const scope = (gh.status && gh.status.scope) || "public_repo";
    setModal(`
        <p class="text-sm text-gray-300">Üretilen projeler <strong>senin GitHub hesabında yeni bir repoya</strong> gönderilir.</p>
        <div class="mt-4 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-300 space-y-1.5">
            <p class="font-semibold flex items-center gap-1.5"><i data-lucide="shield-alert" class="w-3.5 h-3.5"></i>Verilecek izin: <span class="font-mono">${escapeHtml(scope)}</span></p>
            <p>Bu izin, hesabında herkese açık repo açmaya ve <strong>herkese açık repolarına yazmaya</strong> yetki verir; özel repolara erişmez.</p>
            <p>Panel yalnızca kendi açtığı <span class="font-mono">cm6453-…</span> repolarına yazar; mevcut repolarına dokunmaz.</p>
            <p>Token yalnızca bu bilgisayarda, panelin belleğinde durur ve 8 saatte geçersiz olur. İzni istediğin an GitHub → Settings → Applications'tan geri alabilirsin.</p>
        </div>
        <label class="mt-4 flex items-center gap-2 text-xs text-gray-300 cursor-pointer">
            <input id="gh-remember" type="checkbox" class="accent-violet-500">
            Beni hatırla (panel yeniden başlasa da 8 saat boyunca giriş açık kalsın)
        </label>
        <div class="mt-5 flex justify-end gap-2">
            <button onclick="closeGithubModal(true)" class="px-3 py-2 rounded-lg text-sm text-gray-400 hover:text-white hover:bg-surface-700">Vazgeç</button>
            <button onclick="startGithubLogin()" class="px-4 py-2 rounded-lg text-sm font-medium text-[#fff] bg-gradient-to-r from-accent-purple to-accent-blue hover:opacity-90">Giriş kodunu al</button>
        </div>`);
}

async function startGithubLogin() {
    const remember = Boolean(document.getElementById("gh-remember")?.checked);
    setModal(`<p class="text-sm text-gray-400 flex items-center gap-2"><i data-lucide="loader" class="w-4 h-4 animate-spin"></i>GitHub'dan kod alınıyor…</p>`);
    try {
        gh.status = await ghFetch("/github/login", { method: "POST", body: JSON.stringify({ remember }) });
    } catch (e) {
        return showModalError(e.message);
    }
    renderPending();
    clearInterval(gh.pollTimer);
    gh.pollTimer = setInterval(pollGithubLogin, 2000);
}

function renderPending() {
    const pending = gh.status && gh.status.pending;
    if (!pending) return;
    setModal(`
        <p class="text-sm text-gray-300">1. Aşağıdaki kodu kopyala.</p>
        <div class="mt-2 flex items-center gap-2">
            <code class="flex-1 text-center text-2xl font-bold tracking-[0.3em] font-mono py-3 rounded-lg bg-surface-900/70 border border-surface-600/60">${escapeHtml(pending.user_code)}</code>
            <button onclick="copyGithubCode()" class="px-3 py-3 rounded-lg text-xs text-gray-300 hover:text-white bg-surface-700 hover:bg-surface-600" title="Kopyala"><i data-lucide="copy" class="w-4 h-4"></i></button>
        </div>
        <p class="text-sm text-gray-300 mt-4">2. GitHub sayfasını aç, kodu gir ve <strong>Authorize</strong>'a bas.</p>
        <a href="${escapeHtml(pending.verification_uri)}" target="_blank" rel="noopener"
           class="mt-2 flex items-center justify-center gap-2 w-full px-4 py-2.5 rounded-lg text-sm font-medium text-[#fff] bg-gradient-to-r from-accent-purple to-accent-blue hover:opacity-90">
            <i data-lucide="external-link" class="w-4 h-4"></i>${escapeHtml(pending.verification_uri.replace("https://", ""))} sayfasını aç</a>
        <p class="text-xs text-gray-500 mt-4 flex items-center gap-2"><i data-lucide="loader" class="w-3.5 h-3.5 animate-spin"></i>Onay bekleniyor · kodun süresi ${fmtExpiry(pending.expires_at)} içinde doluyor</p>
        <div class="mt-4 flex justify-end">
            <button onclick="closeGithubModal(true)" class="px-3 py-2 rounded-lg text-sm text-gray-400 hover:text-white hover:bg-surface-700">Vazgeç</button>
        </div>`);
}

async function pollGithubLogin() {
    try {
        gh.status = await ghFetch("/github/status");
    } catch (e) {
        return;
    }
    if (gh.status.logged_in) {
        clearInterval(gh.pollTimer);
        closeGithubModal(false);
        gh.message = { kind: "ok", html: `GitHub'a <strong>${escapeHtml(gh.status.login)}</strong> olarak giriş yapıldı.` };
        if (gh.lastProgress) renderBuildActions(gh.lastProgress);
    } else if (!gh.status.pending) {
        clearInterval(gh.pollTimer);
        showModalError(gh.status.error || "Giriş tamamlanmadı.");
    }
}

function showModalError(message) {
    setModal(`
        <p class="text-sm text-rose-400 flex items-start gap-2"><i data-lucide="alert-triangle" class="w-4 h-4 shrink-0 mt-0.5"></i>${escapeHtml(message)}</p>
        <div class="mt-5 flex justify-end gap-2">
            <button onclick="closeGithubModal(false)" class="px-3 py-2 rounded-lg text-sm text-gray-400 hover:text-white hover:bg-surface-700">Kapat</button>
            <button onclick="openGithubModal()" class="px-4 py-2 rounded-lg text-sm font-medium text-[#fff] bg-gradient-to-r from-accent-purple to-accent-blue hover:opacity-90">Yeniden dene</button>
        </div>`);
}

async function closeGithubModal(cancel) {
    clearInterval(gh.pollTimer);
    const modal = document.getElementById("gh-modal");
    modal.classList.add("hidden");
    modal.classList.remove("flex");
    if (cancel && gh.status && gh.status.pending) {
        try { gh.status = await ghFetch("/github/cancel", { method: "POST", body: "{}" }); } catch (e) { /* önemsiz */ }
    }
    loadGithubStatus();
}

async function copyGithubCode() {
    const code = gh.status && gh.status.pending && gh.status.pending.user_code;
    if (code) {
        try { await navigator.clipboard.writeText(code); } catch (e) { /* pano izni yoksa geç */ }
    }
}

document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !document.getElementById("gh-modal").classList.contains("hidden")) closeGithubModal(true);
});
// Sistem algılanınca (control.js) ve her birkaç saniyede bir oturum durumu güncellenir
setInterval(loadGithubStatus, 30000);
