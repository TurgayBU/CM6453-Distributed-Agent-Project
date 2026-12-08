# Master Agent

The main agent responsible for task decomposition, agent selection, and coordination.

## Responsible

- 

## Tasks

- Analyze user requirements
- Break down requirements into subtasks
- Evaluate agents' skill profiles
- Assign tasks to appropriate agents
- Collect and integrate results

## Files

- `main.py`: Main entry point
- `task_decomposer.py`: Task decomposition function
- `agent_selector.py`: Agent selection algorithm
## Görev Bölme ve Yönlendirme (S1-06)

### Ne işe yarar?
Kullanıcı gereksinimini yerel Ollama modeliyle frontend, backend, database ve testing alt görevlerine böler (`break_down`). Her alt görevi hedef ajana eşler ve gönderilecek veriyi (payload) hazırlar (`dispatch`). Worker ajanlar henüz olmadığı için gönderim şimdilik sahtedir (`mock_send`).

### Dosyalar
- `llm_client.py`: Ollama bağlantısı (`OllamaClient`, `health_check`, hata yönetimi)
- `prompts.py`: LLM'e giden prompt şablonu
- `task_breakdown.py`: `break_down(llm, requirement)`. JSON'u ayrıştırır, 4 kategoriyi doğrular, hatalıysa en fazla 3 kez yeniden dener
- `dispatcher.py`: `dispatch(tasks)`. Kategoriyi ajana eşler, payload hazırlar, gönderir
- `agent_selector.py`: `select_agent(category)`

### Agent selection
- `agent_selector.py`: `select_agent(category)` picks the best agent among the candidates of a category. Each agent is scored against the capabilities the category needs (coding, reasoning, context), and the highest-scoring agent is selected.
- The capability profiles are example values for now. They will be replaced with real values from the S1-07 agent listing and Sprint 2.

### Kurulum
```
pip install -r requirements.txt
ollama pull qwen3.5:4b
```
Ollama'nın açık olması gerekir.

### Çalıştırma örneği
```python
from llm_client import OllamaClient
from task_breakdown import break_down
from dispatcher import dispatch

llm = OllamaClient(model="qwen3.5:4b")
tasks = break_down(llm, "Online kütüphane sistemi geliştir")
routes = dispatch(tasks)
```

### Girdi / çıktı
Girdi: `"Online kütüphane sistemi geliştir"`

`break_down` çıktısı (liste):
```
[{"category": "frontend", "title": "...", "description": "...", "priority": 1}, ... backend, database, testing]
```
`dispatch` çıktısı: her görev için `target_agent` (ör. `frontend-agent`), `payload`, `send_status` (`sent` / `failed`) ve `error` içeren bir kayıt.

### Diğer bileşenlerle bağlantı
- Girdiyi `MasterAgent` (S1-05) verir, `break_down` ve `dispatch` onun içinden çağrılacak.
- Çıktı (`routes`) veritabanına yazılacak (`tasks` ve `task_routing` tabloları, S1-08). DB kaydı (M-08) şema hazır olunca eklenecek.

### Testler
Ollama olmadan, sahte LLM ile çalışır:
```
python -m pytest tests/test_task_breakdown.py tests/test_dispatcher.py -v
```


### Veritabanı kaydı (M-08)
- `db_writer.py`: `save_run(conn, requirement_text, tasks, routes)` sonuçları `requirements`, `tasks` ve `task_routing` tablolarına yazar. Hata olursa `rollback` yapar.
- Şema: `worker-agents/database-agent/db/schema.sql` (S1-08)
- Test: `python -m pytest tests/test_db_writer.py -v` (bellekte geçici SQLite, Ollama gerekmez)

## Master Agent Çekirdeği (S1-05)

### Ne işe yarar?
`master_agent.py` içindeki `MasterAgent` sınıfı sistemin çekirdeğidir: kullanıcı gereksinimini alır, temizler, doğrular ve kaydeder; ardından S1-06 kodunun bağlanacağı `break_down` / `dispatch` noktalarını sunar. LLM, DB ve config **dışarıdan enjekte edilir** (sınıf içinde Ollama'ya veya SQLite'a bağlanılmaz).

