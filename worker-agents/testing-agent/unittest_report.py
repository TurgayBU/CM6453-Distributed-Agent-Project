"""
S4-03: unittest çıktısını sayılara çevirir ve başarısızlığın türünü ayırır.

    parse_unittest_output(output) -> {"tests_run", "passed", "failed", "skipped",
                                      "failing_tests": ["TestBookAPI.test_create", ...]}
    classify(output, returncode, report) -> None | "test_file_broken" | "backend_failure"
    run_unittest(test_code, app_code, timeout) -> rapor + "failure_kind" + "error"

İki başarısızlık türü:
    test_file_broken : test dosyasının kendisi bozuk (import/syntax hatası, modül yüklenirken
                       hata, hiç test çalışmadı). Testing Agent modele geri bildirip yeniden dener.
    backend_failure  : testler çalıştı ama bazıları backend'e karşı geçmedi. Bu backend
                       hakkında bir bulgudur; yeniden denenmez, raporlanır.

Yalnızca standart kütüphane; LLM çağırmaz (paneldeki "Testleri tekrar çalıştır" da bunu kullanır).
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

TEST_FILE_BROKEN = "test_file_broken"
BACKEND_FAILURE = "backend_failure"

_RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
_RESULT_RE = re.compile(r"^(OK|FAILED)(?: \(([^)]*)\))?\s*$", re.MULTILINE)
# "FAIL: test_x (test_app.TestBookAPI.test_x)"  (3.11+)  ya da  "(test_app.TestBookAPI)"  (eski)
_NAME_RE = re.compile(r"^(FAIL|ERROR): (\S+) \(([^)\s]+)\)", re.MULTILINE)
_BROKEN_MARKERS = ("Failed to import test module", "unittest.loader._FailedTest")


def _test_name(method: str, where: str) -> str:
    """'test_x' + 'test_app.TestBookAPI.test_x' -> 'TestBookAPI.test_x'."""
    parts = where.split(".")
    if len(parts) > 1 and parts[-1] == method:
        parts = parts[:-1]
    return f"{parts[-1]}.{method}" if parts else method


def parse_unittest_output(output: str) -> dict:
    """`python -m unittest -v` çıktısını (stderr + stdout) sayılara çevirir.
    passed = tests_run - failures - errors; atlanan (skipped) testler başarısız sayılmaz."""
    output = output or ""
    ran = _RAN_RE.search(output)
    tests_run = int(ran.group(1)) if ran else 0
    counts = {}
    result = None
    for result in _RESULT_RE.finditer(output):
        pass  # son özet satırı geçerli
    if result and result.group(2):
        for part in result.group(2).split(","):
            key, _, value = part.strip().partition("=")
            if value.strip().isdigit():
                counts[key.strip()] = int(value)
    names = []
    for _kind, method, where in _NAME_RE.findall(output):
        name = _test_name(method, where)
        if name not in names:
            names.append(name)
    failed = counts.get("failures", 0) + counts.get("errors", 0)
    if result is None:  # özet satırı yoksa (süreç yarıda kaldı) bloklardan say
        failed = len(names)
    return {
        "tests_run": tests_run,
        "passed": max(0, tests_run - failed),
        "failed": failed,
        "skipped": counts.get("skipped", 0),
        "failing_tests": names,
    }


def failure_lines(output: str) -> dict:
    """{"TestAPI.test_x": "AssertionError: 3 != 1", ...}: her geçmeyen testin son hata satırı."""
    out = {}
    for block in re.split(r"^={50,}$", output or "", flags=re.M)[1:]:
        head = _NAME_RE.search(block)
        if not head:
            continue
        errors = [ln.strip() for ln in block.splitlines()
                  if re.match(r"^[A-Za-z_][\w.]*(Error|Exception)\b", ln.strip())]
        out.setdefault(_test_name(head.group(2), head.group(3)), (errors[-1] if errors else "")[:300])
    return out


def _last_line(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").strip().splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _load_error(output: str) -> str:
    """Çıktıdaki son hata satırı (ör. 'ImportError: cannot import name ...'); yoksa ""."""
    for line in reversed((output or "").splitlines()):
        line = line.strip()
        if re.match(r"^[A-Za-z_][\w.]*(Error|Exception)\b", line) and \
                not line.startswith("ImportError: Failed to import test module"):
            return line
    return ""


TEST_CODE_ERRORS = ("NameError", "ImportError", "ModuleNotFoundError", "SyntaxError",
                    "IndentationError", "UnboundLocalError")


def _own_errors(output: str) -> list:
    """Her başarısız testin hatası testin kendi kodundaysa (son çerçeve test dosyası ve hata
    NameError/ImportError gibi) o hata satırı. Hata backend'den geliyorsa ya da bir assertion ise
    o test için None. Tam denemede 5 testin 5'i 'NameError: name SCHEMA is not defined' ile kaldı:
    sorun backend'de değil, testteydi."""
    out = []
    for block in re.split(r"^={50,}$", output or "", flags=re.M)[1:]:
        if "Traceback" not in block:
            continue
        frames = re.findall(r'File "([^"]+)", line \d+', block)
        errors = [ln.strip() for ln in block.splitlines()
                  if re.match(r"^[A-Za-z_][\w.]*(Error|Exception)\b", ln.strip())]
        last_frame = Path(frames[-1]).name if frames else ""
        error = errors[-1] if errors else ""
        mine = (last_frame.startswith("test") and error.split(":")[0] in TEST_CODE_ERRORS)
        out.append(error if mine else None)
    return out


