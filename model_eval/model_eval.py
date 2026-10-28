"""
CM6453 Sprint 2 — Model Capability Evaluation (S2-02)
=====================================================
Bağımsız script: master-agent koduna HİÇ bağlı değil. Sadece Ollama + requests.

Kullanım (her model ayrı çalıştırılır, cihaz arada dinlenebilir):
    python3 model_eval.py qwen2.5-coder:7b
    python3 model_eval.py deepseek-r1:7b
    python3 model_eval.py llama3.2:3b

Gereken: pip install requests   (Ollama açık olmalı: localhost:11434)

3 kategori test edilir, her biri 0-100 puan:
  coding    : modele fonksiyon yazdırılır, kod gerçekten çalıştırılıp test edilir
  reasoning : gereksinim -> 4 alt görev (frontend/backend/database/testing) JSON'u
  context   : uzun bir metinden belirli bilgileri doğru çekip JSON'a koyma

Sonuçlar model_eval_sonuclari.json dosyasına BİRİKEREK yazılır
(bir modeli tekrar çalıştırırsan sadece onun satırı güncellenir).
Ham cevaplar model_eval_debug/ klasörüne kaydedilir.
"""
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

OLLAMA_URL = "http://localhost:11434/api/generate"
OUT_FILE = Path("model_eval_sonuclari.json")
DEBUG_DIR = Path("model_eval_debug")

# --------------------------------------------------------------------------
# Ollama çağrısı
# --------------------------------------------------------------------------
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def is_reasoning_model(model):
    return any(k in model.lower() for k in ("deepseek-r1", "qwq", "-r1"))


