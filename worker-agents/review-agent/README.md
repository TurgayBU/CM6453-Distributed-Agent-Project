# Code Review Agent (S4-04)

Diğer ajanların ürettiği kodu okuyup **güvenlik açıkları** ve **eksik hata yönetimi** için yorum yazan ajan. Ciddi sorun bulursa görev, yorumlarla birlikte kodu yazan ajana düzeltmesi için geri gönderilir.

| | |
|---|---|
| Ajan adı | `agent_melisa_review` |
| Kategori | `review` |
| Port | 8106 |
| Model | `qwen2.5-coder:7b` |
| Rol dosyası | [`role.py`](role.py) |
| Çıktı | `review/<adım>.md` (ör. `review/backend.md`) |

## Yapımdaki yeri

İnceleme ayrı bir adım değildir; **her kod adımının çıktısı**, ona bağlı adımlar çalışmadan önce incelenir:

```
database ─▶ inceleme ─▶ backend ─▶ inceleme ─▶ frontend ─▶ inceleme ─┐
                                          └──▶ testing  ─▶ inceleme ─┴─▶ integration
```

```mermaid
flowchart TD
    A[Ajan sonucu gelir: done] --> B[Sonuç kaydedilir, görev in_progress kalır]
    B --> C{Review ajanı var mı?}
    C -- hayır --> S[İnceleme atlanır, görev done]
    C -- evet --> R[Review ajanı inceler]
    R --> V{Ciddi sorun?}
    V -- yok --> D[Görev done, bağımlı görevler gönderilir]
    V -- var, hak var --> K[Görev yorumlarla kodu yazan ajana geri gönderilir]
    K --> A
    V -- var, hak bitti --> W[Görev done, sorunlar raporda]
```

- Görev en fazla `REVIEW_MAX_ROUNDS` (2) kez geri gönderilir. Hak bitince görev sorunlarıyla kabul edilir ve yapım devam eder. Sorunlar `review/<adım>.md` raporunda ve panelde görünür.
- Yorumlar görev açıklamasının sonuna eklenir (`CODE REVIEW (round 1): ...`). Dört rol de açıklamayı prompt'a koyduğu için diğer rollerde değişiklik gerekmez. Her yorumda dosya, satır numarası, sorunlu satır ve nasıl düzeltileceği yazar.
- **Yapım hiçbir zaman incelemede takılmaz:**
  - Review ajanı çalışmıyorsa inceleme atlanır.
  - İnceleme başarısız olursa ya da `REVIEW_TIMEOUT` (600 sn) içinde sonuç gelmezse görev incelenmeden kabul edilir.
  - Düzeltme başarısız olursa incelenmiş önceki sürüm kullanılır.
- Geri gönderme, S4-05'in yeniden deneme hakkını harcamaz. İncelemesi süren görev de zaman aşımına ya da "ajan kayboldu" durumuna düşmez, çünkü ajanın işi bitmiştir.

Ayarlar `shared/config.py` içinde: `CODE_REVIEW_ENABLED`, `REVIEW_CATEGORIES`, `REVIEW_MAX_ROUNDS`, `REVIEW_TIMEOUT`.

## Ne kontrol ediyor?

**Ciddi sorunları kurallar bulur**, bu yüzden geri gönderme kararı her seferinde aynıdır. Model kodu okuyup ek yorumlar yazar. Bu yorumlar rapora ve geri bildirime eklenir ama tek başına görevi geri göndermez. Küçük modeller yanlış alarm verebiliyor: gerçek denemede `qwen2.5-coder:7b`, dosya yolu açığını "SQL injection" olarak adlandırdı.

| Dosya | Ciddi (geri gönderir) | Uyarı (raporda) |
|---|---|---|
| Python (`backend/app.py`, `testing/test_app.py`) | SQL'e değerin f-string / `+` / `%` / `.format` ile eklenmesi (SQL injection); `eval` / `exec`, `os.system`, `shell=True`; koda gömülü parola / anahtar / token; POST/PUT/PATCH/DELETE handler'ında hiç hata yönetimi olmaması; istek gövdesinin `json.loads` ile try/except olmadan okunması | çıplak `except`, hatayı sessizce yutan `except`, dinamik tablo/sütun adı, `self.headers["Content-Length"]`, `do_GET`'te try olmaması |
| HTML/JS (`frontend/index.html`) | Sunucu verisinin escape edilmeden `innerHTML`'e yazılması (XSS); `fetch` hatalarının yakalanmaması; `eval` / `new Function`; koda gömülü anahtar | `res.ok` kontrolü olmaması, integrity'siz harici script |
| SQL (`database/schema.sql`) | `DROP TABLE` (backend şemayı her başlangıçta çalıştırır, veri silinir) | düz metin parola sütunu, `REFERENCES`'sız `*_id`, PRIMARY KEY'siz tablo |

