# Web Dashboard — Frontend (S1-03, S2-07)

Dağıtık Ajan Sisteminin **durum paneli**. Ajanların anlık durumunu, görev akışını ve sistem mimarisini görselleştirir.

## 🚀 Hızlı Başlangıç

Panel, gerçek ajan verilerini `requirements-service/server.py` üzerindeki API'den alır. Bu yüzden önerilen yol, sunucuyu repo kökünden başlatmaktır:

```bash
python3 requirements-service/server.py              # http://localhost:8000/index.html
python3 requirements-service/server.py --host 0.0.0.0   # ekip Tailscale üzerinden açacaksa
```

Sunucu yokken sayfa yalnızca mock veriyle açılır:

```bash
cd web && python3 -m http.server 8080              # http://localhost:8080
```

Ajanları ve görevleri panelde canlı görmek için veritabanı kurulmuş ve ajanlar çalışıyor olmalı; adımlar için [`docs/sprint-2-implementation.md`](../docs/sprint-2-implementation.md).

## 📁 Dosya Yapısı

```
web/
├── index.html          # Ana sayfa (HTML + Tailwind CSS v4)
├── requirements.html   # Gereksinim formu (index'te 'Gereksinim' sekmesi)
├── js/
│   ├── mock-data.js    # Sahte veri katmanı
│   ├── api.js          # API servis katmanı (mock/gerçek geçişi)
│   ├── app.js          # Uygulama mantığı ve render fonksiyonları
│   ├── control.js      # Görev ver, mesaj akışı, ajanları aç/kapat (start.py)
│   ├── progress.js     # Yapım kartı: ilerleme çubuğu, adımlar, üretilen dosyalar
│   └── requirements.js # Gereksinim formu → requirements-service
└── README.md           # Bu dosya
```

## 🎯 Özellikler

| Özellik | Açıklama |
|---------|----------|
| **Dashboard** | KPI kartları, ajan durum kartları, son aktiviteler |
| **Ajan Durum İzleme (S2-07)** | Gerçek API ve SQLite entegrasyonu, 5 sn anlık otomatik yenileme (polling), canlı durum rozeti ve etkileşimli durum değiştirici |
| **Gereksinim** | Proje gereksinimi formu (S1-04); `requirements.html` sekme içinde açılır, prompt'ları `requirements-service` üretir |
| **Yapım (S3)** | Son gereksinimin canlı ilerlemesi: adım adım çubuk, database → backend → frontend + testing akışı (çalışan ajan, süre, deneme sayısı, hata), ajanların ürettiği dosyalar renklendirilmiş kod olarak; kopyala / indir. Veri: `GET /api/progress`, `GET /api/output/<task_id>` |
| **Görev Yönetimi** | Filtrelenebilir görev tablosu (Bekleyen / Devam Eden / Tamamlanan / Başarısız) |
| **Responsive** | Masaüstü, tablet ve mobil uyumlu |
| **Akıllı Fallback** | Backend çevrimdışı olduğunda otomatik mock moda geçer, sayfa asla kırılmaz |

## 🔄 Canlı API ve Ajan Durum İzleme (S2-07)

Arayüz doğrudan `requirements-service/server.py` üzerindeki REST API'ye ve SQLite veritabanına bağlıdır (`USE_MOCK = false` varsayılandır).

```bash
# Backend servisini ve web arayüzünü başlatın:
python3 requirements-service/server.py --port 8000
```

Tarayıcıda açın: **http://localhost:8000**

### Desteklenen API Endpoint'leri

| Method | Endpoint | Açıklama |
|--------|----------|----------|
| GET | `/api/agents` | Tüm ajanları, model yetenek puanlarını (coding, reasoning, context) ve anlık durumlarını döndürür |
| POST | `/api/agents/refresh` | Ajan durumlarını anlık kontrol eder ve güncel listeyi döndürür |
| POST | `/api/agents/status` | Belirli bir ajanın durumunu (`online`, `busy`, `offline`) SQLite'ta günceller |
| GET | `/api/tasks?status=...` | Görevleri getirir (opsiyonel filtre) |
| GET | `/api/activities` | Son aktiviteleri ve durum değişimlerini getirir |
| GET | `/api/health` | Servis sağlık durumu |

### ⚡ Canlı İzleme Özellikleri

- **Anlık Takip (5s)**: Ajan durumları her 5 saniyede bir arka planda otomatik güncellenir.
- **Canlı / Mock Rozeti**: Header üzerindeki bağlantı rozetine tıklayarak Canlı API ile Mock modu arasında geçiş yapılabilir.
- **Kart Üzerinden Durum Yönetimi**: Her ajan kartında yer alan `Online / Meşgul / Offline` butonlarıyla ajanın durumu anında değiştirilebilir ve veritabanına yazılır.

## 🛠 Teknolojiler

- **HTML5** — Semantik yapı
- **Tailwind CSS v4** — CDN üzerinden, build gerektirmez
- **Vanilla JavaScript** — Framework bağımlılığı yok
- **Lucide Icons** — Modern ikon seti
- **Google Fonts (Inter)** — Tipografi

## 📱 Responsive Tasarım

- **Masaüstü (1024px+)**: 3 sütunlu ajan grid, tam tablo
- **Tablet (640-1024px)**: 2 sütunlu grid, daraltılmış tablo
- **Mobil (<640px)**: Tek sütun, hamburger menü, kompakt kartlar

