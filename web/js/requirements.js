/**
 * Gereksinim Yükleme sayfası (S1-04)
 * ----------------------------------
 * Formu requirements-service'e gönderir, dönen 4 adımlı prompt hattını gösterir.
 * Sunucu: python requirements-service/server.py  →  http://localhost:8000/requirements.html
 */

// Sayfa requirements-service tarafından sunuluyorsa aynı kökü, değilse (file:// veya
// başka bir port) varsayılan servis adresini kullan.
const REQ_API_BASE = location.port === "8000" ? "/api" : "http://localhost:8000/api";

const LIMITS = { name: [3, 120], description: [30, 50000], tech: 200, notes: 5000 };
const STAGE_STYLE = {
    database: "bg-emerald-500/15 text-emerald-400",
    backend: "bg-cyan-500/15 text-cyan-400",
    frontend: "bg-blue-500/15 text-blue-400",
    integration: "bg-rose-500/15 text-rose-400",
};
const STAGE_LABEL = { database: "Database", backend: "Backend", frontend: "Frontend", integration: "Integration" };

let lastPipeline = null;

const $ = (id) => document.getElementById(id);

function renderIcons() {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
        try { window.lucide.createIcons(); } catch (e) { console.warn(e); }
    }
}

// ====== API ======
async function apiRequest(path, options = {}) {
    let res;
    try {
        res = await fetch(REQ_API_BASE + path, {
            headers: { "Content-Type": "application/json" },
            ...options,
        });
    } catch (e) {
        throw new Error(
            "Requirement Service'e ulaşılamadı. Proje kökünde `python3 requirements-service/server.py` komutunu çalıştırın ve " +
            "terminali açık bırakın. Kontrol: http://localhost:8000/api/health adresi {\"status\": \"ok\"} göstermeli."
        );
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
        const err = new Error(data.error || `Sunucu hatası (${res.status})`);
        err.fields = data.fields || {};
        throw err;
    }
    return data;
}

// ====== Doğrulama (sunucudaki kurallarla aynı) ======
function readForm() {
    const v = (id) => $(id).value.trim();
    return {
        name: v("name"),
        description: v("description"),
        database_tech: v("database_tech"),
        backend_tech: v("backend_tech"),
        frontend_tech: v("frontend_tech"),
        notes: v("notes"),
    };
}

function validate(data) {
    const errors = {};
    const [nMin, nMax] = LIMITS.name;
    const [dMin, dMax] = LIMITS.description;
    if (data.name.length < nMin || data.name.length > nMax) errors.name = `Proje adı ${nMin}-${nMax} karakter olmalı`;
    if (data.description.length < dMin) errors.description = `Açıklama en az ${dMin} karakter olmalı`;
    else if (data.description.length > dMax) errors.description = `Açıklama en fazla ${dMax} karakter olabilir`;
    for (const k of ["database_tech", "backend_tech", "frontend_tech"]) {
        if (data[k].length > LIMITS.tech) errors[k] = `En fazla ${LIMITS.tech} karakter`;
    }
    if (data.notes.length > LIMITS.notes) errors.notes = `En fazla ${LIMITS.notes} karakter`;
    return errors;
}

function showFieldErrors(errors) {
    document.querySelectorAll(".field-error").forEach((el) => {
        const msg = errors[el.dataset.for];
        el.textContent = msg || "";
        el.classList.toggle("hidden", !msg);
        $(el.dataset.for)?.classList.toggle("field-invalid", Boolean(msg));
    });
    const first = Object.keys(errors)[0];
    if (first && $(first)) $(first).focus();
}

function showAlert(message) {
    const el = $("form-alert");
    el.textContent = message || "";
    el.classList.toggle("hidden", !message);
}

function setLoading(on) {
    const btn = $("submit-btn");
    btn.disabled = on;
    btn.querySelector("span").textContent = on ? "Üretiliyor..." : "Prompt'ları üret";
}

// ====== Sonuç ======
function renderPipeline(pipeline) {
    lastPipeline = pipeline;
    $("result-id").textContent = pipeline.requirement_id;
    const container = $("steps");
    container.replaceChildren();
    const tpl = $("step-template");

    for (const step of pipeline.steps) {
        const node = tpl.content.cloneNode(true);
        const el = (name) => node.querySelector(`[data-el="${name}"]`);

        const num = el("num");
        num.textContent = step.step;
        num.className += " " + (STAGE_STYLE[step.stage] || "bg-surface-600 text-gray-300");
        el("agent").textContent = `${STAGE_LABEL[step.stage] || step.stage} · ${step.agent}`;
        el("expected").textContent = step.expected_output;
        el("deps").textContent = step.depends_on.length
            ? "Girdi: " + step.depends_on.map((d) => STAGE_LABEL[d] || d).join(", ")
            : "İlk adım";
        el("length").textContent = `${step.prompt.length.toLocaleString("tr-TR")} karakter`;
        el("prompt").textContent = step.prompt;

        const copyBtn = el("copy");
        copyBtn.addEventListener("click", async () => {
            try {
                await navigator.clipboard.writeText(step.prompt);
                copyBtn.textContent = "Kopyalandı";
            } catch {
                copyBtn.textContent = "Kopyalanamadı";
            }
            setTimeout(() => (copyBtn.textContent = "Kopyala"), 1500);
        });
        container.appendChild(node);
    }

    $("result").classList.remove("hidden");
    $("result").scrollIntoView({ behavior: "smooth", block: "start" });
}