Kuralların yanlış alarm vermemesine dikkat edildi:
- `?` parametreleri ve `", ".join("?" ...)` ile üretilen yer tutucular güvenli sayılır.
- `${b.id}`, `${rows.length}` ve `escapeHtml(...)` ile sarılmış değerler XSS sayılmaz.
- Hata, try olan bir yardımcı fonksiyonda ya da üst çağrıda yakalanıyorsa sorun sayılmaz.

## Panel

- Her adımın altında inceleme durumu görünür: *İnceleniyor*, *onaylandı*, *n ciddi sorun → düzeltmesi için geri gönderildi* ya da *n ciddi sorun kaldı*. Satıra tıklayınca rapor açılır.
- Mesaj akışında `REVIEW` satırları vardır.
- Raporlar proje klasörüne (`projects/<id>/review/`) ve GitHub'a gönderilen dosyalara eklenir.

## Çalıştırma

Sistemde: `python3 start.py` review ajanını diğerleriyle birlikte bu bilgisayarda başlatır. Kendi bilgisayarında Tailscale ile:

```bash
python3 worker-agents/common/agent_server.py --name agent_melisa_review --category review \
    --port 8106 --model qwen2.5-coder:7b --master-url http://<panel>:8000
```

Tek başına, üretilmiş bir proje klasörü üzerinde:

```bash
python3 worker-agents/review-agent/role.py --project projects/1 --category backend          # yalnız kurallar
python3 worker-agents/review-agent/role.py --project projects/1 --category backend --model qwen2.5-coder:7b
```

Ciddi sorun varsa çıkış kodu 2 olur ve rapor `projects/1/review/backend.md` dosyasına yazılır.

## Gerçek modelle demo (Sprint 5)

[`inceleme_demo.py`](../../inceleme_demo.py), sistemdeki inceleme akışını tek bilgisayarda ve panelsiz çalıştırır:

1. Hatalı bir backend'le başlar: örnek kütüphane API'si + SQL injection içeren bir arama özelliği.
2. Review ajanı kodu inceler.
3. Ciddi sorunlar backend ajanının düzeltme yoluyla gerçek modele gönderilir.
4. Düzeltilen kod derlenir, sunucu başlatılır ve endpoint'ler denenir.
5. Kod tekrar incelenir.

```bash
python3 inceleme_demo.py                 # qwen2.5-coder:7b, en fazla 2 düzeltme turu
```

İlk gerçek çalıştırma (2026-12-02, MacBook Pro M2 16 GB, `qwen2.5-coder:7b`):

| Tur | Ciddi | Ne oldu |
|---|---|---|
| 1 | 3 | SQL injection + `do_POST` / `do_PUT`'ta hata yönetimi yok → backend ajanına geri gönderildi, model 73 sn'de düzeltti |
| 2 | 1 | İstek gövdesi hâlâ try'sız okunuyordu → tekrar gönderildi, 86 sn'de düzeltildi |
| 3 | 0 | ✅ Onaylandı |

Toplam yaklaşık 3,5 dakika sürdü. Arama sorgusu `f"... LIKE '%{q}%'"` iken `"... LIKE ?", (f"%{q}%",)` oldu.

Bu deneme backend ajanının canlı kontrolünde bir hata da ortaya çıkardı:
- Kontrol, ödünç kaydı için önce `deneme@example.com` ile bir üye ekliyor, sonra üye eklemeyi aynı e-postayla deniyordu.
- Hata yönetimi eklenmiş doğru kod, bu çakışmada `400 UNIQUE` döndüğü için 3 kez reddedildi.
- Hata yönetimi olmayan eski kod ise çöküp cevap vermediği için kontrolden geçiyordu.

Bağlantı için eklenen kayıt artık farklı değerler kullanıyor (`deneme1@example.com`). Testi: `tests/test_backend_role.py::test_roundtrip_reference_record_does_not_collide_with_unique_fields`.

## Testler

```bash
python3 -m pytest tests/test_review_role.py tests/test_review_pipeline.py
```

- `test_review_role.py`: her kural, yanlış alarm durumları, model yorumları ve geri bildirim metni. Sahte model kullanır.
- `test_review_pipeline.py`: gerçek HTTP üzerinde tam yapım. Kapsadığı durumlar:
  - onay,
  - geri gönderme ve düzeltilmiş sürümün onaylanması,
  - düzeltme hakkının bitmesi,
  - düzeltmenin başarısız olması,
  - review ajanının olmaması,
  - inceleme zaman aşımı,
  - migration.
