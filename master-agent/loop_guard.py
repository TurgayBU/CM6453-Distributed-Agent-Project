"""S4-06 Loop Guard (devre kesici): başarısız görev kurtarma akışının sonsuz
hata / yeniden üretim döngüsüne girmesini engeller.

Üç bağımsız kontrol uygular:
1. Global deneme üst sınırı (`MAX_TOTAL_TASK_ATTEMPTS`): retry + reassign toplamı
   bu sınırı aşınca görev kesin olarak durdurulur.
2. Döngü / tekrar ajan tespiti (`cycle_detected`): reassign hedefi daha önce
   denenmiş bir ajan ise aktarma engellenir.
3. Ardışık aynı hata kesicisi (`MAX_CONSECUTIVE_SAME_FAILURE`): aynı hata türü
   ve normalize edilmiş hata mesajı art arda sınıra ulaşınca yeni üretim kesilir.
"""
from dataclasses import dataclass, field
import re
from typing import Optional

from failure_tracking import tried_agents

_LEADING_TYPE_RE = re.compile(r"^\[[a-z0-9_]+\]\s*")
_AGENT_TOKEN_RE = re.compile(r"\b(?:agent_[a-z0-9_]+|ekip/[a-z0-9_-]+)\b")
_SPACE_RE = re.compile(r"\s+")


@dataclass
class GuardDecision:
    allowed: bool
    code: str = ""
    reason: str = ""
    details: dict = field(default_factory=dict)


def normalize_error(error: Optional[str]) -> str:
    """Hata mesajındaki ajan adı, [failure_type] ön eki ve — ipucu ekini ayıklar."""
    text = str(error or "").strip()
    if not text:
        return ""
    has_prefix = bool(_LEADING_TYPE_RE.match(text))
    if has_prefix:
        text = _LEADING_TYPE_RE.sub("", text, count=1)
        if " — " in text:
            text = text.rsplit(" — ", 1)[0]
    text = text.lower()
    text = _AGENT_TOKEN_RE.sub("<agent>", text)
    text = _SPACE_RE.sub(" ", text).strip()
    return text[:160]


def total_attempts(conn, task_row: int) -> int:
    """Bu görev için bugüne kadar açılan toplam yönlendirme (attempt) sayısı."""
    row = conn.execute(
        "SELECT COUNT(*) FROM task_routing WHERE task_id = ?",
        (task_row,),
    ).fetchone()
    return int(row[0]) if row else 0


def consecutive_same_failures(conn, task_row: int, failure_type: str, error: str = "") -> int:
    """En sondan geriye doğru aynı (failure_type, normalized_error) ardışık sayısını döner.

    `_can_recover` son satıra `failure_type` yazılmadan önce, `_plan_recovery` ise
    yazıldıktan sonra çağrıldığı için en yeni satırda `failure_type IS NULL` ise
    gelen `(failure_type, error)` değeriyle eşitlenir; böylece iki çağrı her zaman
    aynı sonucu verir.
    """
    rows = conn.execute(
        "SELECT failure_type, error_message FROM task_routing WHERE task_id = ? ORDER BY id DESC",
        (task_row,),
    ).fetchall()
    target = (str(failure_type or ""), normalize_error(error))
    streak = 0
    for idx, (row_ft, row_err) in enumerate(rows):
        if idx == 0 and row_ft is None:
            current = target
        else:
            current = (str(row_ft or ""), normalize_error(row_err or ""))
        if current == target:
            streak += 1
        else:
            break
    return streak


def check_recovery_allowed(
    conn,
    task_row: int,
    failure_type: str,
    error: str = "",
    *,
    max_total_attempts: int = 6,
    max_same_failure: int = 4,
    target_agent: Optional[str] = None,
    is_reassign: bool = False,
) -> GuardDecision:
    """Kurtarma (retry veya reassign) adımının güvenli olup olmadığını denetler."""
    if max_total_attempts and max_total_attempts > 0:
        used = total_attempts(conn, task_row)
        if used >= max_total_attempts:
            return GuardDecision(
                allowed=False,
                code="max_total_attempts",
                reason=(
                    f"Toplam deneme üst sınırına ulaşıldı ({used}/{max_total_attempts}); "
                    "döngü koruması görevi durdurdu"
                ),
                details={"attempts": used, "max_total_attempts": max_total_attempts},
            )

    if is_reassign and target_agent and target_agent != "ekip":
        tried = tried_agents(conn, task_row)
        if target_agent in tried:
            return GuardDecision(
                allowed=False,
                code="cycle_detected",
                reason=f"{target_agent} ajanı bu görev için daha önce denendi; döngü engellendi",
                details={"target_agent": target_agent, "tried": tried},
            )

    if max_same_failure and max_same_failure > 0:
        streak = consecutive_same_failures(conn, task_row, failure_type, error)
        if streak >= max_same_failure:
            return GuardDecision(
                allowed=False,
                code="repeated_failure",
                reason=(
                    f"Aynı hata art arda {streak} kez tekrarlandı [{failure_type}]; "
                    "döngü koruması görevi durdurdu"
                ),
                details={
                    "streak": streak,
                    "max_same_failure": max_same_failure,
                    "failure_type": failure_type,
                },
            )

    return GuardDecision(allowed=True)
