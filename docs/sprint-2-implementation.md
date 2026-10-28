# Sprint 2 — Kart Kart Ne Yapıldı?

Bu belge Sprint 2'nin sekiz kartının kodda nerede olduğunu, nasıl çalıştığını ve sunumda nasıl anlatılabileceğini özetler. Her kartın altında "Sunumda anlatırken" kısmı, o kartı anlatacak kişinin bilmesi gereken asıl fikri verir.

## Uçtan uca akış

```
Gereksinim metni
   │  master_agent.receive_requirement()          (S1-05)
   ▼
Alt görevler + yetenek ağırlıkları
   │  task_breakdown.break_down()                 (S2-03)
   ▼
Ajan durumları yenilenir  ── GET /heartbeat ──▶  worker ajanlar   (S2-06, S2-08)
   │  agent_status.refresh_all()
   ▼
Adaylar DB'den okunur (ölçülmüş puanlar)          (S2-01, S2-02)
   │  agent_registry.load_worker_agents()
   ▼
Her görev için en uygun ajan seçilir              (S2-04)
   │  agent_selector.select_agent(weights=...)
   ▼
Görev ajana gönderilir  ── POST /task (TASK_ASSIGN) ──▶ ajan
   │  agent_client.HttpAgentClient          ◀── TASK_ACK (kabul/ret)    (S2-05, S2-08)
   ▼
requirements / tasks / task_routing tablolarına yazılır, ajan "busy" olur   (S2-05)
   ▼
Web paneli /api/agents ve /api/tasks ile canlı gösterir                    (S2-07)
```

Hepsini birleştiren dosya: `master-agent/distribution.py` → `distribute()`.

---

## S2-01 — Agent capability profile şeması / DB

- **Dosyalar:** `worker-agents/database-agent/db/schema.sql`, `capability_repository.py`, `migrate_capabilities.py`, `migrate_agent_roles.py`, `import_model_scores.py`
- **Ne yapıyor:** `agents` tablosuna her ajan için `model_name`, `coding_score`, `reasoning_score`, `context_score`, `evaluated_at` alanları eklendi. `import_model_scores.py`, S2-02'nin ölçüm sonuçlarını (`model_eval_zor_sonuclari.json`) ajanlara yazar.
- **Bu sprintte eklenen:** `seed_agents.py` — boş veritabanında ajan satırlarını (ad + kategori) oluşturur, böylece kurulum sıfırdan yapılabilir.
- **Sunumda anlatırken:** "Ajan seçimi tahmine değil ölçüme dayanıyor; her ajanın modelinin test puanı veritabanında duruyor."

## S2-02 — Model capability evaluation

- **Dosyalar:** `model_eval/model_eval.py`, `model_eval/model_eval_zor.py`
- **Ne yapıyor:** Yerel Ollama modellerini üç başlıkta puanlar: **coding** (6 programlama görevi, üretilen kod gerçekten çalıştırılıp test edilir), **reasoning** (görev planı üretme + ajan atama bulmacası), **context** (uzun bir belgedeki güncel kararları ve tuzak cevapları ayırt etme). Sonuç 0-100 puan olarak JSON'a yazılır.
- **Sunumda anlatırken:** "Kolay testte bütün modeller aynı puanı aldığı için (tavan etkisi) zor test yazdık; kısmi puan ve tuzak cevaplar modelleri birbirinden ayırdı."

## S2-03 — Task classification

- **Dosyalar:** `master-agent/task_breakdown.py`, `master-agent/prompts.py`
- **Ne yapıyor:** LLM gereksinimi 4 kategoriye (frontend, backend, database, testing) böler ve her alt görev için **yetenek ağırlıklarını** üretir, ör. `{"coding": 0.7, "reasoning": 0.2, "context": 0.1}`. Ağırlıkların toplamı 1 olmalı; bozuk çıktı 3 kez yeniden denenir.
- **Sunumda anlatırken:** "Görev sınıflandırması iki şey üretir: görevin kategorisi (hangi ajan tipi) ve hangi yeteneğe ne kadar ihtiyaç duyduğu (ajanlar arasında nasıl seçim yapılacağı)."

## S2-04 — Agent selection algorithm

- **Dosya:** `master-agent/agent_selector.py`
- **Ne yapıyor:** Ele → Puanla → Sırala → Seç.
  - **Ele:** kategorisi uymayan, `online` olmayan, puanı eksik/geçersiz ajanlar elenir.
  - **Puanla:** ajan puanlarının ağırlıklı toplamı. Bu sprintte S2-03 ile bağlandı: görev kendi ağırlıklarını getirirse (`weights=`) doğrudan onlar kullanılır; getirmezse baskın yetenek 0.70, diğerleri 0.15.
  - **Sırala / Seç:** en yüksek puan; eşitlikte ada göre alfabetik (deterministik).
  - Uygun ajan yoksa hata fırlatmaz, `agent_id=None` ve gerekçe döner.
- **Örnek:** backend görevi `reasoning` ağırlıklıysa (`0.2 / 0.7 / 0.1`) reasoning'i 95 olan ajan, coding'i 95 olan ajana tercih edilir (`tests/test_distribution.py::test_selector_s2_03_agirliklarini_kullanir`).

## S2-05 — Gerçek görev dağıtımı