### Kurulum
```
python3 -m venv .venv
source .venv/bin/activate
pip install -r master-agent/requirements.txt
ollama pull qwen3.5:4b
ollama list                         # modelin listede olduğunu doğrula
ollama run qwen3.5:4b --think=false "merhaba"   # (opsiyonel) modelin yanıt verdiğini doğrula
```
Model adı, Ollama adresi, timeout ve minimum gereksinim uzunluğu **yalnızca** `shared/config.py` içinden okunur (`MASTER_MODEL`, `OLLAMA_THINK`, `OLLAMA_HOST`, `OLLAMA_TIMEOUT`, `MIN_REQUIREMENT_LENGTH`). Başka bir modele geçmek için `MASTER_MODEL` değerini değiştirmek yeterlidir; `OLLAMA_THINK = False` qwen3.5'in düşünme modunu kapatır. Config'de `MIN_REQUIREMENT_LENGTH` yoksa `master_agent.py` içindeki tek varsayılan (`DEFAULT_MIN_REQUIREMENT_LENGTH = 10`) kullanılır.

### Çalıştırma
```
cd master-agent
python main.py "Online kütüphane sistemi geliştir"          # Ollama ayarlarıyla
python main.py --mock "Online kütüphane sistemi geliştir"   # Ollama / gerçek DB gerekmez
```
Geçersiz gereksinimde çıkış kodu `2`, beklenmeyen hatada `1`, başarıda `0`. `-v` logları gösterir. Gerçek DB (S1-08) henüz bağlı olmadığı için iki modda da bellek içi DB kullanılır.

### Girdi / çıktı (gerçek çalıştırma)
```
$ python main.py --mock "Online kütüphane sistemi geliştir"
Requirement ID : 1
State          : planning
Bilgi: S1-06 (break_down/dispatch) henüz hazır değil; gereksinim yalnızca kaydedildi.

$ python main.py --mock "abc"
Hata: Gereksinim çok kısa (3 karakter); en az 10 karakter olmalı.   # çıkış kodu 2
```
`receive_requirement(text)`: metni temizler (baş/son boşluk, ardışık boşluklar), boş/kısa metni `InvalidRequirementError` ile reddeder, DB'ye kaydeder ve requirement id'sini `str` olarak döndürür. Başarıda state `planning`, hatada `error` olur. Geçerli state'ler: `idle | planning | dispatching | done | error` (geçersiz atama `InvalidStateError`).

### Diğer bileşenlerle bağlantı
- **Kimden alır:** CLI (`main.py`) ya da ileride form/servis; metin `receive_requirement`'a verilir.
- **Kime verir:** DB (`save_requirement`) ve S1-06 kodu (`break_down`, `dispatch`).
- **Beklediği arayüzler:**
  - `llm_client`: `generate(prompt: str) -> str` (örn. `OllamaClient`, testte sahte sınıf).
  - `db`: `typing.Protocol` ile tanımlı `DatabaseInterface` → `save_requirement(text: str) -> str`. S1-08 şeması hazır olduğunda yalnızca bu arayüzü uygulayan bir sınıf yazmak yeterlidir; `MasterAgent` değişmez.
  - `config`: dict ya da modül (`shared.config`); `MIN_REQUIREMENT_LENGTH` isteğe bağlıdır.

### S1-06 bağlantı noktaları
`break_down` ve `dispatch` şu an `NotImplementedError("S1-06 kartında uygulanacak")` fırlatır.
- `break_down(requirement: str) -> list`: her görev dict'inde `category` (`CATEGORIES` içinden: frontend, backend, database, testing), `title`, `description`, `priority` bulunmalı; dört kategori de yer almalı.
- `dispatch(tasks: list) -> None`: `break_down` çıktısını alır; hedef ajanı belirler, payload'ı DB'ye yazar, sahte gönderim yapar. State `dispatching` → `done` (hata: `error`) olmalı.
- Not: `task_breakdown.py`, `dispatcher.py`, `db_writer.py` repoda mevcut; bunları `MasterAgent` metotlarına bağlamak S1-06 sorumlusunun işidir.

