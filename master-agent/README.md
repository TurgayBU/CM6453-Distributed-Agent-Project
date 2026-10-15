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
ollama pull qwen2.5-coder:3b
```
Ollama'nın açık olması gerekir.

### Çalıştırma örneği
```python
from llm_client import OllamaClient
from task_breakdown import break_down
from dispatcher import dispatch

llm = OllamaClient(model="qwen2.5-coder:3b")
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
ollama pull qwen2.5-coder:3b        # 7b alternatifi: ollama pull qwen2.5-coder:7b
ollama list                         # modelin listede olduğunu doğrula
ollama run qwen2.5-coder:3b "merhaba"   # (opsiyonel) modelin yanıt verdiğini doğrula
```
Model adı, Ollama adresi, timeout ve minimum gereksinim uzunluğu **yalnızca** `shared/config.py` içinden okunur (`MASTER_MODEL`, `OLLAMA_HOST`, `OLLAMA_TIMEOUT`, `MIN_REQUIREMENT_LENGTH`). 7b'ye geçmek için `MASTER_MODEL` değerini değiştirmek yeterlidir. Config'de `MIN_REQUIREMENT_LENGTH` yoksa `master_agent.py` içindeki tek varsayılan (`DEFAULT_MIN_REQUIREMENT_LENGTH = 10`) kullanılır.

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

### Agent status monitoring (S2-06)
- `agent_status.py`: checks whether each worker agent is reachable and writes the result to `agents.status` (`online` / `offline` / `busy`).
- `check_agent(base_url)`: sends a GET request to `/heartbeat`; a 200 response means `online`, no response or an error means `offline`.
- `refresh_all(conn, urls)`: checks all agents and updates the database.
- `mark_busy` / `mark_online`: set the status while a task is being processed.
- The `/heartbeat` endpoint name is an assumption and will be aligned with S2-08.
- Test: `python -m pytest tests/test_agent_status.py -v` (fake HTTP responses and in-memory SQLite, no real agent needed).