- **Dosyalar:** `master-agent/distribution.py`, `agent_client.py`, `agent_registry.py`, `dispatcher.py`, `main.py`
- **Ne yapıyor:** Sprint 1'de görevler sahte (`mock_send`) gönderiliyordu ve ajan listesi kodda sabitti. Artık:
  1. Adaylar veritabanından, gerçek ölçüm puanlarıyla okunur (`agent_registry.py`).
  2. Görev, seçilen ajanın adresine HTTP ile gerçekten gönderilir (`agent_client.py`). Ajan reddederse veya ulaşılamazsa hata sebebi kaydedilir.
  3. Her çalıştırma `requirements`, `tasks`, `task_routing` tablolarına yazılır; görevi alan ajan `busy` olur.
- **Ajan adresleri:** `shared/config.py` → `AGENT_ENDPOINTS`. Tek bilgisayarda demo için `localhost`; ekipte her ajan kendi bilgisayarındaysa o kişinin Tailscale IP'si yazılır.
- **Sunumda anlatırken:** "Master Agent artık ajanlara gerçek ağ üzerinden görev yolluyor, ajanın kabul edip etmediğini dinliyor ve her şeyi veritabanına kaydediyor. Kapalı veya meşgul ajana görev gitmiyor."

## S2-06 — Agent status monitoring (backend)

- **Dosya:** `master-agent/agent_status.py`
- **Ne yapıyor:** Her ajanın `GET /heartbeat` adresini yoklar; cevap yoksa `offline`. Bu sprintte S2-08 ile hizalandı: ajan heartbeat mesajında `busy` derse veritabanına `busy` yazılır.

## S2-07 — Agent status monitoring (frontend)

- **Dosyalar:** `web/index.html`, `web/js/api.js`, `web/js/app.js`, `requirements-service/server.py`
- **Ne yapıyor:** Panel `GET /api/agents`, `/api/tasks`, `/api/activities` ile veritabanındaki gerçek ajan durumlarını ve görevleri gösterir. Sunucuya ulaşılamazsa mock veriye düşer.
- **Not:** Bu iş `web` dalındaydı, bu sprintte ana koda birleştirildi.

## S2-08 — Agent communication protocol / heartbeat

- **Dosyalar:** `shared/protocol.py`, `worker-agents/common/agent_server.py`, `worker-agents/run_local_agents.py`
- **Mesajlar (hepsi JSON, `type` + `protocol_version` içerir):**

| Mesaj | Yön | Nerede |
| --- | --- | --- |
| `TASK_ASSIGN` | Master → Ajan | `POST /task` gövdesi |
| `TASK_ACK` | Ajan → Master | `/task` yanıtı (`accepted`, `reason`) |
| `HEARTBEAT` | Ajan → Master | `GET /heartbeat` yanıtı (`online` / `busy`, elindeki görev) |
| `TASK_RESULT` | Ajan → Master | Sprint 3'te, görev çalıştırılınca |

- **Ajan sunucusu:** görevi doğrular, kategori uymuyorsa veya kuyruk doluysa reddeder (HTTP 409), kabul ederse kuyruğa alır (HTTP 202) ve heartbeat'te `busy` bildirir. `--master-url` verilirse durumunu düzenli olarak panele de bildirir.
- **Sınır:** Ajanın görevi LLM ile gerçekten çalıştırması Sprint 3 kapsamında ("Agents execute programming tasks"). Bu sprintte ajan görevi alır, kuyruğa koyar ve meşgul görünür; `POST /tasks/clear` kuyruğu boşaltır.

---

## Demo: sunumda canlı çalıştırma

**En kolay yol:** proje kökünde `python3 start.py`. Veritabanı, 4 ajan ve panel tek komutla açılır; görev verme, ajanı açıp kapatma ve mesaj akışı panelden yapılır.

Parçaları ayrı ayrı çalıştırmak isterseniz, proje kökünde sırayla:

```bash
# 1) Veritabanı (bir kez)
cd worker-agents/database-agent/db
python init_db.py && python seed_agents.py && python import_model_scores.py
cd ../../..

# 2) Dört worker ajanı başlat (ayrı terminal)
python worker-agents/run_local_agents.py

# 3) İzleme paneli (ayrı terminal) -> http://localhost:8000/index.html
python requirements-service/server.py

# 4) Master Agent: gereksinimi böl ve gerçek ajanlara dağıt
python master-agent/main.py --mock --dispatch http "Online kütüphane sistemi: üyeler kitap arayıp ödünç alabilsin"
```

`--mock` Ollama olmadan sabit 4 görev üretir. Gerçek LLM ile denemek için `--mock`'u kaldırın (Ollama açık ve `config.MASTER_MODEL` yüklü olmalı). Aynı komutu ikinci kez çalıştırınca ajanlar meşgul olduğu için görevler `failed` olarak kaydedilir; bu beklenen davranıştır. Sıfırlamak için ajanları yeniden başlatın.

Beklenen çıktı:

```
Kategori   Ajan           Durum   Başlık / Hata
frontend   agent_melisa   sent    Arayüz
backend    agent_merve    sent    API
database   agent_esra     sent    Şema
testing    agent_okan     sent    Testler
```

## Testler

```bash
pytest -q                       # tümü (Ollama gerekmez)
pytest tests/test_distribution.py -v   # S2-05 uçtan uca: gerçek ajan sunucuları + SQLite
pytest tests/test_agent_server.py tests/test_protocol.py -v   # S2-08
```

## Sprint 3'e kalanlar

- Ajanların görevi LLM ile gerçekten koda dönüştürmesi ve `TASK_RESULT` ile sonucu bildirmesi.
- Görev bitince ajanın tekrar `online` olması (şu an kuyruk temizlenene kadar `busy`).
- Görevler arası bağımlılık sırası (database → backend → frontend).
