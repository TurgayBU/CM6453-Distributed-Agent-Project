"""
Ekip modunu tek bilgisayarda denemek: bu bilgisayarda birkaç "ekip arkadaşı" başlatır.

Her biri, ekip arkadaşının panelinde "Ekibe katıl → Aktif et" dendiğinde çalışan kodun
aynısıdır (worker-agents/common/pool_worker.py): Master'a "iş var mı?" diye sorar, görevi
bu bilgisayarın Ollama'sıyla çalıştırır, sonucu Master'a gönderir.

Kullanım (Master paneli açıkken ve sağ üstte "Ekip" seçiliyken, ayrı bir terminalde):
    python3 ekip_deneme.py                     # 3 kişi: deneme-esra, deneme-merve, deneme-okan
    python3 ekip_deneme.py --kisi 2
    python3 ekip_deneme.py --tailscale         # Master'a Tailscale adresinden bağlan (ağ yolunu da dener)
    python3 ekip_deneme.py --model qwen2.5-coder:7b
Kapatmak: Ctrl+C (hepsi ekipten ayrılır).
"""
import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "worker-agents" / "common"))

from shared import config  # noqa: E402
import pool_worker  # noqa: E402

NAMES = ["deneme-esra", "deneme-merve", "deneme-okan", "deneme-melisa", "deneme-ilayda", "deneme-mahmut"]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Ekip modunu tek bilgisayarda dene")
    p.add_argument("--kisi", type=int, default=3, help="Kaç ekip arkadaşı (1-6)")
    p.add_argument("--master", default=None, help="Master adresi (varsayılan http://127.0.0.1:8000)")
    p.add_argument("--port", type=int, default=8000, help="Master panelinin portu")
    p.add_argument("--tailscale", action="store_true",
                   help="Master'a bu bilgisayarın Tailscale adresinden bağlan")
    p.add_argument("--model", action="append", default=None,
                   help="Kullanılacak model (birden çok verilebilir; varsayılan: Ollama'daki modeller)")
    args = p.parse_args(argv)

    if args.master:
        master = args.master
    elif args.tailscale:
        ip = pool_worker.local_tailscale_ip() or config.PANEL_TAILSCALE_IP
        master = f"http://{ip}:{args.port}"
    else:
        master = f"http://127.0.0.1:{args.port}"

    ollama_url, models = pool_worker.find_ollama()
    if models is None:
        print(f"Ollama'ya ulaşılamadı ({ollama_url}). Ollama'yı açın.")
        print("(Yalnızca akışı görmek için Master'da 'Sahte LLM' seçerseniz Ollama gerekmez.)")
        models = []
    chosen = args.model or models
    if not chosen:
        print("Model yok: 'ollama pull qwen2.5-coder:7b' ile indirin ya da --model verin.")
        return 1

    count = max(1, min(args.kisi, len(NAMES)))
    workers = []
    for i in range(count):
        model = chosen[i % len(chosen)]
        w = pool_worker.PoolWorker(master, NAMES[i], model, ollama_url=ollama_url)
        w.start()
        workers.append(w)
        print(f"  {w.name:15} model: {model}")
    print(f"\n{count} kişi {master} adresindeki Master'a katılıyor. Master panelinde "
          "'Ekip bilgisayarları' kartına bakın, sonra bir gereksinim yazıp çalıştırın.\n"
          "Bir kişinin bilgisayarı kapanmış gibi denemek için: bu terminali kapatıp yeniden açın.\n"
          "Kapatmak: Ctrl+C\n")
    last = None
    try:
        while True:
            time.sleep(2)
            lines = []
            for w in workers:
                st = w.status()
                if not st["connected"]:
                    state = f"BAĞLI DEĞİL: {st['error'] or 'bağlanıyor...'}"
                elif not st["team_mode"]:
                    state = f"bağlı ama: {st['error'] or 'Master ekip modunda değil'}"
                elif st["current_task"]:
                    state = f"çalışıyor → {st['current_task']['category']}: {st['current_task']['title']}"
                else:
                    state = "boşta"
                lines.append(f"  {w.name:15} {state}  (biten: {st['done']})")
            if lines != last:
                print(time.strftime("%H:%M:%S"))
                print("\n".join(lines))
                last = lines
    except KeyboardInterrupt:
        print("\nEkipten ayrılınıyor...")
        for w in workers:
            w.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