function downloadJson() {
    if (!lastPipeline) return;
    const blob = new Blob([JSON.stringify(lastPipeline, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${lastPipeline.requirement_id}.json`;
    a.click();
    URL.revokeObjectURL(a.href);
}

// ====== Geçmiş ======
async function loadHistory() {
    const list = $("history");
    try {
        const items = await apiRequest("/prompts");
        list.replaceChildren();
        if (!items.length) {
            const li = document.createElement("li");
            li.className = "py-2 text-gray-500 text-xs";
            li.textContent = "Henüz kayıt yok.";
            list.appendChild(li);
            return;
        }
        for (const item of items.slice(0, 10)) {
            const li = document.createElement("li");
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "w-full text-left py-2 flex justify-between gap-3 hover:text-accent-purple";
            const name = document.createElement("span");
            name.className = "truncate";
            name.textContent = item.name || item.requirement_id;
            const date = document.createElement("span");
            date.className = "text-[11px] text-gray-500 shrink-0";
            date.textContent = item.created_at ? new Date(item.created_at).toLocaleString("tr-TR") : "";
            btn.append(name, date);
            btn.addEventListener("click", async () => {
                try { renderPipeline(await apiRequest(`/prompts/${encodeURIComponent(item.requirement_id)}`)); }
                catch (e) { showAlert(e.message); }
            });
            li.appendChild(btn);
            list.appendChild(li);
        }
    } catch (e) {
        list.replaceChildren();
        const li = document.createElement("li");
        li.className = "py-2 text-xs text-amber-300";
        li.textContent = e.message;
        list.appendChild(li);
    }
}

// ====== Olaylar ======
async function onSubmit(event) {
    event.preventDefault();
    showAlert("");
    const data = readForm();
    const errors = validate(data);
    showFieldErrors(errors);
    if (Object.keys(errors).length) return;

    setLoading(true);
    try {
        const pipeline = await apiRequest("/prompts", { method: "POST", body: JSON.stringify(data) });
        renderPipeline(pipeline);
        loadHistory();
    } catch (e) {
        if (e.fields && Object.keys(e.fields).length) showFieldErrors(e.fields);
        showAlert(e.message);
    } finally {
        setLoading(false);
    }
}

function onFileSelected(event) {
    const file = event.target.files[0];
    if (!file) return;
    if (file.size > 200_000) {
        showAlert("Dosya çok büyük (en fazla ~200 KB metin).");
        return;
    }
    const reader = new FileReader();
    reader.onload = () => {
        $("description").value = String(reader.result).slice(0, LIMITS.description[1]);
        updateCharCount();
        if (!$("name").value.trim()) $("name").value = file.name.replace(/\.(txt|md)$/i, "");
    };
    reader.onerror = () => showAlert("Dosya okunamadı.");
    reader.readAsText(file, "utf-8");
    event.target.value = "";
}

function updateCharCount() {
    $("char-count").textContent = `${$("description").value.length} / ${LIMITS.description[1]}`;
}

// index.html içinde (iframe) açıldıysa kendi başlığını gizle ve yüksekliğini bildir
const IS_EMBEDDED = window.self !== window.top;

function setupEmbedding() {
    if (!IS_EMBEDDED) return;
    document.getElementById("standalone-header")?.remove();
    document.body.style.minHeight = "0";
    document.querySelector("main").classList.remove("max-w-5xl", "px-4", "sm:px-6", "py-6", "sm:py-8");
    const post = () => window.parent.postMessage(
        { type: "requirements:height", height: document.documentElement.scrollHeight }, "*");
    new ResizeObserver(post).observe(document.body);
    post();
}

document.addEventListener("DOMContentLoaded", () => {
    setupEmbedding();
    renderIcons();
    $("requirement-form").addEventListener("submit", onSubmit);
    $("requirement-form").addEventListener("reset", () => {
        showFieldErrors({});
        showAlert("");
        setTimeout(updateCharCount, 0);
    });
    $("description").addEventListener("input", updateCharCount);
    $("file-input").addEventListener("change", onFileSelected);
    $("download-btn").addEventListener("click", downloadJson);
    $("history-refresh").addEventListener("click", loadHistory);
    loadHistory();
});