def classify(output: str, returncode: int, report: dict) -> Optional[str]:
    """Çıktıya göre başarısızlık türü; testlerin hepsi geçtiyse None."""
    output = output or ""
    if returncode >= 2 or any(m in output for m in _BROKEN_MARKERS):
        return TEST_FILE_BROKEN  # modül yüklenemedi (ImportError, SyntaxError, NameError ...)
    if report["tests_run"] == 0:
        return TEST_FILE_BROKEN  # "Ran 0 tests": test bulunamadı ya da setUpClass çöktü
    if report["failed"]:
        own = _own_errors(output)
        if report["failed"] >= report["tests_run"] and own and all(own):
            return TEST_FILE_BROKEN  # testlerin hepsi kendi hatasıyla kalıyor (ör. NameError)
        return BACKEND_FAILURE
    if returncode != 0:
        return TEST_FILE_BROKEN  # testler geçti ama süreç hatayla bitti
    return None


def broken_reason(output: str, returncode: int, report: dict) -> str:
    """test_file_broken için modele geri söylenecek kısa sebep."""
    error = _load_error(output)
    if returncode < 2 and not any(m in output for m in _BROKEN_MARKERS) and report["tests_run"] == 0:
        return "test dosyası çalıştırılamadı: hiç test çalışmadı (Ran 0 tests)" + \
            (f"; {error}" if error else "")
    own = [e for e in _own_errors(output) if e]
    if own and report.get("tests_run") and returncode < 2 and \
            not any(m in output for m in _BROKEN_MARKERS):
        return (f"testlerin hepsi testin kendi hatasıyla kalıyor: {own[0]} (testte tanımlanmamış ya "
                "da import edilmemiş bir ad var; backend'deki adları app.<ad> diye kullan)")
    return f"test dosyası çalıştırılamadı: {error or _last_line(output) or f'çıkış kodu {returncode}'}"


_CREATE_TABLES = ("import sqlite3, app\n"
                  "schema = getattr(app, 'SCHEMA', None)\n"
                  "if isinstance(schema, str) and schema.strip():\n"
                  "    with sqlite3.connect(getattr(app, 'DB', 'app.db')) as conn:\n"
                  "        conn.executescript(schema)\n")


def _create_tables(cwd: str, env: dict) -> None:
    """Backend tablolarını yalnızca doğrudan başlatılınca (__main__) kurar; testler ise app'i
    import eder. Tam denemede (not uygulaması) testler tabloyu kurmadığı için her istek
    'no such table' ile 500 döndü ve doğru backend 0/3 test geçti. Uygulama nasıl
    çalışıyorsa (run.py → app.py) testler de öyle, tablolar kurulmuş halde çalışsın."""
    try:
        subprocess.run([sys.executable, "-c", _CREATE_TABLES], cwd=cwd, capture_output=True,
                       timeout=10, env=env, stdin=subprocess.DEVNULL)
    except (subprocess.SubprocessError, OSError):
        pass  # tablolar kurulamazsa testler zaten hatayı gösterir


def run_unittest(test_code: str, app_code: str, timeout: float = 30) -> dict:
    """Test dosyasını app.py ile birlikte geçici bir klasörde çalıştırır ve raporlar.

    Döner: parse_unittest_output() alanları + "failure_kind" (None / test_file_broken /
    backend_failure) + "error" (test_file_broken için sebep, yoksa "")."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
    # ignore_cleanup_errors: Windows'ta testlerin açtığı app.db bir an daha kilitli
    # kalabilir; silinemeyen geçici klasör hata sayılmasın.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        (tmp_path / "app.py").write_text(app_code, encoding="utf-8")
        (tmp_path / "test_app.py").write_text(test_code, encoding="utf-8")
        _create_tables(tmp, env)
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "test_app", "-v"],
                cwd=tmp, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, env=env, stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            report = parse_unittest_output("")
            report.update(failure_kind=TEST_FILE_BROKEN,
                          error=(f"testler {timeout:.0f} sn içinde bitmedi: büyük ihtimalle sunucu "
                                 "kapatılmıyor. Sunucuyu setUpClass'ta HTTPServer((\"127.0.0.1\", 0), "
                                 "app.Handler) ile başlat, serve_forever'ı daemon=True bir thread'de "
                                 "çalıştır, tearDownClass'ta server.shutdown() ve server.server_close() "
                                 "çağır; thread.join() kullanma. İstekler timeout=5 ile yapılsın"))
            return report
    output = (proc.stderr or "") + "\n" + (proc.stdout or "")
    report = parse_unittest_output(output)
    kind = classify(output, proc.returncode, report)
    report["failure_kind"] = kind
    report["error"] = ""
    report["failure_lines"] = failure_lines(output) if report.get("failed") else {}
    if kind == TEST_FILE_BROKEN:
        report["error"] = broken_reason(output, proc.returncode, report)
        # Yüklenemeyen modül unittest'te sahte bir "_FailedTest" olarak sayılır; bu sayılar
        # backend hakkında bir şey söylemez, panelde "0/1 test geçti" görünmesin
        report.update(tests_run=0, passed=0, failed=0, skipped=0, failing_tests=[])
    return report


def summary_text(report: dict) -> str:
    """Panel ve olay akışı için kısa özet: '5/6 test geçti'."""
    text = f"{report.get('passed', 0)}/{report.get('tests_run', 0)} test geçti"
    if report.get("skipped"):
        text += f", {report['skipped']} atlandı"
    return text
