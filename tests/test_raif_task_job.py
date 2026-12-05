"""RAIF DGX'te ajan görevi (raif_task_job): üretilen iş betiği gerçekten çalıştırılır.

Betik ayrı bir Python sürecinde, DGX'teki gibi çalışır: gömülü ajan kodunu açar, backend
rolünü çalıştırır (parça parça yazım, canlı deneme, sözleşme testleri), model çağrıları sahte
bir Ollama HTTP sunucusuna gider. qwen3'ün boş <think> bloğu da taklit edilir.
"""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "master-agent", ROOT / "tests"):
    sys.path.insert(0, str(p))

import raif_task_job  # noqa: E402
import test_parca_yapim as parca  # noqa: E402


class FakeOllama:
    def __init__(self, llm, think=False):
        self.llm, self.requests, self.think, self.fences = llm, [], think, []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                # qwen3: ham ChatML, cevap boş düşünce bloğuyla başlatılmış (düşünme kapalı)
                head, tail = "<|im_start|>user\n", "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
                prompt = body["prompt"]
                json_mode = body.get("format") == "json"
                # kod isteğinde cevap, istemin istediği dilde bir kod bloğuyla başlatılır
                assert body.get("raw") is True and prompt.startswith(head) and tail in prompt
                inner, fence = prompt[len(head):].rsplit(tail, 1)
                assert not (json_mode and fence) and (not fence or fence.startswith("```"))
                fake.fences.append(fence)
                text = fake.llm.generate(inner, json_mode)
                if fence:   # model, başlatılmış kod bloğunun devamını yazar
                    text = text.split("```", 1)[-1].split("\n", 1)[-1] if "```" in text else text
                if fake.think and not fence:   # model yine de düşünürse (kapanmamış <think>)
                    text = "<think>Let me plan the function first. " * 5 + "\n" + text
                data = json.dumps({"response": text, "eval_count": 120, "done_reason": "stop",
                                   "prompt_eval_count": 900, "eval_duration": 2e9,
                                   "prompt_eval_duration": 5e8}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def run_job(code, tmp_path, ollama_url):
    script = tmp_path / "job.py"
    script.write_text(code, encoding="utf-8")
    out = tmp_path / "outputs"
    out.mkdir()
    env = {**os.environ, "CM_OUTPUTS": str(out), "CM_OLLAMA": ollama_url}
    # DGX'teki gibi: proje klasörünün dışından, yalnızca betikle
    proc = subprocess.run([sys.executable, str(script)], cwd=tmp_path, env=env, capture_output=True,
                          text=True, timeout=300)
    return proc, out


def test_backend_gorevi_dgx_isinde_calisir(tmp_path):
    plan = parca.notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    task = {"task_id": "t-1", "category": "backend", "title": "API", "description": "Not API", "weights": {}}
    fake = FakeOllama(parca.FuncLLM())
    try:
        code = raif_task_job.build("backend", task, ctx, "qwen3:30b-a3b", "cm_task_t1")
        assert len(code.encode()) < raif_task_job.MAX_SCRIPT_BYTES
        proc, out = run_job(code, tmp_path, fake.url)
    finally:
        fake.server.shutdown()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not (out / "cm_task_t1.part").exists()
    result = json.loads((out / "cm_task_t1.json").read_text(encoding="utf-8"))
    assert result["status"] == "done", result.get("raif_error") or result
    assert [p["status"] for p in result["parts"]] == ["tamam", "tamam", "tamam"]
    app = result["files"]["backend/app.py"]
    assert "def list_notes(conn, query):" in app and "<think>" not in app
    assert result["llm_usage"]["calls"] == len(fake.requests) >= 3
    assert result["llm_usage"]["cut_off"] == 0 and result["llm_usage"]["per_call"][0]["done"] == "stop"
    # yapım 12: düzeltme turlarında model düşünüp kesiliyordu; cevap artık kod bloğuyla başlıyor
    assert all(r["prompt"].endswith("</think>\n\n```python\n") for r in fake.requests)
    assert result["llm_usage"]["per_call"][0]["head"].startswith("```python\n")
    assert result["raif"]["model"] == "qwen3:30b-a3b"
    assert all(r["model"] == "qwen3:30b-a3b" for r in fake.requests)


def test_dgx_isinde_hata_sonuc_dosyasina_yazilir(tmp_path):
    """Ollama'ya ulaşılamazsa iş çökmez; Master görevi başka bilgisayara verebilsin diye
    sonuç 'failed' + raif_error olarak yazılır."""
    plan = parca.notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    task = {"task_id": "t-2", "category": "backend", "title": "API", "description": "", "weights": {}}
    code = raif_task_job.build("backend", task, ctx, "qwen3:30b-a3b", "cm_task_t2")
    proc, out = run_job(code, tmp_path, "http://127.0.0.1:9")
    result = json.loads((out / "cm_task_t2.json").read_text(encoding="utf-8"))
    assert proc.returncode == 0
    # rol model hatasını kendisi yakalar; ya rolün sebebi ya da işin raif_error'ı olmalı
    assert result["status"] == "failed" and (result.get("raif_error") or result.get("error")), result


def test_bilinmeyen_gorev_turu_reddedilir():
    import pytest
    with pytest.raises(ValueError):
        raif_task_job.build("integration", {}, {}, "m", "s")


def _run_role(tmp_path, category, ctx, llm, stem):
    task = {"task_id": stem, "category": category, "title": category, "description": "", "weights": {}}
    fake = FakeOllama(llm)
    try:
        code = raif_task_job.build(category, task, ctx, "qwen3:30b-a3b", stem)
        assert len(code.encode()) < raif_task_job.MAX_SCRIPT_BYTES
        proc, out = run_job(code, tmp_path, fake.url)
    finally:
        fake.server.shutdown()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    result = json.loads((out / (stem + ".json")).read_text(encoding="utf-8"))
    assert result["status"] == "done", result.get("raif_error") or result
    return result, fake


def test_frontend_gorevi_de_dgx_isinde_calisir(tmp_path):
    """Yapım 16: DGX backend'i bitirince boşta kaldı. Artık frontend, testing ve database de
    DGX'te çalışabilir; kod bloğu istemin istediği dille (javascript) başlatılır."""
    plan, ctx = parca.notes_app_and_plan()
    result, fake = _run_role(tmp_path, "frontend", ctx, parca.JsLLM(), "cm_task_fe")
    page = result["files"]["frontend/index.html"]
    assert "function renderNote(" in page and "function readNoteForm(" in page
    assert fake.fences and all(f == "```javascript\n" for f in fake.fences)


def test_testing_gorevi_de_dgx_isinde_calisir(tmp_path):
    plan, ctx = parca.notes_app_and_plan()
    result, fake = _run_role(tmp_path, "testing", ctx, parca.MethodLLM(), "cm_task_te")
    assert result["failed"] == 0 and result["passed"] >= 10, result
    assert all(f in ("", "```python\n") for f in fake.fences)


def test_database_gorevi_de_dgx_isinde_calisir(tmp_path):
    plan = parca.notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan, "files": {}}
    class SchemaLLM:   # model sözleşmedeki şemayı yazar
        def generate(self, prompt, json_mode=True):
            return "```sql\n" + plan["contract"]["schema_sql"] + "\n```"
    result, fake = _run_role(tmp_path, "database", ctx, SchemaLLM(), "cm_task_db")
    assert all(f in ("", "```sql\n") for f in fake.fences)
    assert "CREATE TABLE" in result["files"]["database/schema.sql"]