def ask(model, prompt, json_mode=False):
    """Modele tek prompt gönderir. (cevap_metni, süre_sn, token_per_sn) döndürür.
    Reasoning modellerinde <think>...</think> bloğu temizlenir."""
    timeout = 400 if is_reasoning_model(model) else 180
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0.2},
    }
    if json_mode and not is_reasoning_model(model):
        # Reasoning modelleri JSON moduna zorlanınca düşünemiyor; onlara
        # JSON'u prompt ile istiyoruz, sonra metnin içinden ayıklıyoruz.
        payload["format"] = "json"

    start = time.time()
    r = requests.post(OLLAMA_URL, json=payload, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    elapsed = time.time() - start

    text = data.get("response", "")
    text = _THINK_RE.sub("", text).strip()
    # Yeni Ollama sürümleri düşünmeyi ayrı alana koyabiliyor; cevap boşsa kontrol et
    if not text and data.get("thinking"):
        text = data["thinking"]

    tps = None
    if data.get("eval_count") and data.get("eval_duration"):
        tps = round(data["eval_count"] / (data["eval_duration"] / 1e9), 1)
    return text, elapsed, tps


# --------------------------------------------------------------------------
# Yardımcılar
# --------------------------------------------------------------------------
def extract_json(text):
    """Metnin içindeki ilk geçerli JSON objesini bulur."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).rstrip("`").strip()
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        pass
    # Metnin içinde gömülü { ... } ara
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1], strict=False)
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


def extract_code(text):
    """```python ... ``` bloğunu ya da düz kodu ayıklar."""
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.DOTALL)
    if m:
        return m.group(1).strip()
    obj = extract_json(text)
    if isinstance(obj, dict):
        for key in ("code", "solution", "answer"):
            if isinstance(obj.get(key), str):
                return obj[key].strip()
    return text.strip()


def run_python(code, test_code, timeout=20):
    """Kodu + testleri ayrı bir süreçte çalıştırır. Geçerse True."""
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "check.py"
        f.write_text(code + "\n\n" + test_code + "\nprint('OK')\n", encoding="utf-8")
        try:
            res = subprocess.run([sys.executable, str(f)], capture_output=True,
                                 text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, "zaman aşımı"
        ok = res.returncode == 0 and "OK" in res.stdout
        return ok, (res.stderr.strip().splitlines() or [""])[-1]


def save_debug(model, name, text):
    DEBUG_DIR.mkdir(exist_ok=True)
    safe = model.replace(":", "_").replace("/", "_")
    (DEBUG_DIR / f"{safe}_{name}.txt").write_text(text, encoding="utf-8")


# --------------------------------------------------------------------------
# 1) CODING testi
# --------------------------------------------------------------------------
CODING_TASKS = [
    {
        "name": "reverse_list",
        "prompt": "Write a Python function `reverse_words(s)` that returns the words of "
                  "string s in reverse order, separated by single spaces. Extra spaces "
                  "between words must be ignored. Return only the code in a ```python block.",
        "test": "assert reverse_words('hello world') == 'world hello'\n"
                "assert reverse_words('  a   b  c ') == 'c b a'\n"
                "assert reverse_words('') == ''",
    },
    {
        "name": "is_valid_brackets",
        "prompt": "Write a Python function `is_balanced(s)` that returns True if every "
                  "bracket in s ('()', '[]', '{}') is correctly opened and closed, else False. "
                  "Other characters are ignored. Return only the code in a ```python block.",
        "test": "assert is_balanced('([]{})') is True\n"
                "assert is_balanced('([)]') is False\n"
                "assert is_balanced('a(b)c') is True\n"
                "assert is_balanced('((') is False",
    },
    {
        "name": "group_by",
        "prompt": "Write a Python function `group_by_category(items)` where items is a list "
                  "of dicts with keys 'name' and 'category'. Return a dict mapping each "
                  "category to a sorted list of names. Return only the code in a ```python block.",
        "test": "r = group_by_category([{'name':'b','category':'x'},{'name':'a','category':'x'},"
                "{'name':'c','category':'y'}])\n"
                "assert r == {'x':['a','b'], 'y':['c']}\n"
                "assert group_by_category([]) == {}",
    },
    {
        "name": "sql_schema",
        "prompt": "Write Python code that uses sqlite3 to create an in-memory database "
                  "connection named `conn` with two tables: `authors(id INTEGER PRIMARY KEY, "
                  "name TEXT NOT NULL)` and `books(id INTEGER PRIMARY KEY, title TEXT NOT NULL, "
                  "author_id INTEGER REFERENCES authors(id))`. Insert one author 'Orhan' and "
                  "one book 'Kar' by that author. Keep `conn` open at the end (do not close it "
                  "and do not use it as a context manager). Return only the code in a ```python block.",
        "test": "row = conn.execute('SELECT b.title, a.name FROM books b JOIN authors a "
                "ON a.id=b.author_id').fetchone()\n"
                "assert row == ('Kar', 'Orhan')",
    },
]


def test_coding(model):
    passed, times, tps_list = 0, [], []
    for t in CODING_TASKS:
        try:
            text, sec, tps = ask(model, t["prompt"])
        except requests.RequestException as e:
            print(f"   [coding:{t['name']}] HATA: {e}")
            continue
        times.append(sec)
        if tps:
            tps_list.append(tps)
        save_debug(model, f"coding_{t['name']}", text)
        ok, err = run_python(extract_code(text), t["test"])
        print(f"   [coding:{t['name']}] {'GEÇTİ' if ok else 'KALDI'} ({sec:.0f}sn){'' if ok else ' -> ' + err}")
        passed += ok
    return round(100 * passed / len(CODING_TASKS)), times, tps_list


# --------------------------------------------------------------------------
# 2) REASONING testi — Master Agent'ın gerçek işi: gereksinimi böl
# --------------------------------------------------------------------------
CATEGORIES = {"frontend", "backend", "database", "testing"}

BREAKDOWN_PROMPT = """You are a software project manager.
Split the requirement below into exactly 4 subtasks, one per category:
frontend, backend, database, testing.

Respond ONLY with JSON in this exact format, nothing else:
{{"tasks": [
  {{"category": "frontend", "title": "short title", "description": "what to build", "priority": 1}},
  {{"category": "backend",  "title": "...", "description": "...", "priority": 2}},
  {{"category": "database", "title": "...", "description": "...", "priority": 3}},
  {{"category": "testing",  "title": "...", "description": "...", "priority": 4}}
]}}

Requirement: {req}"""

REQUIREMENTS = [
    ("Online kütüphane: üyeler kitap arar, ödünç alır, iade eder",
     ["kitap", "book", "ödünç", "loan", "borrow"]),
    ("Blog uygulaması: yazı yazma, yorum yapma, kullanıcı girişi",
     ["yazı", "post", "yorum", "comment", "blog"]),
    ("Öğrencilerin ödev yükleyip öğretmenin not verdiği platform",
     ["ödev", "assignment", "not", "grade", "submission"]),
    ("Küçük e-ticaret: ürün listesi, sepet, ödeme",
     ["ürün", "product", "sepet", "cart", "ödeme", "payment"]),
    ("Kanban panosu: görev kartları, sütunlar, sürükle bırak",
     ["kart", "card", "görev", "task", "kanban", "sütun", "column"]),
]


def score_breakdown(obj, keywords):
    """0-4 puan: JSON doğru mu, 4 kategori tam mı, alanlar dolu mu, konuyla ilgili mi."""
    if not isinstance(obj, dict) or not isinstance(obj.get("tasks"), list):
        return 0
    tasks = [t for t in obj["tasks"] if isinstance(t, dict)]
    score = 1  # geçerli JSON + tasks listesi
    cats = {t.get("category") for t in tasks}
    if cats == CATEGORIES and len(tasks) == 4:
        score += 1
    if all(t.get("title") and t.get("description") for t in tasks):
        score += 1
    blob = json.dumps(tasks, ensure_ascii=False).lower()
    if any(k in blob for k in keywords):
        score += 1  # gereksinimle gerçekten ilgili mi (alakasız genel çıktı değil)
    return score


def test_reasoning(model):
    total, times, tps_list = 0, [], []
    for i, (req, kws) in enumerate(REQUIREMENTS):
        try:
            text, sec, tps = ask(model, BREAKDOWN_PROMPT.format(req=req), json_mode=True)
        except requests.RequestException as e:
            print(f"   [reasoning:{i}] HATA: {e}")
            continue
        times.append(sec)
        if tps:
            tps_list.append(tps)
        save_debug(model, f"reasoning_{i}", text)
        s = score_breakdown(extract_json(text), kws)
        print(f"   [reasoning:{i}] {s}/4 ({sec:.0f}sn)")
        total += s
    return round(100 * total / (4 * len(REQUIREMENTS))), times, tps_list


# --------------------------------------------------------------------------
# 3) CONTEXT testi — uzun metinden doğru bilgiyi çekme
# --------------------------------------------------------------------------
LONG_DOC = """
PROJE TOPLANTI NOTLARI — 3 Ekim

Toplantıya altı kişi katıldı. İlk yarım saat geçen haftanın demo sonuçları konuşuldu;
demo genel olarak olumlu karşılandı ancak arayüzde yükleme süreleri uzun bulundu.
Ardından veritabanı konusu açıldı. Başta PostgreSQL düşünülse de kurulum kolaylığı
nedeniyle ilk aşamada SQLite kullanılmasına karar verildi. Bu kararın Sprint 3'te
tekrar değerlendirilmesi planlandı.

Bütçe kısmında, sunucu kiralama için ayda en fazla 40 dolar harcanabileceği belirtildi.
Bir ara 60 dolarlık bir paket önerildi ama reddedildi. Ayrıca tasarım için ücretli bir
ikon paketi alınmasına gerek görülmedi.

Teslim tarihleri: Sprint 2 raporu 24 Ekim'de, Sprint 3 demosu 7 Kasım'da yapılacak.
Final sunumu ise 5 Aralık olarak belirlendi. Sprint 2 raporundan Melisa sorumlu olacak;
Okan test raporunu hazırlayacak. Merve arayüz performans sorununu inceleyecek.

Son olarak, haftalık toplantıların Cumartesi yerine Pazar 20:00'de yapılması önerildi
ancak oylamada mevcut düzen (Cumartesi 14:00) korundu.
"""

CONTEXT_PROMPT = """Read the meeting notes below and answer ONLY with JSON with these keys:
"database" (the database chosen for now), "max_budget_usd" (number),
"sprint2_report_date", "sprint2_report_owner", "meeting_time" (final decided weekly meeting day and time).

NOTES:
{doc}"""

CONTEXT_EXPECT = {
    "database": ["sqlite"],
    "max_budget_usd": ["40"],
    "sprint2_report_date": ["24"],
    "sprint2_report_owner": ["melisa"],
    "meeting_time": ["cumartesi", "saturday", "14"],
}


def test_context(model):
    try:
        text, sec, tps = ask(model, CONTEXT_PROMPT.format(doc=LONG_DOC), json_mode=True)
    except requests.RequestException as e:
        print(f"   [context] HATA: {e}")
        return 0, [], []
    save_debug(model, "context", text)
    obj = extract_json(text) or {}
    correct = 0
    for key, accepted in CONTEXT_EXPECT.items():
        val = str(obj.get(key, "")).lower()
        hit = any(a in val for a in accepted)
        # Tuzak cevaplar: 60 dolar, PostgreSQL, Pazar
        if key == "max_budget_usd" and "60" in val:
            hit = False
        if key == "database" and "postgres" in val:
            hit = False
        if key == "meeting_time" and ("pazar" in val or "sunday" in val):
            hit = False
        correct += hit
        print(f"   [context:{key}] {'DOĞRU' if hit else 'YANLIŞ'} -> {obj.get(key)!r}")
    return round(100 * correct / len(CONTEXT_EXPECT)), [sec], [tps] if tps else []


# --------------------------------------------------------------------------
# Ana akış
# --------------------------------------------------------------------------
def check_ollama(model):
    try:
        tags = requests.get("http://localhost:11434/api/tags", timeout=5).json()
    except requests.RequestException:
        sys.exit("Ollama'ya bağlanılamadı. Ollama açık mı? (ollama serve)")
    names = {m["name"] for m in tags.get("models", [])}
    if model not in names and f"{model}:latest" not in names:
        sys.exit(f"'{model}' yüklü değil. Önce: ollama pull {model}\nYüklü olanlar: {sorted(names)}")


def main():
    if len(sys.argv) < 2:
        sys.exit("Kullanım: python3 model_eval.py <model_adı>   (ör. qwen2.5-coder:7b)")
    model = sys.argv[1]
    check_ollama(model)

    print(f"\n=== {model} ===")
    print("Isınma çağrısı (model belleğe yükleniyor)...")
    ask(model, "Say OK.")

    print("\n[1/3] Coding")
    coding, t1, s1 = test_coding(model)
    print("\n[2/3] Reasoning")
    reasoning, t2, s2 = test_reasoning(model)
    print("\n[3/3] Context")
    context, t3, s3 = test_context(model)

    all_t, all_s = t1 + t2 + t3, s1 + s2 + s3
    row = {
        "model": model,
        "coding": coding,
        "reasoning": reasoning,
        "context": context,
        "ortalama_sure_sn": round(sum(all_t) / len(all_t), 1) if all_t else None,
        "token_per_sn": round(sum(all_s) / len(all_s), 1) if all_s else None,
        "tarih": time.strftime("%Y-%m-%d %H:%M"),
    }

    results = []
    if OUT_FILE.exists():
        try:
            results = json.loads(OUT_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            results = []
    results = [r for r in results if r.get("model") != model] + [row]
    OUT_FILE.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== SONUÇ ===")
    print(json.dumps(row, ensure_ascii=False, indent=2))
    print(f"\nTüm sonuçlar: {OUT_FILE.resolve()}")
    print("\nModel     | Coding | Reasoning | Context | sn/çağrı | tok/sn")
    for r in results:
        print(f"{r['model'][:20]:20} | {r['coding']:6} | {r['reasoning']:9} | "
              f"{r['context']:7} | {r['ortalama_sure_sn']!s:8} | {r['token_per_sn']}")


if __name__ == "__main__":
    main()