# Tailscale ile dağıtık çalıştırma

Bu yönerge, sistemi ekibin bilgisayarlarına dağıtarak çalıştırmak içindir: panel ve Master bir bilgisayarda, her worker ajan kendi sahibinin bilgisayarında ve kendi yerel modeliyle.

Tek bilgisayarda deneme yapmak için bunların hiçbiri gerekmez; `python3 start.py` yeterli.

## Ekip modu (önerilen)

Herkes projeyi kendi bilgisayarında açar ve tek düğmeyle Master'ın ekibine katılır. Sabit ajan adı, port, `join.py`, `tailscale serve` gerekmez.

**Master (ekipten herhangi biri; aynı anda bir kişi):**

1. `python3 start.py` ile paneli açın, sağ üstten **Ekip**'i seçin (ya da doğrudan `python3 start.py --ekip`). Ekip'i seçen bilgisayar o ekibin Master'ıdır; gereksinimler bu panelden girilir.
2. Panel bu bilgisayarın Tailscale IP'sinde de dinlemeye başlar. "Ekip bilgisayarları" kartında Master adresi görünür (ör. `http://100.76.63.71:8000`).

**Ekip arkadaşları (Esra, Merve, Melisa, Okan, …):**

1. Tailscale açık ve bağlı olsun, Ollama çalışsın (en az bir model indirilmiş olsun: ör. `ollama pull qwen2.5-coder:7b`).
2. Proje klasöründe `python3 start.py` (Windows'ta `python start.py`). Panel kendi bilgisayarınızda açılır.
3. Sağ üstte **Yerel** seçili kalsın (Ekip'e basmayın; basarsanız kendi boş ekibinizin Master'ı olursunuz). **Ekibe katıl** kartında Tailscale IP'nizi ve cihaz adınızı, altında da ağda bulunan **açık ekipleri** görürsünüz; tek ekip varsa seçili gelir. Ekibi ve Ollama'daki modellerinizden birini seçip **Aktif et**'e basın. Ekip listede yoksa **Yenile**'ye basın ya da Master adresini elle yazın (`http://<master-ip>:8000`).
4. Kartta "Master'a bağlı" yazar. Master'ın panelinde bilgisayarınız birkaç saniye içinde belirir.

**Görevler nasıl dağılır:** Master Agent gereksinimi alt görevlere böler (veritabanı → backend → frontend/test sırası korunur). Her alt görev, o an **boşta** olan bilgisayarlar arasından modeli o işin yetenek ağırlıklarına (kodlama/akıl yürütme/bağlam, Sprint 2 ölçümleri) en uygun olana verilir. Boşta bilgisayar yoksa görev sırada bekler ve ilk boşalan bilgisayar alır. Bir bilgisayar 15 saniye boyunca sormazsa (kapandı, uyudu, Tailscale koptu) elindeki görev başka bilgisayara geçer.

```
Ekip arkadaşı (ör. esra)                         Master (100.76.63.71:8000)
  POST /api/pool/next  ── 2 sn'de bir ──▶       "buradayım, bana iş var mı?"
                       ◀── TASK_ASSIGN ──        boşta + en uygun modelse görev
  kendi Ollama'sıyla rolü çalıştırır
  POST /api/results    ── TASK_RESULT ──▶       sonuç kaydedilir, sıradaki görevler açılır
```

Bağlantıyı her zaman katılan bilgisayar açar; Master'ın ona bağlanması gerekmez. Bu yüzden WSL, Windows güvenlik duvarı ya da `tailscale serve` ayarı gerekmez. Ollama da dışarı açılmaz.

**Tek başına denemek:** Master paneli ekip modunda açıkken ayrı bir terminalde `python3 ekip_deneme.py` çalıştırın. Bu bilgisayarda 3 "ekip arkadaşı" (deneme-esra, deneme-merve, deneme-okan) katılır; panelde belirirler, görevleri bu bilgisayarın Ollama'sıyla yaparlar. `--tailscale` ile Master'a Tailscale adresinden bağlanırlar (ağ yolu da denenmiş olur), `--kisi 2` ile kişi sayısı, `--model` ile model seçilir.

**Sorun giderme (ekip modu):**

- *"Master'a bağlanılamadı: panel kapalı ya da ekip modunda değil"*: Master'ın paneli açık mı, sağ üstte **Ekip** seçili mi?
- *"Master cevap vermedi"*: iki bilgisayarda da Tailscale bağlı mı? Tarayıcıda `http://100.76.63.71:8000` açılıyor mu?
- *"Ollama'ya ulaşılamadı"*: Ollama uygulamasını açıp karttaki **yenileyin** bağlantısına basın. WSL'de çalışıp Ollama Windows'taysa panel Windows'un adresini (ör. `192.168.176.1`) kendisi dener; bunun için Windows'ta Ollama'nın `OLLAMA_HOST=0.0.0.0` ile dışarı açık olması gerekir. Adres farklıysa WSL terminalinde `export OLLAMA_HOST=http://<windows-ip>:11434` yazıp paneli o terminalden başlatın (`curl http://<windows-ip>:11434/api/tags` ile kontrol edilebilir).
- Master'da **Görevleri dağıt** "Ekipte aktif bilgisayar yok" diyorsa henüz kimse **Aktif et**'e basmamıştır.

---

Aşağıdaki bölümler **eski yöntem** içindir: her ajan sabit bir adreste ve portta, `join.py` ile (`start.py --tailscale`).

## Kim nerede çalışıyor

| Cihaz (Tailscale) | IP | Ne çalışıyor | Port | Model |
|---|---|---|---|---|
| turgay-macbook-air | 100.76.63.71 | Panel + Master (`start.py --tailscale`) | 8000 | qwen3.5:4b |
| agent-melisa | 100.99.166.16 | `agent_melisa`, frontend | 8101 | qwen2.5-coder:7b |
| merve | 100.113.97.119 | `agent_merve`, backend | 8102 | gemma3:4b |
| esra | 100.108.87.80 | `agent_esra`, database | 8103 | qwen2.5-coder:7b |
| (Okan, henüz Tailscale'de değil) | — | `agent_okan`, testing: şimdilik panelin bilgisayarında | 8104 | gemma3:4b |
| ilayda | 100.113.61.18 | `agent_ilayda`, integration (S4-02) | 8105 | gemma3:4b |

Adresler `shared/config.py` içindeki `TAILSCALE_ENDPOINTS` ve `PANEL_TAILSCALE_IP` değerlerinden gelir. Bir IP değişirse ya da Okan katılırsa yalnızca orayı güncelleyin.

## Mesajlar nasıl akıyor

```
Panel (100.76.63.71:8000)                    Ajan (ör. esra, 100.108.87.80:8103)
  │  GET  /heartbeat   ── 2 sn'de bir ──▶      "çevrimiçi miyim, meşgul müyüm"
  │  POST /task        ── görev ─────────▶     TASK_ASSIGN alır, TASK_ACK döner
  │                                            kendi Ollama'sıyla kodu üretir (localhost:11434)
  │  ◀── POST /api/results ── sonuç ────       TASK_RESULT (dosyalar, özet, hata)
```

Panel ajanlara, ajanlar da panele bağlanır. Bu yüzden iki yön de açık olmalı:

- Ajanın portu (8101–8105) panelden erişilebilir olmalı. `agent_server.py` varsayılan olarak `0.0.0.0`'da dinler, ayar gerekmez.
- Panelin portu (8000) ajanlardan erişilebilir olmalı. `start.py --tailscale` paneli otomatik olarak `0.0.0.0`'da açar.

Ollama'yı dışarı açmaya gerek yok; her ajan kendi bilgisayarındaki Ollama'yı `localhost` üzerinden kullanır.

## 1. Herkes: bir kere yapılacaklar

1. Tailscale'e giriş yapın ve cihazınızın listede **yeşil** (çevrimiçi) göründüğünü kontrol edin.
2. Repoyu güncelleyin ve sanal ortamı hazırlayın:

   macOS / Linux:
   ```bash
   cd CM6453-Distributed-Agent-Project
   git checkout main && git pull
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

   Windows (PowerShell):
   ```powershell
   cd CM6453-Distributed-Agent-Project
   git checkout main; git pull
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. Tablodaki kendi modelinizi indirin, ör. `ollama pull gemma3:4b`. Ollama uygulaması açık olmalı.

## 2. Ajan sahipleri: ajanı başlatın

Proje klasöründe (sanal ortam açıkken) tek komut:

```bash
python3 join.py
```

`join.py` sırasıyla şunları yapar, sonra ajanı başlatır:

- **Ajanını bulur:** Tailscale adresinden hangi ajanın sahibi olduğunu anlar. Bulamazsa sorar ve seçimini hatırlar.
- **WSL ayarı:** WSL içindeysen Windows'taki Tailscale'e "bu porta gelenleri WSL'e ilet" ayarını kendisi yapar (`tailscale serve`).
- **Ollama:** çalışıyor mu, ajanın modeli indirilmiş mi bakar; model yoksa indirir.
- **Panel:** ulaşılabiliyor mu bakar. Panel kapalıysa nedenini söyler, ajanı yine de başlatır; panel açılınca ajan kendiliğinden bağlanır.

Terminal açık kaldığı sürece ajan çalışır, kapatmak için `Ctrl+C`.

**Çift tıklamayla başlatmak için** bir kere şunu çalıştır:

```bash
python3 join.py --kisayol
```

Masaüstüne bir kısayol konur:

| Sistem | Kısayol |
|---|---|
| Windows / WSL | `CM6453 Ajan.bat` |
| macOS | `CM6453 Ajan.command` |

Bundan sonra ajanı başlatmak için ona çift tıklaman yeterli.

Yalnızca kontrol etmek için (ajanı başlatmadan): `python3 join.py --kontrol`.

**İlayda** (integration, S4-02):
```bash
python worker-agents/common/agent_server.py --name agent_ilayda --category integration --port 8105 --model gemma3:4b --master-url http://100.76.63.71:8000
```
Integration ajanı yapımın son adımıdır: diğer dört ajanın dosyalarını birbirine karşı kontrol eder ve `integration/report.md` raporunu üretir ([ayrıntılar](../worker-agents/integration-agent/README.md)).

Windows'ta `python3` yerine `python` yazın.

**WSL kullananlar için:** Tailscale Windows'ta, ajan WSL'de çalışıyorsa panel ajana doğrudan ulaşamaz. `join.py` bunu Windows'taki `tailscale.exe` ile kendisi çözer. Çözemezse ekrana Windows PowerShell'de çalıştırılacak tek satırı yazar:

```powershell
tailscale serve --bg --tcp 8103 tcp://localhost:8103
```

Komuttaki port senin ajanının portu olmalı. Ollama Windows'ta kuruluysa WSL'den erişilebilmesi için Windows'ta `OLLAMA_HOST=0.0.0.0` ayarlanmalı ya da Ollama WSL'e kurulmalı; `join.py` hangisinin gerektiğini söyler.

<details>
<summary>Elle başlatma komutları (join.py olmadan)</summary>

```bash
python3 worker-agents/common/agent_server.py --name agent_esra --category database --port 8103 --model qwen2.5-coder:7b --master-url http://100.76.63.71:8000
python3 worker-agents/common/agent_server.py --name agent_merve --category backend --port 8102 --model gemma3:4b --master-url http://100.76.63.71:8000
python3 worker-agents/common/agent_server.py --name agent_melisa --category frontend --port 8101 --model qwen2.5-coder:7b --master-url http://100.76.63.71:8000
```

</details>

İlk çalıştırmada işletim sistemi ağ izni isteyebilir:
- **macOS:** "Python gelen bağlantıları kabul etsin mi?" → **İzin Ver**
- **Windows:** Windows Güvenlik Duvarı penceresi → **Özel ağlar** işaretli olsun → **Erişime izin ver**

## 3. Panel (Turgay): sistemi başlatın

```bash
python3 start.py --tailscale
```

Terminal, ekip arkadaşlarının çalıştırması gereken komutları da yazdırır. Panel `http://localhost:8000` adresinde açılır.

**Panelden geçiş:** `python3 start.py --tailscale` ile başlattıysanız sağ üstteki **Yerel / Tailscale** düğmesiyle yeniden başlatmadan geçebilirsiniz.

- **Tailscale'e geçince:**
  - Uzaktaki ajanlar bu bilgisayarda durdurulur.
  - Panel, uzak ajanların sonuç gönderebilmesi için bu bilgisayarın Tailscale IP'sinde de dinlemeye başlar.
  - "Tailscale bağlantısı" kartında her ajan sahibinin komutu (Kopyala düğmesiyle) ve ajanın bağlanıp bağlanmadığı görünür.
- **Yerel'e dönünce:** ajanlar yeniden bu bilgisayarda başlar.
- **Yapım sürerken geçiş yapılamaz.**

Panelde her uzak ajan için "uzak ajan olarak izleniyor" mesajı görünür. Ajanı başlatılmış olanların kartı birkaç saniye içinde **Çevrimiçi** olur.

## 4. Deneme

1. Önce **Sahte LLM** ile bir gereksinim gönderin. Yapım kartında görevler sırayla uzak ajanlara gitmeli ve 5/5 tamamlanmalı (database → backend → frontend + testing → integration). Bu deneme ağın ve mesajlaşmanın çalıştığını gösterir.
2. Sonra **Ollama** ile deneyin. Ajanlar kendi modelleriyle kod üretir; üretilen dosyalar yapım kartında görünür. Son adımda integration ajanı dosyaların birbirine uyup uymadığını raporlar; uyumsuzluk bulursa adım "Başarısız" olur ve sebebi kartta yazar. Bu da bir ağ sorunu değildir, raporun kendisidir.

## Sorun giderme

| Belirti | Kontrol |
|---|---|
| Ajan kartı **Çevrimdışı** kalıyor | Ajanın terminali açık mı? Panelin bilgisayarından `curl http://<ajan-IP>:<port>/heartbeat` cevap veriyor mu? Cevap yoksa güvenlik duvarı izni ya da Tailscale bağlantısı eksiktir. |
| Görev gidiyor ama hiç bitmiyor | Ajan sonucu panele gönderemiyordur. Ajan terminalinde "Sonuç gönderilemedi" uyarısı var mı? Panel `--tailscale` (ya da `--host 0.0.0.0`) ile mi başlatıldı? Ajanın `--master-url` adresi doğru mu? Ajanın bilgisayarından `curl http://100.76.63.71:8000/api/system` deneyin. |
| Ajan başlarken "Address already in use" | Aynı ajan zaten açık. Eski terminali kapatın. |
| Gerçek modda "ajanın modeli tanımlı değil" | Ajan `--model` olmadan başlatılmış. |
| Gerçek modda "Ollama hatası: 404" | O bilgisayarda `ollama pull <model>` yapılmamış. |
| Tailscale'de cihaz gri | Cihaz uyku modunda ya da Tailscale kapalı. |
