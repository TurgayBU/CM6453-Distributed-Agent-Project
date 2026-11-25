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
│   ├── run_local_agents.py# worker ajanları tek bilgisayarda başlatır (demo)
│   ├── frontend-agent/
│   ├── backend-agent/
│   ├── database-agent/    # SQLite şeması, yetenek puanları, migration'lar
│   ├── testing-agent/
│   ├── integration-agent/ # S4-02: dosyalar birbirine uyuyor mu, integration/report.md
│   └── review-agent/      # S4-04: kod incelemesi (güvenlik, hata yönetimi), review/<adım>.md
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

python3 start.py
```

`start.py` her şeyi tek komutla ayağa kaldırır ve tarayıcıda paneli açar (http://localhost:8000):

1. Veritabanı yoksa kurar (tablolar, ajanlar, ölçülmüş model puanları)
2. Bu bilgisayardaki 4 worker ajanı başlatır
3. Ajanları 2 saniyede bir yoklar (heartbeat)

Sonrası panelden yapılır, terminali takip etmek gerekmez:

- **Görev Ver:** gereksinimi yaz, "Görevleri dağıt"a bas. Her alt görevin hangi ajana gittiğini, ajanın skorunu ve kabul/ret sonucunu görürsün.
- **Mesaj Akışı:** Master ile ajanlar arasındaki her mesaj (`TASK_ASSIGN`, `TASK_ACK`, `HEARTBEAT`) canlı akar.
- **Ajan kartları:** her ajanı **Açık / Kapalı** yapabilirsin; kapalı ajana görev gitmediğini görürsün.
- **Demo'yu sıfırla:** ajan kuyruklarını ve görev geçmişini temizler.
- **Sahte LLM / Ollama:** sahte LLM Ollama olmadan sabit 4 görev üretir; Ollama açıksa gerçek LLM seçilebilir (`config.MASTER_MODEL`).

| Seçenek | Ne yapar |
|---------|----------|
| `--fresh` | Veritabanını silip sıfırdan kurar |
| `--port 8080` | Paneli başka portta açar |
| `--host 0.0.0.0` | Paneli ekipteki diğer bilgisayarlara (Tailscale) açar |
| `--ekip` | Ekip modunda açar (panelin sağ üstündeki **Ekip** düğmesiyle aynı): görevler ekip arkadaşlarının "Ekibe katıl" ile eklediği bilgisayarlarda çalışır |
| `--tailscale` | (eski yöntem) Ajanlar ekip arkadaşlarının bilgisayarında çalışır (`config.TAILSCALE_ENDPOINTS`); panel otomatik `0.0.0.0`'da açılır ve her ajan sahibinin çalıştıracağı komutu yazdırır |
| `--no-browser` | Tarayıcıyı otomatik açmaz |

**Ekip modu (önerilen):** Her ekip arkadaşı projeyi kendi bilgisayarında `python3 start.py` ile açar, paneldeki **Ekibe katıl** kartında Tailscale IP'sini ve cihaz adını görür, Ollama'daki modellerinden birini seçip **Aktif et**'e basar. Master'ın panelinde (sağ üstte **Ekip** seçili) bilgisayarı birkaç saniye içinde belirir. Master Agent gereksinimi böler ve her alt görevi o an boşta olan, modeli o işe en uygun bilgisayara verir; boşta bilgisayar yoksa görev sırada bekler, bağlantısı kopan bilgisayarın görevi başka bilgisayara geçer. Bağlantıyı katılan bilgisayar açar ("iş var mı?" diye sorar), bu yüzden WSL/güvenlik duvarı ayarı gerekmez.

Eski yöntem, sabit ajan adresleriyle: `python3 join.py` (ajanı Tailscale adresinden bulur, WSL/Ollama/model/panel ayarlarını kontrol eder ve başlatır; `--kisayol` masaüstüne çift tıklanan kısayol koyar).

Ajan adresleri `shared/config.py`'den okunur: varsayılan `AGENT_ENDPOINTS` (hepsi `localhost`, tek bilgisayar), `--tailscale` ile `TAILSCALE_ENDPOINTS`. `localhost` olanlar bu bilgisayarda başlatılır; diğerleri uzak ajan olarak izlenir. Dağıtık kurulum: [`docs/tailscale-setup.md`](docs/tailscale-setup.md)

Testler (Ollama gerekmez): `python3 -m pytest -q`

### Üretilen proje ve GitHub

Ajanların ürettiği dosyalar her sonuç geldikçe `projects/<gereksinim-no>/` klasörüne yazılır (git'e girmez): `database/schema.sql`, `backend/app.py`, `frontend/index.html`, `testing/test_app.py`, bir `README.md` ve uygulamayı başlatan `run.py`. Yapım kartında:

- **Projeyi indir (.zip):** klasörün tamamı.
- **GitHub ile giriş yap → GitHub'a gönder:** proje, giriş yapan kullanıcının kendi hesabında **yeni** bir `cm6453-…` reposuna tek commit olarak gider. Aynı yapım tekrar gönderilirse aynı repoya yeni commit gider.
  - Giriş GitHub'ın "device flow"u ile yapılır: panel bir kod gösterir, kod `github.com/login/device` sayfasında girilir. İzin: `public_repo`.
  - Token yalnızca paneli çalıştıran bilgisayarın belleğinde durur ve 8 saatte geçersiz olur. "Beni hatırla" seçilirse `~/.cm6453/github.json` dosyasına (yalnızca kullanıcıya açık) yazılır.
  - Kullanıcının mevcut repolarına yazılmaz: yalnızca panelin açıp kaydettiği repoya yazılır, ad çakışırsa `-2`, `-3` eklenir.
  - GitHub adresleri yalnızca paneli çalıştıran bilgisayardan ve panelin kendi sayfasından kullanılabilir (Tailscale'deki başka bir bilgisayar ya da başka bir web sitesi kullanamaz).
  - OAuth uygulamasının Client ID'si `shared/config.py` → `GITHUB_CLIENT_ID` (gizli değildir; client secret kullanılmaz).

## 📐 Mimari

```
Kullanıcı → Master Agent → (görev sınıflandırma, ajan seçimi) → HTTP → Worker Agent'lar
                 │                                                  │
                 └──────────── SQLite (görevler, yönlendirme, ajan durumları) ◀── heartbeat
```

- Ayrıntılar: [`docs/architecture.md`](docs/architecture.md)
- Sprint 2 kart kart açıklama ve demo: [`docs/sprint-2-implementation.md`](docs/sprint-2-implementation.md)
- Ekip bilgisayarlarını Tailscale ile bağlama: [`docs/tailscale-setup.md`](docs/tailscale-setup.md)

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
