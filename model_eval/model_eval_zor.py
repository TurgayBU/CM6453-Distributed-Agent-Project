"""
CM6453 Sprint 2 — ZOR Model Değerlendirmesi (S2-02)
===================================================
model_eval.py'nin zor sürümü. Bağımsız: master-agent koduna bağlı değil.

Kullanım (her model ayrı, arada cihaz dinlenebilir):
    python3 model_eval_zor.py qwen2.5-coder:7b
    python3 model_eval_zor.py gemma3:4b

Neden ayrı bir test? Kolay testte qwen2.5-coder:7b ile gemma3:4b birebir
aynı puanı aldı (tavan etkisi). Bu sürüm kısmi puan verir, böylece modeller
arasındaki fark görünür.

  CODING (6 görev, her görevde 4-7 kontrol, kısmi puan)
    LRU cache, eval() kullanmadan ifade hesaplayıcı, aralık birleştirme,
    bağımlılık sıralaması (döngü tespiti), süre ayrıştırma, SQL sorgusu
  REASONING (Master Agent'ın gerçek işi)
    2 bağımlılıklı görev planı (10'ar kural) + 2 ajan atama bulmacası
    (yetenek puanı, kapasite, meşgul ajan kuralları; tek doğru cevap var)
  CONTEXT (15 soru)
    Kararların sonradan değiştiği uzun notlar, sayılar, tuzaklar,
    birden çok yere dağılmış bilgiyi birleştirme

Sonuçlar model_eval_zor_sonuclari.json dosyasına birikerek yazılır.
Ham cevaplar model_eval_zor_debug/ klasörüne kaydedilir.
"""
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

OLLAMA = "http://localhost:11434"
OUT_FILE = Path("model_eval_zor_sonuclari.json")
DEBUG_DIR = Path("model_eval_zor_debug")
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)

# --no-think verilirse Ollama'ya "think": false gönderilir (qwen3/qwen3.5,
# deepseek-r1 gibi düşünen modellerde gizli düşünmeyi kapatır).
THINK = None
HIDDEN_THINK_CHARS = [0]


# ==========================================================================
# Ollama ve yardımcılar
# ==========================================================================
def is_reasoning_model(model):
    return any(k in model.lower() for k in ("deepseek-r1", "qwq", "-r1"))


def ask(model, prompt, json_mode=False):
    timeout = 600 if is_reasoning_model(model) else 240
    payload = {"model": model, "prompt": prompt, "stream": False,
               "options": {"temperature": 0.2, "num_ctx": 4096}}
    if THINK is not None:
        payload["think"] = THINK
    if json_mode and (THINK is False or not is_reasoning_model(model)):
        payload["format"] = "json"
    start = time.time()
    r = requests.post(f"{OLLAMA}/api/generate", json=payload, timeout=timeout)
    if r.status_code >= 400:
        raise requests.HTTPError(f"{r.status_code}: {r.text[:200]}")
    data = r.json()
    elapsed = time.time() - start
    raw = data.get("response", "")
    hidden = len(data.get("thinking") or "") + sum(len(m) for m in _THINK_RE.findall(raw))
    HIDDEN_THINK_CHARS[0] += hidden
    text = _THINK_RE.sub("", raw).strip()
    tps = None
    if data.get("eval_count") and data.get("eval_duration"):
        tps = round(data["eval_count"] / (data["eval_duration"] / 1e9), 1)
    return text, elapsed, tps


def extract_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).rstrip("`").strip()
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        pass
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


def _compiles(code):
    try:
        compile(code, "<model>", "exec")
        return True
    except SyntaxError:
        return False


def extract_code(text):
    """Olası kod bloklarını toplar, derlenebilen en uzununu seçer.
    (Model prompt'u docstring'e kopyalayıp içine ``` koyabiliyor; o zaman
    kısa eşleşme kodu ortadan keser, uzun eşleşme doğru olur.)"""
    candidates = re.findall(r"```(?:python|py)?[ \t]*\n(.*?)```", text, re.DOTALL)
    greedy = re.search(r"```(?:python|py)?[ \t]*\n(.*)```", text, re.DOTALL)
    if greedy:
        candidates.append(greedy.group(1))
    candidates = [c.strip() for c in candidates if c.strip()]
    good = [c for c in candidates if _compiles(c)]
    if good:
        return max(good, key=len)
    if candidates:
        return max(candidates, key=len)
    obj = extract_json(text)
    if isinstance(obj, dict):
        for key in ("code", "solution", "answer"):
            if isinstance(obj.get(key), str):
                return obj[key].strip()
    return text.strip()


