/**
 * API Service Layer (Sprint 2 - S2-07)
 * -----------------------------------
 * Gerçek Agent Durum API'sine bağlanır.
 * Sunucuya ulaşılamazsa akıllı fallback (mock veri) devreye girer.
 */

// Varsayılan olarak gerçek API'ye bağlan (S2-07 gereksinimi)
let USE_MOCK = false;

// Sunucu aynı porttaysa (8000) göreli /api, Live Server / 8080'deyse http://localhost:8000/api
const API_BASE_URL = (typeof window !== "undefined" && window.location.origin && window.location.origin.startsWith("http"))
    ? (window.location.port === "8000" ? "/api" : "http://localhost:8000/api")
    : "http://localhost:8000/api";

const ApiService = {
    _isConnected: false,
    _lastError: null,
    _onConnectionChange: null,

    isMockMode() {
        return USE_MOCK;
    },

    setMockMode(enableMock) {
        USE_MOCK = Boolean(enableMock);
        this._notifyConnectionChange();
    },

    isConnected() {
        return this._isConnected && !USE_MOCK;
    },

    onConnectionChange(callback) {
        this._onConnectionChange = callback;
    },

    _notifyConnectionChange() {
        if (typeof this._onConnectionChange === "function") {
            this._onConnectionChange({
                isMock: USE_MOCK,
                isConnected: this._isConnected,
                lastError: this._lastError,
                baseUrl: API_BASE_URL,
            });
        }
    },

    /**
     * Tüm ajanları ve anlık durumlarını getirir
     * @returns {Promise<Array>}
     */
    async getAgents() {
        if (USE_MOCK) {
            this._isConnected = false;
            this._notifyConnectionChange();
            return new Promise((resolve) =>
                setTimeout(() => resolve(JSON.parse(JSON.stringify(MOCK_AGENTS))), 150)
            );
        }

        try {
            const controller = new AbortController();
            const timeoutId = setTimeout(() => controller.abort(), 4000);
            const res = await fetch(`${API_BASE_URL}/agents`, {
                signal: controller.signal,
                headers: { "Accept": "application/json" }
            });
            clearTimeout(timeoutId);

            if (!res.ok) throw new Error(`API yanıt vermedi: HTTP ${res.status}`);
            const data = await res.json();
            this._isConnected = true;
            this._lastError = null;
            this._notifyConnectionChange();
            return data;
        } catch (err) {
            console.warn("Gerçek Agent API'sine bağlanılamadı, mock veriye dönülüyor:", err.message);
            this._isConnected = false;
            this._lastError = err.message;
            this._notifyConnectionChange();
            // Kesintisiz çalışma için mock veriye geç
            return JSON.parse(JSON.stringify(MOCK_AGENTS));
        }
    },

    /**
     * Ajanların durumunu backend üzerinden anlık yeniler
     * @returns {Promise<Array>}
     */
    async refreshAgents() {
        if (USE_MOCK || !this._isConnected) {
            return this.getAgents();
        }

        try {
            const res = await fetch(`${API_BASE_URL}/agents/refresh`, {
                method: "POST",
                headers: { "Content-Type": "application/json" }
            });
            if (!res.ok) throw new Error(`Yenileme başarısız: HTTP ${res.status}`);
            const data = await res.json();
            return data.agents || data;
        } catch (err) {
            console.warn("Ajan yenileme hatası:", err);
            return this.getAgents();
        }
    },

    /**
     * Belirli bir ajanın anlık durumunu günceller (online / busy / offline)
     * @param {string} agentName
     * @param {"online"|"busy"|"offline"} status
     * @returns {Promise<Object>}
     */
    async updateAgentStatus(agentName, status) {
        if (USE_MOCK || !this._isConnected) {
            const agent = MOCK_AGENTS.find(
                (a) => a.agent_id === agentName || a.role === agentName || a.agent_name === agentName
            );
            if (agent) {
                agent.status = status;
                agent.last_heartbeat = status === "offline" ? null : new Date().toISOString();
            }
            return { status: "ok", agent_name: agentName, new_status: status };
        }

        const res = await fetch(`${API_BASE_URL}/agents/status`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ agent_name: agentName, status: status })
        });
        if (!res.ok) {
            const errData = await res.json().catch(() => ({}));
            throw new Error(errData.error || `Durum güncellenemedi: HTTP ${res.status}`);
        }
        return res.json();
    },

    /**
     * Tüm görevleri getir
     * @param {string|null} statusFilter - optional status filter
     * @returns {Promise<Array>}
     */
    async getTasks(statusFilter = null) {
        if (USE_MOCK || !this._isConnected) {
            let tasks = JSON.parse(JSON.stringify(MOCK_TASKS));
            if (statusFilter && statusFilter !== "all") {
                tasks = tasks.filter((t) => t.status === statusFilter);
            }
            return tasks;
        }

        try {
            let url = `${API_BASE_URL}/tasks`;
            if (statusFilter && statusFilter !== "all") url += `?status=${statusFilter}`;
            const res = await fetch(url);
            if (!res.ok) throw new Error(`Tasks fetch failed: ${res.status}`);
            return await res.json();
        } catch (err) {
            let tasks = JSON.parse(JSON.stringify(MOCK_TASKS));
            if (statusFilter && statusFilter !== "all") {
                tasks = tasks.filter((t) => t.status === statusFilter);
            }
            return tasks;
        }
    },

    /**
     * Son aktiviteleri getir
     * @returns {Promise<Array>}
     */
    async getActivities() {
        if (USE_MOCK || !this._isConnected) {
            return JSON.parse(JSON.stringify(MOCK_ACTIVITIES));
        }

        try {
            const res = await fetch(`${API_BASE_URL}/activities`);
            if (!res.ok) throw new Error(`Activities fetch failed: ${res.status}`);
            return await res.json();
        } catch (err) {
            return JSON.parse(JSON.stringify(MOCK_ACTIVITIES));
        }
    },

    /**
     * API sağlık kontrolü
     */
    async checkHealth() {
        try {
            const res = await fetch(`${API_BASE_URL}/health`);
            return res.ok;
        } catch {
            return false;
        }
    }
};
