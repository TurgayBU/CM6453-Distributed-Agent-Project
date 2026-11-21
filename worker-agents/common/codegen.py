"""
Kod üreten ajanlar için ortak yardımcılar (Sprint 3).

S3-01..S3-04'teki her ajan rolü (frontend, backend, database, testing) LLM'den
kod alır ve kontrol eder. Bu dosya, her rolün tekrar yazmaması gereken ortak
parçaları içerir:

- extract_code(): LLM cevabından kod bloğunu çıkarır
- compile_error(): Python kodu derleniyor mu
- non_stdlib_imports(): standart kütüphane dışı import var mı
- import_check(): kodu ayrı bir süreçte import edip modül seviyesinde
  hata olup olmadığını dener (zaman aşımlı)

Bu yardımcılar model_eval/model_eval_zor.py'de denenmiş yöntemlerden alınmıştır.
"""
import ast
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

FENCE_RE = re.compile(r"```(?:[A-Za-z0-9_+-]*)[ \t]*\n(.*?)```", re.DOTALL)
GREEDY_FENCE_RE = re.compile(r"```(?:[A-Za-z0-9_+-]*)[ \t]*\n(.*)```", re.DOTALL)


def compile_error(code: str) -> Optional[str]:
    """Kod derlenmiyorsa hatayı ('satır 3: invalid syntax' gibi), derleniyorsa None döndürür."""
    try:
        compile(code, "<llm>", "exec")
        return None
    except SyntaxError as exc:
        return f"satır {exc.lineno}: {exc.msg}"


def extract_code(text: str, language: str = "python") -> str:
    """LLM cevabından kodu çıkarır.

    Model cevabı açıklama + ```python ... ``` bloğu şeklinde verir; bazen birden
    fazla blok, bazen kodun içinde ``` geçen bir docstring olur. Bu yüzden tüm
    aday bloklar toplanır; Python için derlenebilen en uzunu seçilir.
    Hiç blok yoksa ve cevap JSON ise 'code' alanına bakılır, o da yoksa metnin
    tamamı döner.
    """
    text = text or ""
    candidates = [c.strip() for c in FENCE_RE.findall(text)]
    greedy = GREEDY_FENCE_RE.search(text)
    if greedy:
        candidates.append(greedy.group(1).strip())
    candidates = [c for c in candidates if c]
    if candidates:
        if language == "python":
            good = [c for c in candidates if compile_error(c) is None]
            if good:
                return max(good, key=len)
        return max(candidates, key=len)
    try:
        obj = json.loads(text)
        if isinstance(obj, dict) and isinstance(obj.get("code"), str):
            return obj["code"].strip()
    except ValueError:
        pass
    return text.strip()


def imported_modules(code: str) -> set[str]:
    """Kodun import ettiği üst seviye modül adları (derlenmeyen kodda boş küme)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def non_stdlib_imports(code: str) -> list[str]:
    """Python'un standart kütüphanesinde olmayan importlar (ör. flask, fastapi)."""
    return sorted(m for m in imported_modules(code) if m not in sys.stdlib_module_names)


def has_main_guard(code: str) -> bool:
    """`if __name__ == "__main__":` bloğu var mı (import edilince sunucu başlamasın diye)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    for node in tree.body:
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            parts = [node.test.left, *node.test.comparators]
            names = {p.id for p in parts if isinstance(p, ast.Name)}
            consts = {p.value for p in parts if isinstance(p, ast.Constant)}
            if "__name__" in names and "__main__" in consts:
                return True
    return False


def calls_builtin(code: str, name: str) -> bool:
    """Kod `name(...)` şeklinde bir çağrı yapıyor mu (ör. input, exit)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    return any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == name
               for n in ast.walk(tree))


def defines_method(code: str, name: str) -> bool:
    """Kodda bir sınıf içinde `def name(...)` var mı (ör. do_GET)."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    return any(isinstance(item, ast.FunctionDef) and item.name == name
               for cls in ast.walk(tree) if isinstance(cls, ast.ClassDef) for item in cls.body)


def import_check(code: str, timeout: float = 10) -> Optional[str]:
    """Kodu geçici bir dosyaya yazıp ayrı bir Python sürecinde import eder.

    Derlenen ama import edilirken hata veren kodu (tanımsız isim, eksik modül,
    modül seviyesinde çalışan hatalı kod) yakalar. Sorun yoksa None, varsa
    kısa bir hata metni döndürür. Kod ana süreçte çalıştırılmaz.
    """
    # ignore_cleanup_errors: Windows'ta zaman aşımında öldürülen süreç dosyayı
    # bir an daha kilitli tutabilir; silinemeyen geçici klasör hata sayılmasın.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        path = Path(tmp) / "generated_module.py"
        path.write_text(code, encoding="utf-8")
        cmd = [sys.executable, "-I", "-c",
               "import importlib.util as u, sys;"
               f"s = u.spec_from_file_location('generated_module', {str(path)!r});"
               "m = u.module_from_spec(s); s.loader.exec_module(m)"]
        try:
            proc = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return (f"import {timeout:.0f} sn içinde bitmedi; kod import edilirken "
                    "sunucu başlatıyor ya da sonsuz döngüye giriyor olabilir")
        if proc.returncode != 0:
            lines = [ln for ln in proc.stderr.strip().splitlines() if ln.strip()]
            return lines[-1] if lines else f"çıkış kodu {proc.returncode}"
    return None
