# Testing Agent (Görev S1-09) - Test Altyapısı

Bu klasör, CM6453 Dağıtık Ajan Projesi'nin kalite güvence (QA) ve test otomasyonunu sağlayan test dosyalarını barındırır. **Testing Agent Geliştiricisi** rolü (Sprint 1) kapsamında proje geneli için `pytest` altyapısı kurulmuş ve Master Agent'ın alt görevlere bölme akışı için uçtan uca test iskeletleri yazılmıştır.

## 🛠️ Ne Yapıldı?
Master Agent'ın ana entegrasyon dosyası için `test_main.py` iskeleti oluşturuldu. Bu iskelet:
- Veritabanı ve Ollama bağımlılıklarını izole eden detaylı **Sahte Nesneler (Mocking)** içerir (`SahteDBDetayli`, `SahteLLM`).
- Master Agent'ın yeteneklerinin doğru çalışıp çalışmadığını farklı senaryolar üzerinden denetler.

### Yapılan Temel Kontroller (Test Senaryoları)
1. **Başarılı Akış Kontrolü:** 
   - Master Agent gereksinimi alıp alt görevlere düzgün bölebiliyor mu?
   - Alt görevler hedeflenen ajan kategorisine uyumlu şekilde payload olarak paketleniyor mu?
   - Payload'ların durumu `task_routing` tablosuna `'sent'` olarak işleniyor mu?
   - `requirements`, `tasks` ve `task_routing` tablolarındaki veri bütünlüğü korunuyor mu? (Görev sayısıyla yönlendirme sayısı eşleşiyor mu?)
2. **Hata Senaryoları (Fail Flow):**
   - **Ollama Bağlantı Kopukluğu:** LLM kapalı olduğunda (ConnectionError) sistem çökmüyor, güvenli bir şekilde hatayı yakalayıp veritabanına/durum kayıtlarına `'failed'` olarak işliyor mu?
   - **Bozuk JSON Hatası:** Ollama beklenen formattan farklı, parse edilemez (örneğin sadece düz metin) bir JSON döndüğünde parser bunu yakalayıp `failed` veya `error` logları atıyor mu?
3. **Gerçek LLM Entegrasyonu:**
   - Ollama açıkken Qwen modeline gerçek bir HTTP bağlantısı açılarak, LLM prompt işleme yetenekleri doğrulanır.

---

## 🚀 Nasıl Çalıştırılır?

Testleri proje kök dizinindeyken çalıştırmanız tavsiye edilir.

### 1. Varsayılan (Sahte / Mock) Testleri Çalıştırma
Aşağıdaki komut, **gerçek Ollama bağlantısına ihtiyaç duymadan**, yerel makinenizde çok hızlı bir şekilde tüm iş mantığını test eder. (Büyük modellerin veya diğer worker-agent'ların kurulu olmasına gerek yoktur).

```bash
python -m pytest tests/
```

### 2. Gerçek Ollama Entegrasyon Testlerini Çalıştırma
Sistemin sahada Ollama modeli ile gerçekten konuşup görevi düzgün json formatına bölebildiğini denetlemek için özel bir `--run-integration` bayrağı tanımlanmıştır. 

*Not: Arka planda Ollama'nın çalıştığından (`ollama run qwen2.5-coder:7b`) emin olun.*

```bash
python -m pytest tests/ --run-integration
```

Eğer sadece entegrasyon testini spesifik olarak çalıştırmak isterseniz:
```bash
python -m pytest tests/ -m integration --run-integration
```

---

## 🏗️ Gelecek Sprintler İçin Notlar (Sorumlulara)
- Master Agent ve diğer ajan geliştiricileri (`main.py`, `llm_client.py`, `database.py`) kendi ana fonksiyonlarının içini doldurdukça, buradaki `pytest.mark.skipif` atlama dekoratörleri inaktif olacak ve testler otomatik olarak geçmeye/kalmaya başlayacaktır.
- Yeni eklenen ajan modülleri (`backend`, `frontend`, `database`) için lütfen `tests/` klasörüne `test_<ajan_adi>.py` dosyaları ekleyerek unit testlerinizi yazın.

---

## 🧪 Sprint 2 Testleri

Tüm testler Ollama olmadan çalışır: `python3 -m pytest -q` → **136 passed, 5 skipped** (atlananlar `--run-integration` gerektiren gerçek Ollama testleri).

| Kart | Test dosyası | Ne kontrol ediliyor |
|------|--------------|---------------------|
| S2-01 | `test_agent_capabilities.py`, `test_capability_migration.py`, `test_agent_role_migration.py`, `test_model_score_import.py` | Yetenek puanlarının kaydı, veri kaybetmeden migration, ölçüm sonuçlarının içe aktarılması |
| S2-03 | `test_task_breakdown.py` | 4 kategori, ağırlıkların 0-1 arası ve toplamının 1 olması, bozuk çıktıda yeniden deneme |
| S2-04 | `test_agent_selector.py` | Eleme, ağırlıklı puan, eşitlikte deterministik seçim, uygun ajan yoksa hata yerine gerekçe |
| S2-05 | `test_distribution.py`, `test_agent_client.py` | **Gerçek ajan sunucuları + SQLite** ile uçtan uca dağıtım; kapalı ajanın seçilmemesi, meşgul ajana görev gitmemesi, S2-03 ağırlıklarının seçimde kullanılması |
| S2-06 | `test_agent_status.py` | Heartbeat yoklaması, `online` / `busy` / `offline` kaydı |
| S2-07 | `test_requirements_service.py` | Panel API uçları |
| S2-08 | `test_protocol.py`, `test_agent_server.py` | Mesaj doğrulama, `/heartbeat`, `/task` kabul / ret (yanlış kategori, dolu kuyruk), heartbeat gönderimi |

`tests/agent_helpers.py` içindeki `running_agent()`, testlerde boş bir portta gerçek bir worker ajan başlatır:

```python
from agent_helpers import running_agent

with running_agent("agent_melisa", "frontend") as (agent, url):
    ...  # url = "http://127.0.0.1:<port>"
```
