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