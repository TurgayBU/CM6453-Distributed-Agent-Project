# CM6453-Distributed-Agent-Project

CM6453 Software Processes Term Project — Dağıtık Ajan Sistemi

Bir Master Agent, yazılım gereksinimini alt görevlere böler ve her görevi, yetenekleri ölçülmüş yerel LLM ajanları (frontend, backend, database, testing) arasından en uygun olana ağ üzerinden gönderir.

## 🗓 Sprint Durumu

| Sprint | Konu | Durum | Rapor |
|--------|------|-------|-------|
| 1 | Temel Altyapı + Gereksinimler | ✅ Tamamlandı | [Sprint 1 Report](docs/sprint-reports/Sprint%201%20Report%20(EN).md) |
| 2 | Ajan Yönetimi | ✅ Tamamlandı | [Sprint 2 Report](docs/sprint-reports/Sprint%202%20Report%20(EN).md) |
| 3 | Dağıtık Geliştirme | ⏳ Sıradaki | — |
| 4 | Entegrasyon + Test | — | — |
| 5 | Final + Demo | — | — |

## 🏗 Proje Yapısı

```
CM6453-Distributed-Agent-Project/
├── master-agent/          # Görev bölme, ajan seçimi, dağıtım, durum takibi
├── worker-agents/
│   ├── common/            # Her ajanın çalıştırdığı HTTP sunucusu (S2-08)
│   ├── run_local_agents.py# 4 ajanı tek bilgisayarda başlatır (demo)
│   ├── frontend-agent/
│   ├── backend-agent/
│   ├── database-agent/    # SQLite şeması, yetenek puanları, migration'lar
│   ├── testing-agent/
│   └── integration-agent/ # Sprint 4
├── shared/                # Ortak modeller, config, mesaj protokolü
├── requirements-service/  # Gereksinim formu + izleme paneli REST API'si
├── web/                   # 🌐 İzleme paneli (dashboard)
├── model_eval/            # Yerel LLM yetenek ölçümü (S2-02)
├── docs/                  # Mimari, sprint raporları, kart açıklamaları
└── tests/                 # pytest testleri
```

## 🚀 Hızlı Başlangıç

```bash
python3 -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Testler (Ollama gerekmez)
python3 -m pytest -q

# Uçtan uca demo
cd worker-agents/database-agent/db
python3 init_db.py && python3 seed_agents.py && python3 import_model_scores.py
cd ../../..
python3 worker-agents/run_local_agents.py              # terminal 1: 4 ajan
python3 requirements-service/server.py                 # terminal 2: http://localhost:8000/index.html
python3 master-agent/main.py --mock --dispatch http "Online kütüphane sistemi"   # terminal 3
```

`--mock` Ollama olmadan sabit 4 görev üretir; gerçek LLM için kaldırın (`config.MASTER_MODEL` yüklü olmalı).

## 📐 Mimari

```
Kullanıcı → Master Agent → (görev sınıflandırma, ajan seçimi) → HTTP → Worker Agent'lar
                 │                                                  │
                 └──────────── SQLite (görevler, yönlendirme, ajan durumları) ◀── heartbeat
```

- Ayrıntılar: [`docs/architecture.md`](docs/architecture.md)
- Sprint 2 kart kart açıklama ve demo: [`docs/sprint-2-implementation.md`](docs/sprint-2-implementation.md)
- Ekip bilgisayarlarını Tailscale ile bağlama: ajan adresleri `shared/config.py` → `AGENT_ENDPOINTS`

## 🧩 Bileşenler

| Klasör | Ne yapar | Ayrıntı |
|--------|----------|---------|
| `master-agent/` | Gereksinimi alır, böler, ajan seçer, gönderir, DB'ye yazar | [README](master-agent/README.md) |
| `worker-agents/` | Ajan sunucusu ve ajan rolleri | [README](worker-agents/README.md) |
| `worker-agents/database-agent/` | SQLite şeması, yetenek profilleri | [README](worker-agents/database-agent/README.md) |
| `shared/` | `models.py`, `config.py`, `protocol.py` | [README](shared/README.md) |
| `requirements-service/` | Gereksinim → prompt hattı, panel API'si | [README](requirements-service/README.md) |
| `web/` | İzleme paneli | [README](web/README.md) |
| `model_eval/` | Model yetenek testleri | [README](model_eval/README.md) |
| `tests/` | Test altyapısı | [README](tests/README.md) |

## 📄 Lisans

MIT License
