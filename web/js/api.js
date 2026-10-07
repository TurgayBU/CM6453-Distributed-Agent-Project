/**
 * API Service Layer
 * -----------------
 * Başlangıçta sahte veriyle çalışır.
 * API hazır olduğunda `USE_MOCK` flag'ini false yapın ve
 * `API_BASE_URL` değerini güncelleyin.
 */

const USE_MOCK = true;
const API_BASE_URL = "http://localhost:8000/api";

const ApiService = {
    /**
     * Tüm ajanları getir
     * @returns {Promise<Array>}
     */
    async getAgents() {
        if (USE_MOCK) {
            return new Promise((resolve) =>
                setTimeout(() => resolve([...MOCK_AGENTS]), 300)
            );
        }
        const res = await fetch(`${API_BASE_URL}/agents`);
        if (!res.ok) throw new Error(`Agents fetch failed: ${res.status}`);
        return res.json();
    },

    /**
     * Tüm görevleri getir
     * @param {string|null} statusFilter - optional status filter
     * @returns {Promise<Array>}
     */
    async getTasks(statusFilter = null) {
        if (USE_MOCK) {
            return new Promise((resolve) =>
                setTimeout(() => {
                    let tasks = [...MOCK_TASKS];
                    if (statusFilter && statusFilter !== "all") {
                        tasks = tasks.filter((t) => t.status === statusFilter);
                    }
                    resolve(tasks);
                }, 200)
            );
        }
        let url = `${API_BASE_URL}/tasks`;
        if (statusFilter && statusFilter !== "all") url += `?status=${statusFilter}`;
        const res = await fetch(url);
        if (!res.ok) throw new Error(`Tasks fetch failed: ${res.status}`);
        return res.json();
    },

    /**
     * Son aktiviteleri getir
     * @returns {Promise<Array>}
     */
    async getActivities() {
        if (USE_MOCK) {
            return new Promise((resolve) =>
                setTimeout(() => resolve([...MOCK_ACTIVITIES]), 150)
            );
        }
        const res = await fetch(`${API_BASE_URL}/activities`);
        if (!res.ok) throw new Error(`Activities fetch failed: ${res.status}`);
        return res.json();
    },

    /**
     * Yeni gereksinim gönder
     * @param {string} requirement
     * @returns {Promise<Object>}
     */
    async sendRequirement(requirement) {
        if (USE_MOCK) {
            return new Promise((resolve) =>
                setTimeout(() => resolve({ ...MOCK_FLOW_EXAMPLE, requirement }), 800)
            );
        }
        const res = await fetch(`${API_BASE_URL}/requirements`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ requirement }),
        });
        if (!res.ok) throw new Error(`Requirement send failed: ${res.status}`);
        return res.json();
    },

    /**
     * Sistem akışı verisini getir
     * @returns {Promise<Object>}
     */
    async getFlowData() {
        if (USE_MOCK) {
            return new Promise((resolve) =>
                setTimeout(() => resolve({ ...MOCK_FLOW_EXAMPLE }), 400)
            );
        }
        const res = await fetch(`${API_BASE_URL}/flow`);
        if (!res.ok) throw new Error(`Flow fetch failed: ${res.status}`);
        return res.json();
    },
};