def save_debug(model, name, text):
    DEBUG_DIR.mkdir(exist_ok=True)
    safe = model.replace(":", "_").replace("/", "_")
    (DEBUG_DIR / f"{safe}_{name}.txt").write_text(text, encoding="utf-8")


class Tracker:
    """Süre ve hız istatistiklerini toplar."""
    def __init__(self):
        self.times, self.tps = [], []

    def add(self, sec, tps):
        self.times.append(sec)
        if tps:
            self.tps.append(tps)


# ==========================================================================
# 1) CODING — kısmi puanlı
# ==========================================================================
_HARNESS = r'''

# ---------------- test harness ----------------
import json as _json
_results = []
for _i, _check in enumerate(_CHECKS):
    try:
        exec(_check, dict(globals()))
        _results.append(True)
    except Exception as _e:
        _results.append(False)
print("__RESULT__" + _json.dumps(_results))
'''

CODING_TASKS = [
    {
        "name": "lru_cache",
        "n_pos": 5,  # ilk 5 kontrol geçerli girdiler; kalanı hata durumları
        "prompt": "Implement a Python class `LRUCache` with `__init__(self, capacity)`, "
                  "`get(self, key)` and `put(self, key, value)`. `get` returns the value or -1 "
                  "if the key is missing. When the cache exceeds capacity, evict the least "
                  "recently used key. Both `get` (on a hit) and `put` count as a use; `put` on an "
                  "existing key updates its value. Return only the code in a ```python block.",
        "setup": "",
        "checks": [
            "c=LRUCache(2); c.put(1,1); c.put(2,2); assert c.get(1)==1",
            "c=LRUCache(2); c.put(1,1); c.put(2,2); c.get(1); c.put(3,3)\n"
            "assert c.get(2)==-1 and c.get(1)==1 and c.get(3)==3",
            "c=LRUCache(2); c.put(1,1); c.put(2,2); c.put(1,10); c.put(3,3)\n"
            "assert c.get(1)==10 and c.get(2)==-1",
            "c=LRUCache(1); c.put(1,1); c.put(2,2); assert c.get(1)==-1 and c.get(2)==2",
            "c=LRUCache(2); assert c.get(5)==-1",
        ],
        "forbid": [],
    },
    {
        "name": "expression_eval",
        "n_pos": 6,  # ilk 6 kontrol geçerli girdiler; kalanı hata durumları
        "prompt": "Write a Python function `evaluate(expr)` that computes an arithmetic "
                  "expression string and returns a float. Support + - * /, parentheses, unary "
                  "minus, spaces, and correct operator precedence (left-associative). You MUST NOT "
                  "use eval, exec or compile. Raise ValueError for malformed expressions. "
                  "Return only the code in a ```python block.",
        "setup": "",
        "checks": [
            "assert abs(evaluate('2+3*4')-14)<1e-9",
            "assert abs(evaluate('(2+3)*4')-20)<1e-9",
            "assert abs(evaluate(' -3 + 5 ')-2)<1e-9",
            "assert abs(evaluate('10/4')-2.5)<1e-9",
            "assert abs(evaluate('8-3-2')-3)<1e-9",
            "assert abs(evaluate('2*(3+(4-1))/-2')+6)<1e-9",
            "ok=False\ntry:\n    evaluate('2+*3')\nexcept ValueError:\n    ok=True\nassert ok",
        ],
        "forbid": [r"\beval\s*\(", r"\bexec\s*\(", r"\bcompile\s*\("],
    },
    {
        "name": "merge_intervals",
        "n_pos": 5,  # ilk 5 kontrol geçerli girdiler; kalanı hata durumları
        "prompt": "Write a Python function `merge_intervals(intervals)` that takes a list of "
                  "[start, end] pairs (possibly unsorted) and returns a new list of merged "
                  "[start, end] lists sorted by start. Intervals that overlap OR touch "
                  "(e.g. [1,4] and [4,5]) must be merged. Return only the code in a ```python block.",
        "setup": "",
        "checks": [
            "assert [list(x) for x in merge_intervals([[1,3],[2,6],[8,10],[15,18]])]==[[1,6],[8,10],[15,18]]",
            "assert [list(x) for x in merge_intervals([[1,4],[4,5]])]==[[1,5]]",
            "assert [list(x) for x in merge_intervals([[5,7],[1,2]])]==[[1,2],[5,7]]",
            "assert list(merge_intervals([]))==[]",
            "assert [list(x) for x in merge_intervals([[1,10],[2,3],[4,5]])]==[[1,10]]",
        ],
        "forbid": [],
    },
    {
        "name": "topo_order",
        "n_pos": 3,  # ilk 3 kontrol geçerli girdiler; kalanı hata durumları
        "prompt": "Write a Python function `topo_order(deps)` where deps is a dict mapping a task "
                  "name to the list of task names it depends on. Return a list containing every "
                  "task exactly once (including tasks that only appear as dependencies) such that "
                  "each task comes after all of its dependencies. Raise ValueError if there is a "
                  "cycle (including a task depending on itself). Return only the code in a ```python block.",
        "setup": "def _valid(o, d):\n"
                 "    nodes=set(d)|{x for v in d.values() for x in v}\n"
                 "    if set(o)!=nodes or len(o)!=len(set(o)): return False\n"
                 "    pos={n:i for i,n in enumerate(o)}\n"
                 "    return all(pos[x]<pos[k] for k,v in d.items() for x in v)\n",
        "checks": [
            "d={'api':['db'],'ui':['api'],'db':[],'tests':['ui','api']}\nassert _valid(list(topo_order(d)),d)",
            "d={'a':['b'],'b':['c']}\nassert _valid(list(topo_order(d)),d)",
            "assert list(topo_order({}))==[]",
            "ok=False\ntry:\n    topo_order({'a':['b'],'b':['a']})\nexcept ValueError:\n    ok=True\nassert ok",
            "ok=False\ntry:\n    topo_order({'a':['a']})\nexcept ValueError:\n    ok=True\nassert ok",
        ],
        "forbid": [],
    },
    {
        "name": "parse_duration",
        "n_pos": 3,  # ilk 3 kontrol geçerli girdiler; kalanı hata durumları
        "prompt": "Write a Python function `parse_duration(s)` that converts strings like "
                  "'1h30m15s', '45m' or '2h5s' to a total number of seconds (int). Units are h, m, s; "
                  "each unit may appear at most once and they must appear in the order h, m, s. "
                  "Raise ValueError for an empty string, unknown units, wrong order (e.g. '30m1h') "
                  "or repeated units (e.g. '5m5m'). Return only the code in a ```python block.",
        "setup": "",
        "checks": [
            "assert parse_duration('1h30m15s')==5415",
            "assert parse_duration('45m')==2700",
            "assert parse_duration('2h5s')==7205",
            "ok=False\ntry:\n    parse_duration('')\nexcept ValueError:\n    ok=True\nassert ok",
            "ok=False\ntry:\n    parse_duration('1x')\nexcept ValueError:\n    ok=True\nassert ok",
            "ok=False\ntry:\n    parse_duration('30m1h')\nexcept ValueError:\n    ok=True\nassert ok",
            "ok=False\ntry:\n    parse_duration('5m5m')\nexcept ValueError:\n    ok=True\nassert ok",
        ],
        "forbid": [],
    },
    {
        "name": "sql_top_authors",
        "n_pos": 4,  # ilk 4 kontrol geçerli girdiler; kalanı hata durumları
        "prompt": "Write a Python function `top_authors(conn, n)` for an sqlite3 connection with "
                  "tables `authors(id, name)` and `books(id, title, author_id)`. Return a list of "
                  "(name, book_count) tuples for the top n authors, ordered by book_count descending, "
                  "ties broken by name ascending. Authors with zero books must be included with "
                  "count 0. If n is 0 return an empty list. Do not create tables or insert data; "
                  "they already exist. Return only the code in a ```python block.",
        "setup": "import sqlite3 as _sq\n"
                 "_conn=_sq.connect(':memory:')\n"
                 "_conn.executescript('''\n"
                 "CREATE TABLE authors(id INTEGER PRIMARY KEY, name TEXT);\n"
                 "CREATE TABLE books(id INTEGER PRIMARY KEY, title TEXT, author_id INTEGER);\n"
                 "INSERT INTO authors VALUES (1,'Elif'),(2,'Orhan'),(3,'Ahmet'),(4,'Sabahattin'),(5,'Zeynep');\n"
                 "INSERT INTO books(title,author_id) VALUES ('a',2),('b',2),('c',2),('d',1),('e',1),"
                 "('f',3),('g',3),('h',4);\n"
                 "''')\n",
        "checks": [
            "assert [tuple(r) for r in top_authors(_conn,2)]==[('Orhan',3),('Ahmet',2)]",
            "assert [tuple(r) for r in top_authors(_conn,3)]==[('Orhan',3),('Ahmet',2),('Elif',2)]",
            "assert [tuple(r) for r in top_authors(_conn,5)][-1]==('Zeynep',0)",
            "assert list(top_authors(_conn,0))==[]",
        ],
        "forbid": [],
    },
]