def test_raif_uyesi_uctan_uca_sahte_raif_sunucusunda(tmp_path):
    """Bütün zincir: RAIF üyesi görevi alır -> iş betiği sahte RAIF'e yüklenir -> sunucu betiği
    DGX'teki gibi ayrı süreçte çalıştırır (model: sahte Ollama) -> sonuç indirilir, RAIF'teki
    dosyalar silinir -> sonuç Master'a teslim edilir."""
    import raif_client
    import raif_worker
    import test_raif_client as trc
    import test_raif_worker as trw

    fake_ollama = FakeOllama(parca.FuncLLM())

    class RunningRaif(trc.FakeRaif):
        def advance(self, no):
            job = self.jobs[no]
            if job["status"] != "Running" or job.get("ran"):
                return
            job["ran"] = True
            out = tmp_path / f"out{no}"
            out.mkdir()
            script = tmp_path / job["script"]
            script.write_bytes(self.files[f"workspace/{job['script']}"])
            env = {**os.environ, "CM_OUTPUTS": str(out), "CM_OLLAMA": fake_ollama.url}
            subprocess.run([sys.executable, str(script)], cwd=tmp_path, env=env, timeout=300)
            for f in out.iterdir():
                self.files[f"outputs/{f.name}"] = f.read_bytes()
            job["status"] = "Completed"

    fake = RunningRaif()
    try:
        conf = fake.conf()
        control = trw.StubControl()
        w = raif_worker.RaifWorker(control, conf, login_check=lambda: None, threaded=False)
        plan = parca.notes_plan()
        control.pool.touch("turgay", "qwen2.5-coder:7b")
        w.poll_once(now=0)
        t = {"task_id": "be-1", "category": "backend", "title": "API", "description": "Not API",
             "weights": {"coding": 1},
             "context": {"requirement": "x", "build_mode": "parca", "plan": plan, "llm": "ollama",
                         "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}}
        assert control.pool.assign(t) == "raif-dgx"
        w.poll_once(now=1)
    finally:
        fake.server.shutdown()
        fake_ollama.server.shutdown()
    assert not control.given_back, (control.given_back, control.events.items)
    msg, = control.results
    assert msg["status"] == "done" and msg["agent_name"] == "ekip/raif-dgx"
    assert "def create_note(conn, data):" in msg["files"]["backend/app.py"]
    assert msg["details"]["raif_job"] == 28 and msg["details"]["llm_usage"]["calls"] >= 3
    assert not fake.files   # RAIF'te iz kalmaz
    assert any("iş 28 başladı" in m for _, m in control.events.items)
    assert any("backend sonucu alındı" in m for _, m in control.events.items)


def test_raif_backend_dene_betigi(tmp_path, monkeypatch):
    """raif_backend_dene.py: plan (DGX) -> backend (DGX işi, gerçekten çalıştırılır) ->
    sözleşme testleri burada modelsiz -> rapor."""
    import build_plan
    import raif_client
    import test_raif_client as trc
    import raif_backend_dene as dene

    fake_ollama = FakeOllama(parca.FuncLLM())

    class RunningRaif(trc.FakeRaif):
        def advance(self, no):
            job = self.jobs[no]
            if job["status"] != "Running":
                return
            out = tmp_path / f"out{no}"
            out.mkdir()
            script = tmp_path / job["script"]
            script.write_bytes(self.files[f"workspace/{job['script']}"])
            env = {**os.environ, "CM_OUTPUTS": str(out), "CM_OLLAMA": fake_ollama.url}
            subprocess.run([sys.executable, str(script)], cwd=tmp_path, env=env, timeout=300)
            for f in out.iterdir():
                self.files[f"outputs/{f.name}"] = f.read_bytes()
            job["status"] = "Completed"

    fake = RunningRaif()
    plan = parca.notes_plan()
    plan["planner"] = {"where": "raif", "model": "qwen3:30b-a3b", "job": 27}
    monkeypatch.setattr(raif_client, "settings", lambda *a: fake.conf())
    monkeypatch.setattr(build_plan, "make_plan", lambda llm, req, on_step=None: plan)
    monkeypatch.setattr(dene, "OUT_ROOT", tmp_path / "projects" / "raif_deneme")
    try:
        assert dene.main(["Not uygulaması"]) == 0
    finally:
        fake.server.shutdown()
        fake_ollama.server.shutdown()
    report, = (tmp_path / "projects" / "raif_deneme").glob("*/rapor.md")
    text = report.read_text(encoding="utf-8")
    assert "Sonuç: **done**" in text and "| 1 | " in text
    import re
    passed, run = map(int, re.search(r"Testler: \*\*(\d+)/(\d+)\*\*", text).groups())
    assert run > 0 and passed == run, text
    assert (report.parent / "app.py").exists() and not fake.files


def test_raif_uyesi_uctan_uca_sahte_raif_sunucusunda(tmp_path):
    """Bütün zincir: RAIF üyesi görevi alır -> iş betiği sahte RAIF'e yüklenir -> sunucu betiği
    DGX'teki gibi ayrı süreçte çalıştırır (model: sahte Ollama) -> sonuç indirilir, RAIF'teki
    dosyalar silinir -> sonuç Master'a teslim edilir."""
    import raif_client
    import raif_worker
    import test_raif_client as trc
    import test_raif_worker as trw

    fake_ollama = FakeOllama(parca.FuncLLM())

    class RunningRaif(trc.FakeRaif):
        def advance(self, no):
            job = self.jobs[no]
            if job["status"] != "Running" or job.get("ran"):
                return
            job["ran"] = True
            out = tmp_path / f"out{no}"
            out.mkdir()
            script = tmp_path / job["script"]
            script.write_bytes(self.files[f"workspace/{job['script']}"])
            env = {**os.environ, "CM_OUTPUTS": str(out), "CM_OLLAMA": fake_ollama.url}
            subprocess.run([sys.executable, str(script)], cwd=tmp_path, env=env, timeout=300)
            for f in out.iterdir():
                self.files[f"outputs/{f.name}"] = f.read_bytes()
            job["status"] = "Completed"

    fake = RunningRaif()
    try:
        conf = fake.conf()
        control = trw.StubControl()
        w = raif_worker.RaifWorker(control, conf, login_check=lambda: None, threaded=False)
        plan = parca.notes_plan()
        control.pool.touch("turgay", "qwen2.5-coder:7b")
        w.poll_once(now=0)
        t = {"task_id": "be-1", "category": "backend", "title": "API", "description": "Not API",
             "weights": {"coding": 1},
             "context": {"requirement": "x", "build_mode": "parca", "plan": plan, "llm": "ollama",
                         "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}}
        assert control.pool.assign(t) == "raif-dgx"
        w.poll_once(now=1)
    finally:
        fake.server.shutdown()
        fake_ollama.server.shutdown()
    assert not control.given_back, (control.given_back, control.events.items)
    msg, = control.results
    assert msg["status"] == "done" and msg["agent_name"] == "ekip/raif-dgx"
    assert "def create_note(conn, data):" in msg["files"]["backend/app.py"]
    assert msg["details"]["raif_job"] == 28 and msg["details"]["llm_usage"]["calls"] >= 3
    assert not fake.files   # RAIF'te iz kalmaz
    assert any("iş 28 başladı" in m for _, m in control.events.items)
    assert any("backend sonucu alındı" in m for _, m in control.events.items)


def test_raif_backend_dene_betigi(tmp_path, monkeypatch):
    """raif_backend_dene.py: plan (DGX) -> backend (DGX işi, gerçekten çalıştırılır) ->
    sözleşme testleri burada modelsiz -> rapor."""
    import build_plan
    import raif_client
    import test_raif_client as trc
    import raif_backend_dene as dene

    fake_ollama = FakeOllama(parca.FuncLLM())

    class RunningRaif(trc.FakeRaif):
        def advance(self, no):
            job = self.jobs[no]
            if job["status"] != "Running":
                return
            out = tmp_path / f"out{no}"
            out.mkdir()
            script = tmp_path / job["script"]
            script.write_bytes(self.files[f"workspace/{job['script']}"])
            env = {**os.environ, "CM_OUTPUTS": str(out), "CM_OLLAMA": fake_ollama.url}
            subprocess.run([sys.executable, str(script)], cwd=tmp_path, env=env, timeout=300)
            for f in out.iterdir():
                self.files[f"outputs/{f.name}"] = f.read_bytes()
            job["status"] = "Completed"

    fake = RunningRaif()
    plan = parca.notes_plan()
    plan["planner"] = {"where": "raif", "model": "qwen3:30b-a3b", "job": 27}
    monkeypatch.setattr(raif_client, "settings", lambda *a: fake.conf())
    monkeypatch.setattr(build_plan, "make_plan", lambda llm, req, on_step=None: plan)
    monkeypatch.setattr(dene, "OUT_ROOT", tmp_path / "projects" / "raif_deneme")
    try:
        assert dene.main(["Not uygulaması"]) == 0
    finally:
        fake.server.shutdown()
        fake_ollama.server.shutdown()
    report, = (tmp_path / "projects" / "raif_deneme").glob("*/rapor.md")
    text = report.read_text(encoding="utf-8")
    assert "Sonuç: **done**" in text and "| 1 | " in text
    import re
    passed, run = map(int, re.search(r"Testler: \*\*(\d+)/(\d+)\*\*", text).groups())
    assert run > 0 and passed == run, text
    assert (report.parent / "app.py").exists() and not fake.files


def test_model_dusunse_de_kod_blogu_alinir(tmp_path):
    """Deneme 20261205-094946: qwen3 kod yazmadan önce düşündü; kapanmamış <think> metni
    atılır, kod bloğu kalır."""
    plan = parca.notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    task = {"task_id": "t-3", "category": "backend", "title": "API", "description": "", "weights": {}}
    fake = FakeOllama(parca.FuncLLM(), think=True)
    try:
        code = raif_task_job.build("backend", task, ctx, "qwen3:30b-a3b", "cm_task_t3")
        proc, out = run_job(code, tmp_path, fake.url)
    finally:
        fake.server.shutdown()
    result = json.loads((out / "cm_task_t3.json").read_text(encoding="utf-8"))
    assert result["status"] == "done", result
    assert [p["attempts"] for p in result["parts"]] == [1, 1, 1]


def test_dgx_ollama_gecici_500_donerse_yeniden_denenir(tmp_path, monkeypatch):
    """İş 42: DGX'teki ortak Ollama 'HTTP Error 500' döndü, plan yerel 7B'ye düştü. İş betiği artık
    5xx'te iki kez daha dener (bekleme testte kısaltıldı)."""
    plan = parca.notes_plan()
    ctx = {"requirement": "x", "build_mode": "parca", "plan": plan,
           "files": {"database/schema.sql": plan["contract"]["schema_sql"]}}
    task = {"task_id": "t-5", "category": "backend", "title": "API", "description": "", "weights": {}}
    fake = FakeOllama(parca.FuncLLM())
    fails = {"n": 2}
    orig = fake.server.RequestHandlerClass.do_POST

    def flaky(self):
        if fails["n"]:
            fails["n"] -= 1
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(500)
            self.end_headers()
            return
        orig(self)
    fake.server.RequestHandlerClass.do_POST = flaky
    try:
        code = raif_task_job.build("backend", task, ctx, "qwen3:30b-a3b", "cm_task_t5")
        code = code.replace("time.sleep(wait)", "time.sleep(0)")
        proc, out = run_job(code, tmp_path, fake.url)
    finally:
        fake.server.shutdown()
    result = json.loads((out / "cm_task_t5.json").read_text(encoding="utf-8"))
    assert result["status"] == "done", proc.stdout[-800:]
    assert "Ollama 500 döndü" in proc.stdout and fails["n"] == 0


def test_plan_isi_de_500de_yeniden_dener():
    import raif_hazirla
    code = raif_hazirla.build("Kütüphane: kitap ekle", "qwen3:30b-a3b", 16384, 8000)
    compile(code, "plan_job", "exec")
    assert "for wait in (10, 20, None):" in code and "exc.code < 500" in code
