"""Panel başlarken ajan modelleri koddaki AGENT_MODELS'ten güncellenir (Sprint 5).

Önceden mevcut veritabanında modeller yalnızca yeni ajan eklenince yazılıyordu; Master 9B'ye,
backend/testing qwen2.5-coder:7b'ye geçtikten sonra panel hâlâ qwen3.5:4b ve gemma3:4b gösteriyordu.
"""
import json
import sqlite3

import start
import import_model_scores


def _models(db):
    with sqlite3.connect(db) as conn:
        return dict(conn.execute("SELECT agent_name, model_name FROM agents"))


def test_eski_veritabaninda_modeller_guncellenir(tmp_path, monkeypatch):
    db = tmp_path / "agents.db"
    monkeypatch.setattr(import_model_scores, "DATABASE_PATH", db)
    assert "sıfırdan" in start.prepare_database(db, fresh=True)
    with sqlite3.connect(db) as conn:   # eski kurulum: Sprint 4 modelleri
        conn.execute("UPDATE agents SET model_name = 'qwen3.5:4b (no-think)', coding_score = 57 "
                     "WHERE agent_name = 'agent_mahmut'")
        conn.execute("UPDATE agents SET model_name = 'gemma3:4b' WHERE agent_name IN ('agent_merve', 'agent_okan')")
    assert "mevcut" in start.prepare_database(db, fresh=False)
    models = _models(db)
    assert models["agent_mahmut"] == start.config.MASTER_MODEL
    assert models["agent_merve"] == models["agent_okan"] == "qwen2.5-coder:7b"
    with sqlite3.connect(db) as conn:
        scores = conn.execute("SELECT coding_score, reasoning_score, context_score FROM agents "
                              "WHERE agent_name = 'agent_mahmut'").fetchone()
    assert scores == (67, 90, 93)   # 9B'nin kendi ölçümü; eski 4B puanı (57, 83, 80) değil


def test_master_modeli_ortam_degiskeniyle_degisirse_kart_onu_gosterir(tmp_path, monkeypatch):
    db = tmp_path / "agents.db"
    monkeypatch.setattr(import_model_scores, "DATABASE_PATH", db)
    monkeypatch.setattr(start.config, "MASTER_MODEL", "qwen3.5:9b")
    start.prepare_database(db, fresh=True)
    assert _models(db)["agent_mahmut"] == "qwen3.5:9b"


def test_olculmemis_model_once_bos_olcum_gelince_dolar(tmp_path, monkeypatch):
    """Ölçümü olmayan bir model seçilirse puanlar boş kalır; model_eval sonucu kendi klasörüne
    yazılınca elle kopyalanmadan veritabanına geçer."""
    db = tmp_path / "agents.db"
    eval_file = tmp_path / "model_eval_zor_sonuclari.json"
    monkeypatch.setattr(import_model_scores, "DATABASE_PATH", db)
    monkeypatch.setattr(import_model_scores, "EVAL_PATH", eval_file)
    monkeypatch.setattr(start.config, "MASTER_MODEL", "yeni-model:12b")
    start.prepare_database(db, fresh=True)
    with sqlite3.connect(db) as conn:   # ölçüm yokken boş
        assert conn.execute("SELECT coding_score FROM agents WHERE agent_name = 'agent_mahmut'").fetchone()[0] is None

    eval_file.write_text(json.dumps([{"model": "yeni-model:12b", "coding": 64, "reasoning": 88,
                                      "context": 85, "tarih": "2026-12-03 10:00"}]), encoding="utf-8")
    monkeypatch.setitem(import_model_scores.AGENT_MODELS, "agent_mahmut", "yeni-model:12b")
    start.prepare_database(db, fresh=False)
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT model_name, coding_score, reasoning_score, context_score FROM agents "
                           "WHERE agent_name = 'agent_mahmut'").fetchone()
    assert row == (start.config.MASTER_MODEL, 64, 88, 85)


def test_olcum_no_think_etiketiyle_gelirse_de_eslesir(tmp_path, monkeypatch):
    """model_eval ölçümü "<model> (no-think)" diye etiketler; AGENT_MODELS gerçek adı tutar."""
    db = tmp_path / "agents.db"
    eval_file = tmp_path / "model_eval_zor_sonuclari.json"
    monkeypatch.setattr(import_model_scores, "DATABASE_PATH", db)
    monkeypatch.setattr(import_model_scores, "EVAL_PATH", eval_file)
    eval_file.write_text(json.dumps([{"model": start.config.MASTER_MODEL + " (no-think)", "coding": 67,
                                      "reasoning": 90, "context": 93, "tarih": "2026-12-03 10:18"}]),
                         encoding="utf-8")
    start.prepare_database(db, fresh=True)
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT model_name, coding_score, reasoning_score, context_score FROM agents "
                           "WHERE agent_name = 'agent_mahmut'").fetchone()
    assert row == (start.config.MASTER_MODEL, 67, 90, 93)
