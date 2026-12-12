"""
Common configuration
Responsible: ...
"""

import os


def _ollama_url(value: str) -> str:
    """OLLAMA_HOST ortam değişkenini adrese çevirir: "192.168.176.1" →
    "http://192.168.176.1:11434". Ollama sunucusunun kendi ayarı olan "0.0.0.0"
    (her yerden dinle) bu bilgisayar demektir."""
    value = (value or "").strip().rstrip("/")
    if not value:
        return "http://127.0.0.1:11434"
    if "://" not in value:
        value = "http://" + value
    scheme, rest = value.split("://", 1)
    host = rest.split("/", 1)[0]
    if host.startswith("0.0.0.0"):
        host = "127.0.0.1" + host[len("0.0.0.0"):]
    if ":" not in host.split("]")[-1]:
        host += ":11434"
    return f"{scheme}://{host}"


# Ollama settings: varsayılan bu bilgisayar (127.0.0.1, "localhost" değil: Windows'ta localhost
# önce IPv6 (::1) denenir; yalnızca IPv4'te dinleyen Ollama'ya her bağlantı ~2 sn gecikir);
# OLLAMA_HOST ortam değişkeniyle değiştirilebilir
# (ör. WSL'de Ollama Windows'taysa: export OLLAMA_HOST=http://192.168.176.1:11434)
OLLAMA_HOST = _ollama_url(os.environ.get("OLLAMA_HOST", ""))
# Planı yapan Master başka bir Ollama'ya bağlanabilir: OLLAMA_MASTER_HOST (ör. üniversitenin DGX
# Spark'ına kurulan SSH tüneli → http://localhost:11500). Boşsa Master da bu bilgisayarınkini
# kullanır; kodu yazan ajanlar her durumda OLLAMA_HOST'u kullanır.
MASTER_OLLAMA_HOST = _ollama_url(os.environ.get("OLLAMA_MASTER_HOST", "")) or OLLAMA_HOST
DEFAULT_MODEL = "llama3.2"

# Master Agent settings (S1-05)
# model değerlendirmesinde Master için önerilen (S2-02); OLLAMA_MASTER_MODEL ya da tam_deneme --master ile değişir
# Sprint 5: 9B Master planı temiz yazar (4B'de analiz JSON'u sık bozuluyor, tablolar düşüyordu);
# kodu yazan ajanlar qwen2.5-coder:7b'de kalır.
# DGX ayarlıysa (shared/raif_local.json) plan DGX'te yapılır; Master'ın yerel modeli yalnızca yedektir.
# O zaman varsayılan, ekip üyesinin zaten yüklü 7B modelidir: 9B (~10 GB) + 7B birlikte 16 GB'lık
# Mac'i takasa sokup dondurdu (5 Ara). OLLAMA_MASTER_MODEL her zaman önceliklidir.
_RAIF_CONF = os.environ.get("CM_RAIF_CONFIG") or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                              "raif_local.json")
_DGX = os.environ.get("CM_RAIF", "1") != "0" and os.path.isfile(_RAIF_CONF)
MASTER_MODEL = os.environ.get("OLLAMA_MASTER_MODEL") or ("qwen2.5-coder:7b" if _DGX else "qwen3.5:9b-q8_0")
OLLAMA_THINK = False  # qwen3.5 düşünme modu kapalı; None verilirse Ollama varsayılanı kullanılır
OLLAMA_TIMEOUT = 120  # seconds, LLM isteği zaman aşımı
# Bağlam uzunluğu (token). Ollama'nın varsayılanı (2048-4096) uzun prompt'un başını sessizce
# keser; ajan prompt'ları (kurallar + belge + önceki kod) 4-8 bin token. Bellek azsa düşürün:
# export OLLAMA_NUM_CTX=8192
OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX") or 16384)
# Bir cevabın en fazla token sayısı (Ollama num_predict). Küçük modeller bazen kendini tekrar eden
# bir döngüye girer ve zaman aşımına kadar yazar; tek seferde bütün app.py ~3000 token tutar.
# Parça parça yazımda roller daha küçük sınır verir (fonksiyonlar/testler için 800-1600).
OLLAMA_NUM_PREDICT = int(os.environ.get("OLLAMA_NUM_PREDICT") or 6000)
MIN_REQUIREMENT_LENGTH = 10  # karakter, temizlenmiş gereksinim için alt sınır

# Redis (task queue) settings
REDIS_HOST = "localhost"
REDIS_PORT = 6379
REDIS_DB = 0

# Agent settings
HEARTBEAT_INTERVAL = 30  # seconds
TASK_TIMEOUT = 900  # 15 minutes
# Sprint 5: "tek" = her ajan dosyasını tek seferde yazar; "parca" = Master önce plan.md
# hazırlar, ajanlar dosyalarını parça parça büyütür (panelde ve tam_deneme --parca ile seçilir)
BUILD_MODE = "parca"  # Sprint 5: plan + parça parça yapım (iskelet + fonksiyon); "tek" eski yöntem

# S4-05: geçici hatalarda (Ollama kapalı, ajan kapandı, zaman aşımı) aynı ajana yeniden deneme
MAX_TASK_RETRIES = 3        # en fazla kaç kez
RETRY_BACKOFF_SECONDS = 10  # ilk bekleme; her denemede ikiye katlanır (10, 20, 40 sn)

