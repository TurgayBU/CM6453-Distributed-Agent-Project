# Web Dashboard — Frontend (S1-03)

Dağıtık Ajan Sisteminin **durum paneli**. Ajanların anlık durumunu, görev akışını ve sistem mimarisini görselleştirir.

## 🚀 Hızlı Başlangıç

```bash
# Herhangi bir yerel sunucu ile çalıştırın:
# Seçenek 1: Python
cd web
python3 -m http.server 8080

# Seçenek 2: Node.js (http-server)
npx -y http-server ./web -p 8080

# Seçenek 3: VS Code Live Server eklentisi
# index.html dosyasına sağ tıklayın → "Open with Live Server"
```

Tarayıcıda açın: **http://localhost:8080**

## 📁 Dosya Yapısı

```
web/
├── index.html          # Ana sayfa (HTML + Tailwind CSS v4)
├── requirements.html   # Gereksinim formu (index'te 'Gereksinim' sekmesi)
├── js/
│   ├── mock-data.js    # Sahte veri katmanı
│   ├── api.js          # API servis katmanı (mock/gerçek geçişi)
│   ├── app.js          # Uygulama mantığı ve render fonksiyonları
│   └── requirements.js # Gereksinim formu → requirements-service
└── README.md           # Bu dosya
```

## 🎯 Özellikler

| Özellik | Açıklama |
|---------|----------|
| **Dashboard** | KPI kartları, ajan durum kartları, son aktiviteler |
| **Gereksinim** | Proje gereksinimi formu (S1-04); `requirements.html` sekme içinde açılır, prompt'ları `requirements-service` üretir |
| **Görev Yönetimi** | Filtrelenebilir görev tablosu (Bekleyen / Devam Eden / Tamamlanan / Başarısız) |
| **Responsive** | Masaüstü, tablet ve mobil uyumlu |
| **Mock Veri** | API hazır olmadan sahte veriyle tam çalışır |

## 🔄 Mock → Gerçek API Geçişi

`js/api.js` dosyasında:

```javascript
// Sahte veri modundan gerçek API'ye geçmek için:
const USE_MOCK = false;                          // true → false
const API_BASE_URL = "http://localhost:8000/api"; // Backend URL'iniz
```

### Beklenen API Endpoint'leri

| Method | Endpoint | Açıklama |
|--------|----------|----------|
| GET | `/api/agents` | Tüm ajanları listeler |
| GET | `/api/tasks?status=...` | Görevleri getirir (opsiyonel filtre) |
| GET | `/api/activities` | Son aktiviteleri getirir |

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
