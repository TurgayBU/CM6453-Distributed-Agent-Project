"""Panel başlarken ajan modelleri koddaki AGENT_MODELS'ten güncellenir (Sprint 5).

Önceden mevcut veritabanında modeller yalnızca yeni ajan eklenince yazılıyordu; Master 9B'ye,
backend/testing qwen2.5-coder:7b'ye geçtikten sonra panel hâlâ qwen3.5:4b ve gemma3:4b gösteriyordu.
"""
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
        score = conn.execute("SELECT coding_score FROM agents WHERE agent_name = 'agent_mahmut'").fetchone()[0]
    assert score is None   # 9B ölçülmedi: eski 4B puanı gösterilmez


def test_master_modeli_ortam_degiskeniyle_degisirse_kart_onu_gosterir(tmp_path, monkeypatch):
    db = tmp_path / "agents.db"
    monkeypatch.setattr(import_model_scores, "DATABASE_PATH", db)
    monkeypatch.setattr(start.config, "MASTER_MODEL", "qwen3.5:9b")
    start.prepare_database(db, fresh=True)
    assert _models(db)["agent_mahmut"] == "qwen3.5:9b"