### Testler
```
pytest tests/test_master_agent.py -v
```
Ollama ve gerçek DB gerektirmez. Gerçek Ollama isteyen testler `@pytest.mark.integration` ile işaretlenir ve `--run-integration` verilmedikçe atlanır (`tests/conftest.py`).

### Agent status monitoring (S2-06)
- `agent_status.py`: checks whether each worker agent is reachable and writes the result to `agents.status` (`online` / `offline` / `busy`).
- `check_agent(base_url)`: sends a GET request to `/heartbeat`; a 200 response means `online`, no response or an error means `offline`.
- `refresh_all(conn, urls)`: checks all agents and updates the database.
- `mark_busy` / `mark_online`: set the status while a task is being processed.
- The `/heartbeat` endpoint name is an assumption and will be aligned with S2-08.
- Test: `python -m pytest tests/test_agent_status.py -v` (fake HTTP responses and in-memory SQLite, no real agent needed).

## Agent Selection Algoritması (S2-04)

### Ne işe yarar?
`agent_selector.py`, alt görevlerin kategorisine ve yetenek türüne (baskın yetenek: `coding`, `reasoning` veya `context`) göre en uygun worker ajanı seçer:
- **Akış:** `Ele -> Puanla -> Sırala -> Seç`.
- **Eleme:** Rolü/kategorisi görevle uyuşmayan, durumu `online` olmayan (`busy`, `offline`, hata vb.) ve yetenek skorları eksik veya geçersiz (None, <0, >100) olan ajanlar güvenli şekilde elenir.
- **Puanlama:** Görev tipine göre ağırlıklı toplam hesaplanır. Varsayılan ağırlıklar: baskın yetenek **0.70**, diğer iki yetenek **0.15**'erdir. Ağırlıklar `shared/config` üzerinden (`AGENT_SELECTION_WEIGHTS` veya `SKILL_WEIGHTS`) yapılandırılabilir; yoksa varsayılana düşülür.
- **Deterministik Eşitlik:** Ajanların puanı eşit olduğunda `agent_id` alfabetik sırası kullanılarak deterministik seçim yapılır.
- **İstisnasız Sonuç:** Uygun ajan bulunamadığında program çökmez; `agent_id=None` ve açıklayıcı `reason` döner. `dispatcher.py` bu durumu yakalayarak `task_routing` tablosuna `dispatch_status='failed'` ve `error_message` olarak işler.

### Çalıştırma Örneği
```python
from agent_selector import select_agent

# Örnek aktif ajan profilleri
agents = [
    {"agent_id": "Ajan A", "category": "backend", "status": "online", "skills": {"coding": 90, "reasoning": 85, "context": 95}},
    {"agent_id": "Ajan B", "category": "backend", "status": "online", "skills": {"coding": 75, "reasoning": 95, "context": 70}},
    {"agent_id": "Ajan C", "category": "backend", "status": "online", "skills": {"coding": 95, "reasoning": 70, "context": 80}},
]

# Coding görevi için seçim
result = select_agent(category="backend", task_type="coding", agents=agents)
print(result.agent_id)  # 'Ajan A' (Skor: 90.0 vs C: 89.0)
print(result.score)     # 90.0
print(result.reason)    # 'Ajan A seçildi (skor: 90.0, görev tipi: coding, kategori: backend).'
```

### Girdi / Çıktı
- **Girdi:**
  - `category` (str): `"frontend"`, `"backend"`, `"database"`, `"testing"`
  - `task_type` (str): `"coding"`, `"reasoning"`, `"context"`
  - `agents` (list): `AgentProfile` veya dict nesneleri listesi
  - `config` (opsiyonel): Ağırlık ayarlarını içeren config
- **Çıktı (`SelectionResult`):**
  - `agent_id`: Seçilen ajanın adı/kimliği (`str` veya `None`)
  - `score`: Hesaplanan ağırlıklı skor (`float`)
  - `reason`: Seçim veya elenme gerekçesi (`str`)
  - `candidates`: Sıralanmış aday listesi (`list[dict]`)