# S4-06: başarısız görevi en uygun ikinci ajana yeniden atama
MAX_REASSIGNMENTS = 2               # bir görev en fazla kaç kez başka ajana aktarılır
ALLOW_CROSS_CATEGORY_REASSIGN = True
MIN_FALLBACK_SCORE = 0              # 0 = taban puan filtresi kapalı

# S4-06 Loop Guard (devre kesici): sonsuz hata / yeniden üretim döngülerini engeller
MAX_TOTAL_TASK_ATTEMPTS = 6         # bir görev için toplam gönderim üst sınırı (ilk + retry + reassign)
MAX_CONSECUTIVE_SAME_FAILURE = 4    # aynı (hata türü + mesaj) art arda kaç kez tekrarlanınca durdurulsun
MAX_POOL_RECLAIMS = 2               # ekip modunda kopan makineden görevin kuyruğa geri alınma sınırı

# Task queue names
TASK_QUEUE = "task_queue"
RESULT_QUEUE = "result_queue"

# Database (S2-05: dağıtım sonuçları buraya yazılır)
from pathlib import Path as _Path

DB_PATH = _Path(__file__).resolve().parent.parent / "worker-agents" / "database-agent" / "db" / "agents.db"

# S4-01: her yapımın ürettiği dosyalar projects/<requirement_id>/ klasörüne yazılır (git'e girmez)
PROJECTS_DIR = _Path(__file__).resolve().parent.parent / "projects"

# Üretilen projeyi kullanıcının kendi GitHub hesabına gönderme (panelde "GitHub ile giriş").
# Client ID gizli değildir (GitHub giriş adresinde açıkça görünür); device flow client
# secret kullanmaz. Token yalnızca paneli çalıştıran bilgisayarda, sunucunun belleğinde durur.
GITHUB_CLIENT_ID = "Ov23li07kQhBlcxGheoM"
GITHUB_SCOPE = "public_repo"          # yalnızca herkese açık repolar
GITHUB_REPO_PREFIX = "cm6453-"
GITHUB_TOPIC = "cm6453-generated"

# Worker agent adresleri (S2-05 / S2-08)
# Anahtar = agents tablosundaki agent_name, değer = ajanın agent_server.py adresi.
# Tek bilgisayarda demo için bu bilgisayar (127.0.0.1); ekipte her ajan kendi bilgisayarında
# çalışacaksa o kişinin Tailscale IP'si yazılır (ör. "http://100.64.12.34:8101").
# "localhost" yazılmaz: Windows'ta her istek önce IPv6'yı dener ve ~2 sn gecikir; panel
# ajanları sürekli yokladığı için sonuç işleme yavaşlar (bkz. OLLAMA_HOST).
AGENT_ENDPOINTS = {
    "agent_melisa": "http://127.0.0.1:8101",  # frontend
    "agent_merve": "http://127.0.0.1:8102",   # backend
    "agent_esra": "http://127.0.0.1:8103",    # database
    "agent_okan": "http://127.0.0.1:8104",    # testing
    "agent_ilayda": "http://127.0.0.1:8105",  # integration (S4-02)
    "agent_melisa_review": "http://127.0.0.1:8106",  # code review (S4-04)
}

# Ekip Tailscale ağında çalışırken (python3 start.py --tailscale) kullanılan adresler.
# Her ajan kendi bilgisayarında worker-agents/common/agent_server.py ile çalışır;
# kurulum: docs/tailscale-setup.md. IP'ler Tailscale uygulamasındaki "Devices" listesinden.
PANEL_TAILSCALE_IP = "100.76.63.71"  # turgay-macbook-air: paneli (start.py) çalıştıran bilgisayar
TAILSCALE_ENDPOINTS = {
    "agent_melisa": "http://100.99.166.16:8101",   # agent-melisa      frontend
    "agent_merve": "http://100.113.97.119:8102",   # laptop-9r1nmj0p   backend
    "agent_esra": "http://100.108.87.80:8103",     # esra              database
    # Okan'ın cihazı henüz Tailscale'de yok; o katılana kadar testing ajanı
    # paneli çalıştıran bilgisayarda başlar. Katılınca IP'sini yazın.
    "agent_okan": "http://127.0.0.1:8104",         # testing
    "agent_ilayda": "http://100.113.61.18:8105",   # ilayda            integration (S4-02)
    "agent_melisa_review": "http://100.99.166.16:8106",  # agent-melisa  code review (S4-04)
}

DISPATCH_TIMEOUT = 10  # seconds, ajana görev gönderme zaman aşımı

# S3-07: görev bağımlılıkları. True ise bağımlı görev (ör. backend), bağımlı
# olduğu görev (ör. database) "done" olarak kaydedilmeden ajana gönderilmez.
ENFORCE_TASK_DEPENDENCIES = True

# S4-04: Code Review Agent. Bu adımların çıktısı, bağımlı görevler çalışmadan önce
# incelenir. Ciddi sorun bulunursa görev, yorumlarla birlikte kodu yazan ajana geri
# gönderilir; en fazla REVIEW_MAX_ROUNDS kez. Hak bitince görev sorunlar raporlanarak
# kabul edilir (yapım durmaz). Review ajanı yoksa / kapalıysa inceleme atlanır.
CODE_REVIEW_ENABLED = True
REVIEW_CATEGORIES = ("database", "backend", "frontend", "testing")
REVIEW_MAX_ROUNDS = 2       # kodu yazan ajana en fazla kaç kez geri gönderilir
REVIEW_TIMEOUT = 600        # sn; inceleme sonucu gelmezse görev incelenmeden kabul edilir
