/**
 * Mock Data — Sahte veri katmanı
 * API hazır olduğunda bu dosya devre dışı bırakılabilir.
 */

const MOCK_AGENTS = [
    {
        agent_id: "agent_mahmut",
        model_name: "qwen3.5:4b (no-think)",
        skills: { reasoning: 83, context: 80, coding: 57 },
        status: "online",
        role: "Master Agent",
        icon: "crown",
        color: "purple",
        last_heartbeat: new Date(Date.now() - 5000).toISOString(),
    },
    {
        agent_id: "agent_melisa",
        model_name: "qwen2.5-coder:7b",
        skills: { coding: 79, reasoning: 73, context: 73 },
        status: "online",
        role: "Frontend Agent",
        icon: "layout",
        color: "blue",
        last_heartbeat: new Date(Date.now() - 3000).toISOString(),
        current_task: "T-001",
    },
    {
        agent_id: "agent_merve",
        model_name: "gemma3:4b",
        skills: { coding: 76, reasoning: 73, context: 73 },
        status: "online",
        role: "Backend Agent",
        icon: "server",
        color: "cyan",
        last_heartbeat: new Date(Date.now() - 5000).toISOString(),
    },
    {
        agent_id: "agent_esra",
        model_name: "qwen2.5-coder:7b",
        skills: { coding: 79, reasoning: 73, context: 73 },
        status: "busy",
        role: "Database Agent",
        icon: "database",
        color: "emerald",
        last_heartbeat: new Date(Date.now() - 8000).toISOString(),
        current_task: "T-004",
    },
    {
        agent_id: "agent_okan",
        model_name: "gemma3:4b",
        skills: { coding: 76, reasoning: 73, context: 73 },
        status: "offline",
        role: "Testing Agent",
        icon: "test-tubes",
        color: "amber",
        last_heartbeat: new Date(Date.now() - 120000).toISOString(),
    },
    {
        agent_id: "agent_turgay",
        model_name: "qwen2.5:7b",
        skills: { coding: 72, reasoning: 77, context: 73 },
        status: "online",
        role: "Scrum Master",
        icon: "clipboard-list",
        color: "purple",
        last_heartbeat: new Date(Date.now() - 4000).toISOString(),
    },
];

const MOCK_TASKS = [
    {
        task_id: "T-001",
        task_type: "frontend",
        description: "Agent durum izleme arayüzünü bağla (S2-07)",
        requirements: { coding: 80, ui_design: 75 },
        assigned_agent: "agent_melisa",
        status: "in_progress",
        created_at: new Date(Date.now() - 1800000).toISOString(),
    },
    {
        task_id: "T-002",
        task_type: "database",
        description: "Agent yetenek tablosu ve skor aktarımı (S2-01)",
        requirements: { database: 80, modeling: 75 },
        assigned_agent: "agent_esra",
        status: "done",
        created_at: new Date(Date.now() - 3600000).toISOString(),
    },
    {
        task_id: "T-003",
        task_type: "backend",
        description: "Agent status izleme backend altyapısı (S2-06)",
        requirements: { coding: 85, api_design: 80 },
        assigned_agent: "agent_merve",
        status: "done",
        created_at: new Date(Date.now() - 3200000).toISOString(),
    },
    {
        task_id: "T-004",
        task_type: "testing",
        description: "Ajan seçim ve durum testleri",
        requirements: { testing: 80, automation: 70 },
        assigned_agent: "agent_okan",
        status: "pending",
        created_at: new Date(Date.now() - 600000).toISOString(),
    },
    {
        task_id: "T-005",
        task_type: "frontend",
        description: "Dashboard sayfa iskeletini oluştur (S1-03)",
        requirements: { coding: 80, ui_design: 70 },
        assigned_agent: "agent_melisa",
        status: "done",
        created_at: new Date(Date.now() - 7200000).toISOString(),
    },
    {
        task_id: "T-006",
        task_type: "backend",
        description: "Heartbeat mekanizmasını implement et (S2-08)",
        requirements: { coding: 80, api_design: 70 },
        assigned_agent: "agent_merve",
        status: "pending",
        created_at: new Date(Date.now() - 900000).toISOString(),
    },
];

const MOCK_ACTIVITIES = [
    { time: Date.now() - 5000, type: "heartbeat", agent: "agent_mahmut", message: "Master Agent heartbeat alındı" },
    { time: Date.now() - 12000, type: "task_start", agent: "agent_melisa", message: "T-001 görevine başladı: Agent durum izleme arayüzü (S2-07)" },
    { time: Date.now() - 25000, type: "task_done", agent: "agent_merve", message: "T-003 görevi tamamlandı: Agent status backend (S2-06)" },
    { time: Date.now() - 45000, type: "task_done", agent: "agent_melisa", message: "T-005 görevi tamamlandı: Dashboard iskeleti (S1-03)" },
    { time: Date.now() - 60000, type: "agent_online", agent: "agent_esra", message: "Database Agent çevrimiçi oldu" },
    { time: Date.now() - 90000, type: "agent_online", agent: "agent_melisa", message: "agent_melisa (Frontend Agent) çevrimiçi duruma geçti" },
    { time: Date.now() - 120000, type: "agent_offline", agent: "agent_okan", message: "Testing Agent çevrimdışı oldu" },
];


