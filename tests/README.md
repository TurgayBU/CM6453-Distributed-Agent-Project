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