### Diğer Bileşenlerle Bağlantı
- **S2-01 (DB Geliştiricisi):** `agents` tablosundaki model skorları ve `task_routing` yönlendirme kayıtları.
- **S2-03 (Görev Bölme):** Alt görevlerin baskın yetenek türü (`coding`, `reasoning`, `context`) `select_agent`'a girdi olarak aktarılır.
- **S2-05 (Dispatcher & Kuyruk):** `dispatcher.py`, `select_agent` çıktısını alarak hedef worker ajana payload yönlendirir veya aday yoksa hata kaydeder.
- **S2-06 (Agent Durum Takibi):** Yalnızca aktif (`status="online"`) durumdaki ajanlar seçilebilir olarak değerlendirilir.

### Testler
```bash
pytest tests/test_agent_selector.py tests/test_dispatcher.py -v
```

## Gerçek Görev Dağıtımı (S2-05)

- `distribution.py` → `distribute(conn, requirement, tasks, send, endpoints)`: ajan durumlarını `/heartbeat` ile yeniler, adayları DB'den okur (`agent_registry.py`), her görev için ajan seçer (S2-03 ağırlıklarıyla), görevi HTTP ile gönderir (`agent_client.py`), sonucu `requirements` / `tasks` / `task_routing` tablolarına yazar ve görevi alan ajanı `busy` yapar.
- `agent_client.HttpAgentClient`: görevi `shared/protocol.py`'deki `TASK_ASSIGN` mesajına çevirip ajanın `POST /task` adresine yollar; ajan reddederse veya ulaşılamazsa `DispatchError` (sebep `task_routing.error_message`'a yazılır).
- Ajan adresleri: `shared/config.py` → `AGENT_ENDPOINTS` (demo için localhost, ekipte Tailscale IP'leri).
- Çalıştırma: `python master-agent/main.py --mock --dispatch http "gereksinim"`
- Ayrıntılı anlatım ve demo adımları: [`docs/sprint-2-implementation.md`](../docs/sprint-2-implementation.md)
- Test: `pytest tests/test_distribution.py tests/test_agent_client.py -v`

## Master ↔ Agent İletişim Akışı (S3-05)

Ajan görevi bitirince sonucu `TASK_RESULT` mesajıyla Master'a bildirir; Master görevi `done` / `failed` yapar.

```
Master ──TASK_ASSIGN (POST /task)──▶ Ajan        görev + context (gereksinim, LLM modu)
Master ◀──────────TASK_ACK────────── Ajan        kabul / ret
                                     Ajan        rolü çalıştırır (worker-agents/common/task_runner.py)
Master ◀──TASK_RESULT (POST /api/results)── Ajan  done / failed + üretilen dosyalar
```

- `result_receiver.py`
  - `receive_result(conn, mesaj)`: mesajı doğrular, görevi `done` / `failed` yapar; başarısızsa sebebi `task_routing.error_message`'a yazar. Bilinmeyen görev → 404, başka ajana atanmış ya da gönderilmemiş görev → 409. Aynı görev için tekrar gelen ya da geç gelen sonuç görevi değiştirmez (`recorded: false`).
  - `expire_overdue(conn, timeout_s)`: `config.TASK_TIMEOUT` (15 dk) içinde sonucu gelmeyen görevleri "Zaman aşımı" sebebiyle `failed` yapar. Kontrol merkezi bunu her yoklamada (2 sn) çağırır.
- `requirements-service/server.py` → `POST /api/results`: ajanların sonuç gönderdiği uç.
- `control_center.py` → `handle_result()`: sonucu kaydeder, mesaj akışına `TASK_RESULT` olayı ekler, ajanın durumunu yeniden yoklatır. Dağıtım sürerken (görevler henüz DB'ye yazılmadan) gelen sonuçlar bekletilir ve kayıt bitince işlenir.
- `agent_client.HttpAgentClient(context=...)`: her `TASK_ASSIGN`'a ortak bilgi ekler; panel gereksinim metnini ve LLM modunu (`mock` / `ollama`) gönderir.
- S3-06 (dosyaları `projects/` klasörüne yazma) ve S3-07 (`task_results` kaydı, bağımlı görevleri gönderme) `ControlCenter._record_result()` içindeki işaretli noktaya bağlanır.

Deneme: `python3 start.py` → panelde "Sahte LLM" ile bir gereksinim gönder. Görevler önce "Devam Ediyor", birkaç saniye sonra "Tamamlandı" görünür; mesaj akışında `TASK_RESULT` satırları çıkar, ajanlar tekrar "Çevrimiçi" olur.

Test: `python3 -m pytest tests/test_communication_flow.py -v`

## S3-07 — Sonuç kaydı ve görev bağımlılıkları

- `task_dependencies.py`: her göreve `depends_on` ekler. Sıra S1-04 prompt hattıyla aynı: database → backend → frontend; testing yalnızca backend'i bekler. Döngü, bilinmeyen kategori ve kendine bağımlılık reddedilir; `task_breakdown.break_down()` bunu otomatik çağırır.
- `dispatcher.dispatch()`: bağımlılığı bitmeyen görevi göndermez, `send_status="pending"` ve `waiting_for` ile bekletir (panelde "Bekliyor"). Kapatmak için `shared/config.py` → `ENFORCE_TASK_DEPENDENCIES = False`.
- `db_writer.save_result()` / `save_task_result()`: sonucu `task_results` tablosuna yazar (kod, done/failed, hata, ajan, model, dosya yolu, başlangıç/bitiş, süre). Başarısız görev, ona bağlı bekleyen görevleri "bağımlılık başarısız" sebebiyle `failed` yapar.
- `distribution.handle_result(conn, task_result_msg, send)`: sonucu kaydeder, bağımlılığı tamamlanan görevleri gönderir. Gönderilen `TASK_ASSIGN` mesajında isteğe bağlı `context` alanı var: gereksinim metni + önceki görevlerin dosyaları (ör. backend'e `context["files"]["database/schema.sql"]`). S3-05'in `/api/results` ucu bu fonksiyonu çağırmalı.
- Migration: `worker-agents/database-agent/db/migrate_task_results.py` mevcut veritabanını bozmadan yeni tabloları/sütunları ekler (`start.py` bunu otomatik çalıştırır).
- Testler: `tests/test_task_dependencies.py`, `tests/test_db_writer_results.py`, `tests/test_dependency_flow.py`, `tests/test_task_results_migration.py`.

## S4-06 — Başarısız görevi yeniden atama

- `shared/config.py`: `MAX_REASSIGNMENTS = 2`, `ALLOW_CROSS_CATEGORY_REASSIGN = True`, `MIN_FALLBACK_SCORE = 0`.
- `agent_selector.select_fallback()`: daha önce denenmiş ajanları (`exclude`) hariç tutarak önce aynı kategorideki, yoksa diğer kategorilerdeki en yüksek puanlı çevrimiçi ajanı seçer.
- `failure_tracking.schedule_reassign()` ve `migrate_reassign.py`: her denemeyi `task_routing`'de ayrı satırda tutar (`reassigned_from_agent_id`, `attempt_kind = 'reassign'`).
- `ControlCenter._plan_recovery()`: geçici hatalarda önce S4-05 yeniden denemesi yapar; hak bitince ya da `validation_failed` / `model_missing` / `role_error` hatalarında görevi hemen ikinci ajana aktarır (`integration_mismatch` aktarılmaz). Ekip modunda başarısız bilgisayar `excluded_agents` ile hariç tutulur.
- Worker (`worker-agents/common/agent_server.py`, `task_runner.py`): `context.reassigned_from` içeren görevler kategori dışı da olsa kabul edilir ve görevin `category` alanına göre rol yüklenir.
- Panel (`progress.py`, `web/js/progress.js`, `web/js/control.js`): adım kartında `kimden → kime aktarıldı` rozeti ve mesaj akışında `AKTARILDI` / `DÖNGÜ KORUMA` olayları gösterilir.
- Loop Guard (`loop_guard.py`, `shared/config.py`): `MAX_TOTAL_TASK_ATTEMPTS = 6`, `MAX_CONSECUTIVE_SAME_FAILURE = 4` ve `MAX_POOL_RECLAIMS = 2` sınırları ile sonsuz retry/reassign/reclaim döngülerini engeller; code review rework sırasında ajan düşerse inceleme-aktarım döngüsü yerine önceki sürüm kabul edilir.
- Testler: `tests/test_reassign_tracking.py`, `tests/test_reassign_flow.py`, `tests/test_loop_guard.py`.
