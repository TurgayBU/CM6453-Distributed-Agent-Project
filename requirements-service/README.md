# Requirement Service — Gereksinim → Prompt Hattı (S1-04)

Kullanıcının girdiği proje açıklamasını, ajanlara **sırayla** gönderilecek 4 prompt'a çevirir:

```
1. database-agent    → şema + varlık/ilişki listesi
2. backend-agent     → API kodu + endpoint sözleşmesi      (girdi: 1)
3. frontend-agent    → arayüz kodu                         (girdi: 2)
4. integration-agent → birleşik proje, düzeltmeler, çakışmalar (girdi: 1, 2, 3)
```

**Master Agent'a dokunmaz ve LLM çağırmaz.** Yalnızca prompt üretir ve kaydeder.
Ajanları çalıştırmak Master Agent'ın işidir (sonraki sprintler).

## Kurulum ve çalıştırma

Yalnızca Python 3.9+ standart kütüphanesi kullanılır, `pip install` gerekmez.

```bash
# Repo kökünden
python requirements-service/server.py          # varsayılan port 8000
python requirements-service/server.py --port 9000
```

Tarayıcıda açın: **http://localhost:8000/requirements.html**
(Sunucu `web/` klasörünü de sunar; dashboard'a http://localhost:8000/index.html adresinden ulaşılır.)

## Dosyalar

```
requirements-service/
├── prompt_builder.py   # Doğrulama + prompt şablonları + fill_placeholders()
├── server.py           # HTTP API + web/ statik sunumu
└── generated/          # Üretilen hatlar (<requirement_id>.json) — git'e girmez
web/
├── requirements.html   # Gereksinim formu ve prompt hattı görünümü
└── js/requirements.js
tests/test_requirements_service.py
```

## API

| Method | Endpoint | Açıklama |
|--------|----------|----------|
| POST | `/api/prompts` | Hattı üretir, kaydeder, `201` + JSON döner. Hatalı girdide `400` + `fields` |
| GET | `/api/prompts` | Kayıtlı hatların listesi (en yeni önce) |
| GET | `/api/prompts/<requirement_id>` | Tek bir hat |
| GET | `/api/health` | `{"status": "ok"}` |

### Girdi örneği

```json
{
  "name": "Online Library",
  "description": "Members can search, borrow and return books; librarians manage the catalog...",
  "database_tech": "SQLite",
  "backend_tech": "Python FastAPI",
  "frontend_tech": "",
  "notes": ""
}
```

Kurallar: `name` 3–120 karakter, `description` 30–50.000 karakter, teknoloji alanları ≤200, `notes` ≤5.000.

### Çıktı örneği (kısaltılmış)

```json
{
  "requirement_id": "req-20261007-130811-1bf488",
  "created_at": "2026-10-07T13:08:11+00:00",
  "project": { "name": "Online Library", "...": "..." },
  "steps": [
    { "step": 1, "stage": "database", "agent": "database-agent",
      "depends_on": [], "placeholders": [],
      "prompt": "You are the DATABASE AGENT ...", "expected_output": "Şema ..." },
    { "step": 2, "stage": "backend", "agent": "backend-agent",
      "depends_on": ["database"], "placeholders": ["{{database.output}}"],
      "prompt": "... ## Output of the database agent\n{{database.output}} ..." }
  ]
}
```

## Master Agent ile bağlantı (sözleşme)

Önceki adımların çıktısı prompt üretilirken bilinmediği için prompt'larda yer tutucu bulunur:
`{{database.output}}`, `{{backend.output}}`, `{{frontend.output}}`.

Master Agent ileride şu döngüyle çalıştırabilir:

```python
from prompt_builder import fill_placeholders

outputs = {}
for step in pipeline["steps"]:                      # sıra: database → backend → frontend → integration
    prompt = fill_placeholders(step["prompt"], outputs)   # eksik çıktı varsa KeyError
    outputs[step["stage"]] = send_to_agent(step["agent"], prompt)
```

Her ajandan tek bir JSON nesnesi istenir: `summary`, `files[]`, `handoff`, `assumptions[]`.
`handoff` bir sonraki ajanın ihtiyaç duyduğu özet bilgidir (ör. backend'in endpoint sözleşmesi).

Prompt'lar İngilizce yazıldı çünkü yerel kod modelleri (qwen2.5-coder vb.) İngilizce talimatlara daha tutarlı yanıt veriyor. Proje açıklaması hangi dilde girildiyse o dilde aktarılır.

## Testler

```bash
pytest tests/test_requirements_service.py -v
```

Kontrol edilenler: adım sırası ve bağımlılıklar, yer tutucuların doğru adımlarda bulunması, proje bilgisinin her prompt'a girmesi, girdi doğrulama, `fill_placeholders`, API'nin kayıt/listeleme/400/404 davranışı, statik sayfanın sunulması.

## Bilinen sınırlar / sonraki adımlar

- `integration` aşaması veritabanındaki `tasks.category` CHECK listesinde yok (yalnızca 4 kategori). Hat bu yüzden şimdilik DB'ye değil `generated/` altına JSON olarak kaydediliyor. DB'ye yazılacaksa şemaya `integration` eklenmeli.
- Ajanların çıktı JSON'unu doğrulamak Master Agent tarafında yapılmalı.
