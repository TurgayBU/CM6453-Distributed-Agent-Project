# CM6453-Distributed-Agent-Project

CM6453 Software Processes Term Project — Dağıtık Ajan Sistemi

## 🏗 Proje Yapısı

```
CM6453-Distributed-Agent-Project/
├── master-agent/       # Master Agent — Görev ayrıştırma ve koordinasyon
├── worker-agents/      # Worker Agent'lar
│   ├── frontend-agent/
│   ├── backend-agent/
│   ├── database-agent/
│   ├── testing-agent/
│   └── integration-agent/
├── shared/             # Ortak modeller ve konfigürasyon
├── web/                # 🌐 Web Dashboard (Frontend S1-03)
├── docs/               # Mimari ve sprint raporları
└── tests/              # Testler
```

## 🌐 Web Dashboard

Ajanların durumunu ve sistem akışını (Gereksinim → Master Agent → Alt Görevler) gösteren interaktif panel.

- **Teknoloji**: HTML + Tailwind CSS v4 + Vanilla JS
- **Sahte Veri**: API hazır olmadan tam çalışır
- **Responsive**: Masaüstü ve mobilde düzgün görünür

Detaylar için: [`web/README.md`](web/README.md)

```bash
# Çalıştırmak için:
cd web && python3 -m http.server 8080
```

## 📐 Mimari

Detaylar için: [`docs/architecture.md`](docs/architecture.md)

```
User → Master Agent → Task Queue (Redis) → Worker Agents
```

## 🗓 Sprint Planı

| Sprint | Konu | Süre |
|--------|------|------|
| 1 | Temel Altyapı + Gereksinimler | 2 hafta |
| 2 | Ajan Yönetimi | 2 hafta |
| 3 | Dağıtık Geliştirme | 2 hafta |
| 4 | Entegrasyon + Test | 2 hafta |
| 5 | Final + Demo | 2 hafta |

## 📄 Lisans

MIT License
