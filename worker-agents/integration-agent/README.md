# Integration Agent (S4-02)

Diğer dört ajanın ürettiği dosyaların birbirine uyup uymadığını kontrol eden ajan. Yapımın **beşinci ve son adımıdır**: database, backend, frontend ve testing bittikten sonra çalışır ve `integration/report.md` raporunu üretir.

| | |
|---|---|
| Ajan adı | `agent_ilayda` |
| Kategori | `integration` |
| Port | 8105 |
| Model | `gemma3:4b` |
| Rol dosyası | [`role.py`](role.py) |
| Çıktı | `integration/report.md` |

## Ne kontrol ediyor?

Kontrollerin hepsi kodla yapılır; uyumsuzluğu model değil kod bulur, bu yüzden sonuç her seferinde aynıdır.

**Statik (kod çalıştırılmadan)**

| Kontrol | Nasıl |
|---|---|
| Frontend çağrıları ↔ backend `ENDPOINTS` | `index.html` içindeki her `/api/...` isteğinin metodu ve yolu, `app.py`'deki `ENDPOINTS` listesinde aranır. `"/api/books/" + id` ve `` `/api/books/${id}` `` gibi yollar `/api/books/<id>` ile eşleşir. |
| Backend tabloları ↔ `schema.sql` | `app.py`'deki SQL string'lerinde geçen her tablo (`FROM`, `JOIN`, `INTO`, `UPDATE`, `CREATE TABLE`) `schema.sql`'de aranır. |
| `API_BASE` ↔ backend portu | Arayüzdeki `API_BASE` portu, backend'in `HTTPServer((..., PORT), ...)` ile dinlediği portla karşılaştırılır. Backend 9000 dışında bir portta dinliyorsa da yazılır, çünkü `run.py` 9000'i bekler. |

**Çalışma zamanı**

| Kontrol | Nasıl |
|---|---|
| Backend çalışıyor, GET endpoint'leri cevap veriyor | Dosyalar geçici bir klasöre proje düzeninde yazılır, backend boş bir portta başlatılır, her GET endpoint'i çağrılır. Parametresiz yol 200 + JSON dönmeli; parametreli yolda (`/api/books/1`) 500'den küçük bir kod ve JSON yeterli. |
| Üretilen testler geçiyor | `testing/test_app.py`, projenin README'sindeki komutla backend'e karşı çalıştırılır; geçmeyen her test sebebiyle yazılır. |

Bir dosya yoksa (ör. o adım başarısız olduysa) ilgili kontrol **atlandı** olarak raporlanır.

## Sonuç

- Her kontrol geçerse görev **done** olur.
- Uyumsuzluk varsa görev **failed** olur ve panelde somut sebep görünür, örneğin:
  - `frontend GET /api/authors çağırıyor, backend'de böyle bir endpoint yok`
  - `frontend DELETE /api/members çağırıyor, backend /api/members yolunda yalnızca GET, POST kabul ediyor`
  - `backend 'authors' tablosunu kullanıyor, schema.sql'de böyle bir tablo yok (şemadaki tablolar: members, books, loans)`
  - `test test_create_book geçmedi: AssertionError: 404 != 201`
- Rapor iki durumda da proje klasörüne (`projects/<id>/integration/report.md`) yazılır ve GitHub'a gönderilen dosyalara eklenir.

Model (`gemma3:4b`) yalnızca uyumsuzluk varsa çağrılır ve rapora kısa bir **Önerilen düzeltmeler** bölümü yazar. Cevabı bulunan uyumsuzluklara değinmiyorsa sebebiyle reddedilip bir kez daha denenir. Ollama kapalıysa rapor bu bölüm olmadan yine üretilir.

## Çalıştırma

Sistemde: `python3 start.py` integration ajanını diğerleriyle birlikte bu bilgisayarda başlatır. Tailscale ile kendi bilgisayarında çalıştırmak için [`docs/tailscale-setup.md`](../../docs/tailscale-setup.md).

Tek başına, üretilmiş bir proje klasörü üzerinde (model gerekmez):

```bash
python3 worker-agents/integration-agent/role.py --project projects/1
```

Uyumsuzluk varsa düzeltme önerileri de yazılsın:

```bash
python3 worker-agents/integration-agent/role.py --project projects/1 --model gemma3:4b
```

## Testler

```bash
python3 -m pytest tests/test_integration_role.py tests/test_integration_pipeline.py
```