def run_checks(code, task, timeout=20):
    """Kodu çalıştırır, kaç kontrolün geçtiğini döndürür (geçen, toplam, not)."""
    total = len(task["checks"])
    for pat in task["forbid"]:
        if re.search(pat, code):
            return 0, total, f"yasaklı kullanım: {pat}"
    program = (task["setup"] + "\n" + code + "\n\n_CHECKS = " + repr(task["checks"]) + _HARNESS)
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "check.py"
        f.write_text(program, encoding="utf-8")
        try:
            res = subprocess.run([sys.executable, str(f)], capture_output=True,
                                 text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 0, total, "zaman aşımı (sonsuz döngü?)"
    m = re.search(r"__RESULT__(\[.*\])", res.stdout)
    if not m:
        err = (res.stderr.strip().splitlines() or ["kod çalışmadı"])[-1]
        return 0, total, err[:120]
    results = json.loads(m.group(1))
    n_pos = task.get("n_pos", total)
    if n_pos < total and not any(results[:n_pos]):
        # Geçerli girdilerin hiçbirini işleyemeyen fonksiyon, "hata fırlatıyor mu"
        # kontrollerini tesadüfen geçebilir (her şeye hata fırlatarak). Sayma.
        return 0, total, "geçerli girdilerin hiçbiri çalışmadı"
    return sum(results), total, ""


def test_coding(model, tr):
    fractions = []
    for t in CODING_TASKS:
        try:
            text, sec, tps = ask(model, t["prompt"])
        except requests.RequestException as e:
            print(f"   [coding:{t['name']}] HATA: {e}")
            fractions.append(0)
            continue
        tr.add(sec, tps)
        save_debug(model, f"coding_{t['name']}", text)
        passed, total, note = run_checks(extract_code(text), t)
        fractions.append(passed / total)
        print(f"   [coding:{t['name']}] {passed}/{total} ({sec:.0f}sn)"
              f"{' -> ' + note if note else ''}")
    return round(100 * sum(fractions) / len(fractions))


# ==========================================================================
# 2) REASONING — bağımlılıklı plan + ajan atama bulmacaları
# ==========================================================================
PLAN_PROMPT = """You are the Master Agent of a distributed software team. Turn the requirement into a task plan.

Rules (all must hold):
1. Between 6 and 10 tasks.
2. Each task has: "id" ("T1", "T2", ...), "category" (exactly one of: frontend, backend, database, testing), "title", "depends_on" (list of ids), "hours" (positive integer).
3. depends_on may only contain ids that exist in the plan, and there must be no dependency cycles.
4. Every backend task must depend directly on at least one database task.
5. Every testing task must depend directly on at least one task that is not a testing task.
6. The sum of all hours must be at most {budget}.
7. All four categories must appear.
8. One task title must explicitly address this special requirement: {special}

Respond ONLY with JSON: {{"tasks": [{{"id": "T1", "category": "...", "title": "...", "depends_on": [], "hours": 4}}, ...]}}

Requirement: {req}"""

PLANS = [
    {"req": "Bir kütüphane sistemi: üyeler kitap arar, ödünç alır ve iade eder; geciken "
            "iadeler için günlük ceza hesaplanır; kütüphaneci yeni kitap ekler.",
     "budget": 60, "special": "geciken iadeler için üyeye e-posta bildirimi gönderilmesi",
     "kw": ["e-posta", "eposta", "email", "e-mail", "mail"]},
    {"req": "Bir hastane randevu sistemi: hastalar doktor seçip boş saatlere randevu alır ve "
            "iptal eder; doktorlar kendi takvimini yönetir.",
     "budget": 50, "special": "aynı doktora aynı saate iki randevu verilmesinin (çift randevu) engellenmesi",
     "kw": ["çift", "cift", "double", "overlap", "çakış", "cakis", "conflict", "duplicate", "aynı saat"]},
]

CATS = {"frontend", "backend", "database", "testing"}


def score_plan(obj, budget, kw):
    """10 kural kontrolü, her biri 1 puan."""
    checks = {}
    tasks = obj.get("tasks") if isinstance(obj, dict) else None
    checks["json"] = isinstance(tasks, list) and all(isinstance(t, dict) for t in tasks)
    if not checks["json"]:
        return 0, checks
    checks["6-10 görev"] = 6 <= len(tasks) <= 10
    ids = [t.get("id") for t in tasks]
    checks["alanlar"] = (len(set(ids)) == len(ids) and all(
        t.get("category") in CATS and t.get("title") and isinstance(t.get("depends_on"), list)
        and isinstance(t.get("hours"), int) and t["hours"] > 0 for t in tasks))
    by_id = {t.get("id"): t for t in tasks}
    deps = {t.get("id"): [d for d in (t.get("depends_on") or []) if isinstance(d, str)]
            for t in tasks}
    checks["geçerli id"] = all(d in by_id for v in deps.values() for d in v)

    # döngü kontrolü
    state, has_cycle = {}, False

    def visit(n):
        nonlocal has_cycle
        if state.get(n) == 1:
            has_cycle = True
            return
        if state.get(n) == 2 or n not in deps:
            return
        state[n] = 1
        for d in deps[n]:
            visit(d)
        state[n] = 2
    for n in deps:
        visit(n)
    checks["döngü yok"] = not has_cycle

    def cat(i):
        return by_id.get(i, {}).get("category")
    backend = [t for t in tasks if t.get("category") == "backend"]
    testing = [t for t in tasks if t.get("category") == "testing"]
    checks["backend→database"] = bool(backend) and all(
        any(cat(d) == "database" for d in deps[t.get("id")]) for t in backend)
    checks["testing→başka iş"] = bool(testing) and all(
        any(cat(d) not in (None, "testing") for d in deps[t.get("id")]) for t in testing)
    hours = sum(t.get("hours", 0) for t in tasks if isinstance(t.get("hours"), int))
    checks[f"saat≤{budget}"] = 0 < hours <= budget
    checks["4 kategori"] = {t.get("category") for t in tasks} >= CATS
    titles = " ".join(str(t.get("title", "")) + " " + str(t.get("description", ""))
                      for t in tasks).lower()
    checks["özel gereksinim"] = any(k in titles for k in kw)
    return sum(checks.values()), checks


PUZZLES = [
    {
        "prompt": """Assign tasks to agents.

Agents and skill scores (0-100):
| agent | coding | reasoning | context |
| A     | 90     | 60        | 70      |
| B     | 60     | 95        | 80      |
| C     | 75     | 75        | 95      |

Tasks (process them strictly in this order), with the skill each one needs:
T1 backend API -> coding
T2 requirements analysis -> reasoning
T3 summarize a 40-page document -> context
T4 frontend page -> coding
T5 database schema -> coding
T6 test plan -> reasoning

Rules:
- Give each task to the agent with the highest score in the needed skill.
- Each agent can take at most 2 tasks. If the best agent already has 2 tasks, give it to the next best agent for that skill.

Respond ONLY with JSON mapping each task to an agent letter, e.g. {"T1": "A", ...}""",
        "answer": {"T1": "A", "T2": "B", "T3": "C", "T4": "A", "T5": "C", "T6": "B"},
    },
    {
        "prompt": """Assign tasks to agents.

Agents (skill scores 0-100 and current status):
| agent | coding | reasoning | context | status |
| X     | 80     | 85        | 60      | online |
| Y     | 88     | 70        | 75      | busy   |
| Z     | 70     | 90        | 85      | online |
| W     | 85     | 65        | 90      | online |

Tasks (process them strictly in this order), needed skill and minimum score:
T1 -> coding, minimum 80
T2 -> reasoning, minimum 80
T3 -> coding, minimum 80
T4 -> context, minimum 70

Rules:
- Busy agents cannot receive tasks.
- Each agent can take at most 1 task.
- Give each task to the available agent with the highest score in the needed skill, but only if that score is at least the minimum.
- If no available agent meets the minimum, the answer for that task is "NONE".

Respond ONLY with JSON mapping each task to an agent letter or "NONE", e.g. {"T1": "X", ...}""",
        "answer": {"T1": "W", "T2": "Z", "T3": "X", "T4": "NONE"},
    },
]


def score_puzzle(obj, answer):
    if not isinstance(obj, dict):
        return 0
    got = {str(k).strip().upper(): str(v).strip().upper() for k, v in obj.items()}
    return sum(got.get(k) == v for k, v in answer.items())


def test_reasoning(model, tr):
    points, max_points = 0, 0
    for i, p in enumerate(PLANS):
        max_points += 10
        prompt = PLAN_PROMPT.format(budget=p["budget"], special=p["special"], req=p["req"])
        try:
            text, sec, tps = ask(model, prompt, json_mode=True)
        except requests.RequestException as e:
            print(f"   [plan:{i}] HATA: {e}")
            continue
        tr.add(sec, tps)
        save_debug(model, f"plan_{i}", text)
        s, checks = score_plan(extract_json(text), p["budget"], p["kw"])
        failed = [k for k, v in checks.items() if not v]
        print(f"   [plan:{i}] {s}/10 ({sec:.0f}sn){' -> kaçırdı: ' + ', '.join(failed) if failed else ''}")
        points += s
    for i, pz in enumerate(PUZZLES):
        n = len(pz["answer"])
        max_points += n
        try:
            text, sec, tps = ask(model, pz["prompt"], json_mode=True)
        except requests.RequestException as e:
            print(f"   [atama:{i}] HATA: {e}")
            continue
        tr.add(sec, tps)
        save_debug(model, f"puzzle_{i}", text)
        s = score_puzzle(extract_json(text), pz["answer"])
        print(f"   [atama:{i}] {s}/{n} ({sec:.0f}sn)")
        points += s
    return round(100 * points / max_points)


# ==========================================================================
# 3) CONTEXT — sonradan değişen kararlar, tuzaklar, dağınık bilgi
# ==========================================================================
DOC_DECISIONS = """
PROJE KARAR GÜNLÜĞÜ

12 Eylül: Veritabanı olarak MongoDB seçildi. Arayüz React ile yazılacak. Aylık sunucu
bütçesi 50 dolar olarak belirlendi. Haftalık toplantılar Cumartesi 14:00'te yapılacak.

19 Eylül: Hocanın geri bildirimi sonrası MongoDB kararı iptal edildi, PostgreSQL'e geçildi.
Master Agent için llama3.2 modeli seçildi. Sprint 2'nin 24 Ekim'de bitmesi planlandı.

26 Eylül: PostgreSQL kurulumu ekipte sorun çıkardı. İlk aşamada SQLite kullanılmasına,
PostgreSQL'e geçişin ise Sprint 4'e ertelenmesine karar verildi. Ekipte React bilen
kimse olmadığı için arayüzün düz HTML ve Tailwind ile yazılmasına karar verildi.

3 Ekim: Bütçe aylık 35 dolara düşürüldü. 80 dolarlık bir GPU sunucusu kiralanması önerildi;
oylamada 2 kabul, 4 ret oyu çıktı. Model testleri sonrası Master Agent modeli llama3.2'den
qwen2.5-coder:7b'ye değiştirildi. Toplantıların Pazar 20:00'ye alınması önerildi ama kabul
edilmedi. Demo için Okan'ın bilgisayarı düşünüldü, ancak 4GB VRAM yetersiz bulundu; demo
Mr.Pakim'in M1 Pro bilgisayarında yapılacak.

10 Ekim: Bayram nedeniyle Sprint 2'nin bitişi 31 Ekim'e kaydırıldı. Toplantı günü değişmedi
ama saati 16:00 olarak güncellendi.
"""

CTX1_PROMPT = """Read the decision log below. Later decisions override earlier ones.
Answer ONLY with JSON with these keys (current/final values):
"database_now", "database_planned_for_sprint4", "frontend_technology", "monthly_budget_usd" (number),
"gpu_server_approved" (true/false), "master_agent_model", "sprint2_end_date",
"demo_machine_owner", "weekly_meeting" (day and time).

LOG:
{doc}"""


def _nums(v):
    return set(re.findall(r"\d+", v))


CTX1_CHECKS = {
    "database_now": lambda v: "sqlite" in v and "postgre" not in v and "mongo" not in v,
    "database_planned_for_sprint4": lambda v: "postgre" in v,
    "frontend_technology": lambda v: ("tailwind" in v or "html" in v) and "react" not in v,
    "monthly_budget_usd": lambda v: "35" in _nums(v) and not ({"50", "80"} & _nums(v)),
    "gpu_server_approved": lambda v: v.strip() in ("false", "no", "hayır", "hayir", "0", "rejected"),
    "master_agent_model": lambda v: "qwen" in v and "llama" not in v,
    "sprint2_end_date": lambda v: "31" in _nums(v) and "24" not in _nums(v),
    "demo_machine_owner": lambda v: "pakim" in v and "okan" not in v,
    "weekly_meeting": lambda v: (("cumartesi" in v or "saturday" in v) and "16" in v
                                 and "14" not in v and "pazar" not in v and "sunday" not in v),
}

DOC_TASKS = """
SPRINT 2 GÖREV DAĞILIMI — WhatsApp grubundan derlenen notlar

Pazartesi: Esra S2-01'i aldı. Melisa hem S2-03'ü hem S2-04'ü üstlendi. Okan S2-02 ile ilgilenecek.
Salı: Merve S2-07'yi aldı. S2-06 da geçici olarak Merve'ye verildi.
Çarşamba: Mr.Pakim S2-05'i aldı. Melisa'nın yükü fazla olduğu için S2-04 ondan alınıp Mr.Pakim'e devredildi.
Perşembe: Merve'nin S2-06 için zamanı olmadığı anlaşıldı; S2-06 Esra'ya geçti. Okan ayrıca
Sprint 3'te yapılacak S3-01'i de şimdiden üstlendi.
Cuma: S2-08 için gönüllü çıkmadı, kart sahipsiz kaldı. Turgay, S2-08'i haftaya tekrar soracağını söyledi.
"""

CTX2_PROMPT = """Using the notes below, give the FINAL Sprint 2 task assignment (later notes override earlier ones).
Only include Sprint 2 tasks (codes starting with S2-).
Answer ONLY with JSON with these keys, each a list of task codes like "S2-01":
"melisa_tasks", "pakim_tasks", "esra_tasks", "merve_tasks", "okan_tasks", "unassigned_tasks".

NOTES:
{doc}"""

CTX2_EXPECT = {
    "melisa_tasks": {"S2-03"},
    "pakim_tasks": {"S2-04", "S2-05"},
    "esra_tasks": {"S2-01", "S2-06"},
    "merve_tasks": {"S2-07"},
    "okan_tasks": {"S2-02"},
    "unassigned_tasks": {"S2-08"},
}


def score_ctx1(obj):
    res = {}
    obj = obj if isinstance(obj, dict) else {}
    for key, fn in CTX1_CHECKS.items():
        v = obj.get(key, "")
        v = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
        res[key] = (fn(v.lower().strip('"')), obj.get(key))
    return res


def score_ctx2(obj):
    res = {}
    obj = obj if isinstance(obj, dict) else {}
    for key, expected in CTX2_EXPECT.items():
        got = set(re.findall(r"S\d-\d\d", json.dumps(obj.get(key, ""), ensure_ascii=False).upper()))
        res[key] = (got == expected, sorted(got))
    return res


def test_context(model, tr):
    correct, total = 0, 0
    for name, prompt, scorer in (("kararlar", CTX1_PROMPT.format(doc=DOC_DECISIONS), score_ctx1),
                                 ("gorevler", CTX2_PROMPT.format(doc=DOC_TASKS), score_ctx2)):
        n = len(CTX1_CHECKS) if scorer is score_ctx1 else len(CTX2_EXPECT)
        total += n
        try:
            text, sec, tps = ask(model, prompt, json_mode=True)
        except requests.RequestException as e:
            print(f"   [context:{name}] HATA: {e}")
            continue
        tr.add(sec, tps)
        save_debug(model, f"context_{name}", text)
        res = scorer(extract_json(text))
        ok = sum(r[0] for r in res.values())
        correct += ok
        print(f"   [context:{name}] {ok}/{n} ({sec:.0f}sn)")
        for key, (hit, val) in res.items():
            if not hit:
                print(f"      YANLIŞ {key}: {val!r}")
    return round(100 * correct / total)


# ==========================================================================
# Ana akış
# ==========================================================================
def check_ollama(model):
    try:
        tags = requests.get(f"{OLLAMA}/api/tags", timeout=5).json()
    except requests.RequestException:
        sys.exit("Ollama'ya bağlanılamadı. Ollama açık mı? (ollama serve)")
    names = {m["name"] for m in tags.get("models", [])}
    if model not in names and f"{model}:latest" not in names:
        sys.exit(f"'{model}' yüklü değil. Önce: ollama pull {model}\nYüklü olanlar: {sorted(names)}")


def main():
    global THINK
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit("Kullanım: python3 model_eval_zor.py <model_adı> [--no-think]   (ör. qwen3.5:4b --no-think)")
    model = args[0]
    if "--no-think" in sys.argv:
        THINK = False
    check_ollama(model)
    label = model + (" (no-think)" if THINK is False else "")

    print(f"\n=== {label} (ZOR TEST) ===")
    print("Isınma çağrısı (model belleğe yükleniyor)...")
    try:
        ask(model, "Say OK.")
    except requests.RequestException as e:
        sys.exit(f"Model cevap vermedi: {e}\n(--no-think bu modelde desteklenmiyor olabilir; onsuz deneyin.)")
    HIDDEN_THINK_CHARS[0] = 0

    tr = Tracker()
    print("\n[1/3] Coding")
    coding = test_coding(model, tr)
    print("\n[2/3] Reasoning")
    reasoning = test_reasoning(model, tr)
    print("\n[3/3] Context")
    context = test_context(model, tr)

    if HIDDEN_THINK_CHARS[0]:
        print(f"\nNot: model toplam ~{HIDDEN_THINK_CHARS[0]:,} karakter gizli 'düşünme' üretti. "
              f"Yavaşlığın sebebi bu; --no-think ile tekrar deneyebilirsin.")

    row = {
        "model": label,
        "coding": coding,
        "reasoning": reasoning,
        "context": context,
        "ortalama_sure_sn": round(sum(tr.times) / len(tr.times), 1) if tr.times else None,
        "token_per_sn": round(sum(tr.tps) / len(tr.tps), 1) if tr.tps else None,
        "tarih": time.strftime("%Y-%m-%d %H:%M"),
    }

    results = []
    if OUT_FILE.exists():
        try:
            results = json.loads(OUT_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            results = []
    results = [r for r in results if r.get("model") != label] + [row]
    OUT_FILE.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== SONUÇ ===")
    print(json.dumps(row, ensure_ascii=False, indent=2))
    print(f"\nTüm sonuçlar: {OUT_FILE.resolve()}\n")
    print(f"{'Model':22}| Coding | Reasoning | Context | sn/çağrı | tok/sn")
    for r in results:
        print(f"{r['model'][:21]:22}| {r['coding']:6} | {r['reasoning']:9} | "
              f"{r['context']:7} | {r['ortalama_sure_sn']!s:8} | {r['token_per_sn']}")


if __name__ == "__main__":
    main()