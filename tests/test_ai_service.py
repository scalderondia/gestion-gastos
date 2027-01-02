from __future__ import annotations

from pathlib import Path
import sqlite3
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import BaseModel
import pytest

from app.ai_service import (
    AICache,
    AgyExecutionError,
    AgyOutputParseError,
    AgyTimeoutError,
    AgyUnavailableError,
    build_cache_key,
    build_context_packet,
    compute_data_fingerprint,
    get_ai_cache,
    get_readonly_sqlite_conn,
    parse_structured_output,
    query_with_cache,
    run_agy,
    run_agy_structured,
)
from app.db import get_conn, init_db
from app.main import app
from app.migrations import migrate
from app.seed_data import seed_initial_data


class _InsightPayload(BaseModel):
    summary: str
    score: int
    tags: list[str] = []


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "test_ai.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    monkeypatch.setenv("GASTOS_FAST_TEST", "1")
    get_ai_cache().clear()

    init_db(db_file)
    seed_initial_data()
    migrate()

    with get_conn(db_file) as conn:
        cat_row = conn.execute("SELECT id FROM categories ORDER BY id ASC LIMIT 1").fetchone()
        cat_id = int(cat_row["id"]) if cat_row else None
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto,
                cuotas_pendientes, valor_cuota, tx_type, category_id,
                credit_card_id, categorized_by, updated_at
            ) VALUES (?, 'credit_cmr', '2026-11-10', '2026-11', '2026-11',
                      'JUMBO ONLINE', 'JUMBO ONLINE', 'Titular', 45000,
                      0, 45000, 'gasto', ?, NULL, 'manual', '2026-11-10 10:00:00')
            """,
            ("seed-legacy-1", cat_id),
        )
        conn.execute(
            """
            INSERT INTO uploads (filename, account_type, billing_cycle, total_rows, inserted_rows, uploaded_at)
            VALUES ('cmr_nov.pdf', 'credit_cmr', '2026-11', 1, 1, '2026-11-10 10:05:00')
            """
        )

    yield db_file
    get_ai_cache().clear()


def test_ai_status_available_and_unavailable(temp_db: Path) -> None:
    with TestClient(app) as client:
        with patch("app.ai_service.shutil.which", return_value="C:/bin/agy.exe"):
            res = client.get("/api/ai/status")
        assert res.status_code == 200
        body = res.json()
        assert body["available"] is True
        assert body["resolved_path"] == "C:/bin/agy.exe"
        assert body["data_fingerprint"]
        assert body["cache"]["size"] == 0

        with patch("app.ai_service.shutil.which", return_value=None):
            res_unavail = client.get("/api/ai/status")
        assert res_unavail.status_code == 200
        assert res_unavail.json()["available"] is False
        assert res_unavail.json()["resolved_path"] is None


def test_run_agy_success_plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_TIMEOUT_SECONDS", "25")
    monkeypatch.setenv("AGY_MODEL", "gemini-test")
    fake_proc = SimpleNamespace(returncode=0, stdout="  Resumen listo  \n", stderr="")

    with (
        patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
        patch("app.ai_service.subprocess.run", return_value=fake_proc) as mock_run,
    ):
        output = run_agy("Resume mis gastos")

    assert output == "Resumen listo"
    args, kwargs = mock_run.call_args
    cmd = args[0]
    assert cmd[0] == "/usr/local/bin/agy"
    assert "--print" in cmd
    assert "--disable-slash-commands" in cmd
    assert "--sandbox" in cmd
    assert "--model" in cmd and "gemini-test" in cmd
    assert "--print-timeout" in cmd and "25s" in cmd
    assert cmd[-2] == "--"
    assert cmd[-1] == "Resume mis gastos"
    assert kwargs["timeout"] == 25


def test_structured_output_fenced_and_invalid() -> None:
    fenced = 'Aquí tienes el resultado:\n```json\n{"summary": "Buen mes", "score": 8, "tags": ["ok"]}\n```'
    parsed = parse_structured_output(fenced, _InsightPayload)
    assert parsed.summary == "Buen mes"
    assert parsed.score == 8
    assert parsed.tags == ["ok"]

    raw_json = '{"summary": "Sin fence", "score": 5}'
    parsed_raw = parse_structured_output(raw_json, _InsightPayload)
    assert parsed_raw.summary == "Sin fence"
    assert parsed_raw.tags == []

    with pytest.raises(AgyOutputParseError):
        parse_structured_output("no es json en absoluto", _InsightPayload)

    with pytest.raises(AgyOutputParseError):
        parse_structured_output('{"summary": "Falta score"}', _InsightPayload)


def test_run_agy_structured_uses_subprocess() -> None:
    fake_proc = SimpleNamespace(
        returncode=0,
        stdout='```json\n{"summary": "Controlado", "score": 9}\n```',
        stderr="",
    )
    with (
        patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
        patch("app.ai_service.subprocess.run", return_value=fake_proc),
    ):
        result = run_agy_structured("Evalúa mi mes", _InsightPayload)
    assert result == _InsightPayload(summary="Controlado", score=9, tags=[])


def test_run_agy_errors_timeout_nonzero_and_file_not_found() -> None:
    with (
        patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
        patch(
            "app.ai_service.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="agy", timeout=5),
        ),
    ):
        with pytest.raises(AgyTimeoutError):
            run_agy("hola", timeout_seconds=5)

    with (
        patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
        patch(
            "app.ai_service.subprocess.run",
            return_value=SimpleNamespace(returncode=2, stdout="", stderr="fallo CLI"),
        ),
    ):
        with pytest.raises(AgyExecutionError, match="código 2"):
            run_agy("hola")

    with (
        patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
        patch("app.ai_service.subprocess.run", side_effect=FileNotFoundError("no encontrado")),
    ):
        with pytest.raises(AgyUnavailableError):
            run_agy("hola")


def test_query_cache_hit_and_invalidation_on_db_change(temp_db: Path) -> None:
    cache = AICache(max_size=8)
    fake_proc = SimpleNamespace(returncode=0, stdout="Respuesta 1", stderr="")

    with (
        patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
        patch("app.ai_service.subprocess.run", return_value=fake_proc) as mock_run,
    ):
        with get_conn(temp_db) as conn:
            first = query_with_cache(
                conn,
                prompt="¿Cómo voy?",
                section="overview",
                month="2026-11",
                cache=cache,
            )
            second = query_with_cache(
                conn,
                prompt="¿Cómo voy?",
                section="overview",
                month="2026-11",
                cache=cache,
            )

        assert first["cached"] is False
        assert first["response"] == "Respuesta 1"
        assert second["cached"] is True
        assert second["cache_key"] == first["cache_key"]
        assert mock_run.call_count == 1

        # Insertar una nueva transacción debe invalidar el fingerprint y la caché.
        with get_conn(temp_db) as conn:
            conn.execute(
                """
                INSERT INTO transactions (
                    dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                    description_raw, description_clean, titular_adicional, monto,
                    cuotas_pendientes, valor_cuota, tx_type, categorized_by, updated_at
                ) VALUES ('seed-new-2', 'credit_cmr', '2026-11-12', '2026-11', '2026-11',
                          'CAFE', 'CAFE', 'Titular', 5000, 0, 5000, 'gasto', 'manual', '2026-11-12 12:00:00')
                """
            )
        mock_run.return_value = SimpleNamespace(returncode=0, stdout="Respuesta 2", stderr="")
        with get_conn(temp_db) as conn:
            third = query_with_cache(
                conn,
                prompt="¿Cómo voy?",
                section="overview",
                month="2026-11",
                cache=cache,
            )

        assert third["cached"] is False
        assert third["response"] == "Respuesta 2"
        assert third["data_fingerprint"] != first["data_fingerprint"]
        assert mock_run.call_count == 2

        # Actualizar updated_at en una transacción existente también invalida la caché.
        with get_conn(temp_db) as conn:
            conn.execute(
                "UPDATE transactions SET updated_at = '2026-11-13 09:00:00' WHERE dedup_key = 'seed-new-2'"
            )
        mock_run.return_value = SimpleNamespace(returncode=0, stdout="Respuesta 3", stderr="")
        with get_conn(temp_db) as conn:
            fourth = query_with_cache(
                conn,
                prompt="¿Cómo voy?",
                section="overview",
                month="2026-11",
                cache=cache,
            )

        assert fourth["cached"] is False
        assert fourth["response"] == "Respuesta 3"
        assert fourth["data_fingerprint"] != third["data_fingerprint"]
        assert mock_run.call_count == 3


def test_cache_isolation_by_user_id(temp_db: Path) -> None:
    with get_conn(temp_db) as conn:
        fp_a = compute_data_fingerprint(conn, user_id="user-a")
        fp_b = compute_data_fingerprint(conn, user_id="user-b")

    assert fp_a["hash"] != fp_b["hash"]

    key_a = build_cache_key("overview", {"month": "2026-11"}, fp_a, user_id="user-a", prompt="hola")
    key_b = build_cache_key("overview", {"month": "2026-11"}, fp_b, user_id="user-b", prompt="hola")
    assert key_a != key_b

    # Incluso con el mismo string de fingerprint externo, user_id aísla la clave.
    key_a_same_fp = build_cache_key("overview", {"month": "2026-11"}, "same-fp", user_id="user-a", prompt="hola")
    key_b_same_fp = build_cache_key("overview", {"month": "2026-11"}, "same-fp", user_id="user-b", prompt="hola")
    assert key_a_same_fp != key_b_same_fp


def test_cache_key_includes_effort() -> None:
    key_low = build_cache_key("overview", {"month": "2026-11"}, "same-fp", user_id="u1", effort="low", prompt="hola")
    key_high = build_cache_key("overview", {"month": "2026-11"}, "same-fp", user_id="u1", effort="high", prompt="hola")
    assert key_low != key_high


def test_data_fingerprint_empty_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "empty_fp.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    init_db(db_file)
    migrate()
    with get_conn(db_file) as conn:
        fp = compute_data_fingerprint(conn, user_id="u-empty")
    assert fp["tx_count"] == 0
    assert fp["tx_max_updated"] == ""
    assert fp["up_count"] == 0
    assert fp["up_max_uploaded"] == ""
    assert fp["hash"]


def test_cache_lru_eviction() -> None:
    cache = AICache(max_size=2)
    cache.set("k1", "v1")
    cache.set("k2", "v2")
    assert cache.get("k1") == (True, "v1")  # k1 pasa a ser más reciente
    cache.set("k3", "v3")  # debe desalojar k2
    assert cache.get("k2") == (False, None)
    assert cache.get("k1") == (True, "v1")
    assert cache.get("k3") == (True, "v3")
    stats = cache.stats()
    assert stats["size"] == 2
    assert stats["evictions"] == 1


def test_api_query_fallback_and_error_codes(temp_db: Path) -> None:
    with TestClient(app) as client:
        with patch("app.ai_service.shutil.which", return_value=None):
            res_fb = client.post(
                "/api/ai/query",
                json={"prompt": "Resume", "section": "overview", "month": "2026-11", "allow_fallback": True},
            )
            assert res_fb.status_code == 200
            assert res_fb.json()["ok"] is False
            assert res_fb.json()["fallback"] is True
            assert res_fb.json()["error_code"] == "agy_unavailable"

            res_strict = client.post(
                "/api/ai/query",
                json={"prompt": "Resume", "section": "overview", "month": "2026-11", "allow_fallback": False},
            )
            assert res_strict.status_code == 503

        with (
            patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
            patch(
                "app.ai_service.subprocess.run",
                side_effect=subprocess.TimeoutExpired(cmd="agy", timeout=60),
            ),
        ):
            res_to = client.post(
                "/api/ai/query",
                json={"prompt": "Resume", "section": "overview", "month": "2026-11"},
            )
            assert res_to.status_code == 504

        with (
            patch("app.ai_service.shutil.which", return_value="/usr/local/bin/agy"),
            patch(
                "app.ai_service.subprocess.run",
                return_value=SimpleNamespace(returncode=1, stdout="", stderr="error interno"),
            ),
        ):
            res_err = client.post(
                "/api/ai/query",
                json={"prompt": "Resume", "section": "overview", "month": "2026-11"},
            )
            assert res_err.status_code == 502


def test_readonly_sqlite_helper_blocks_writes(temp_db: Path) -> None:
    with get_readonly_sqlite_conn(temp_db) as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM transactions").fetchone()
        assert int(row["cnt"]) == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM transactions")


def test_readonly_sqlite_helper_special_chars_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    special_dir = tmp_path / "dir with space #1"
    special_dir.mkdir(parents=True, exist_ok=True)
    db_file = special_dir / "gastos #test.db"
    monkeypatch.setenv("GASTOS_DB_PATH", str(db_file))
    init_db(db_file)
    migrate()
    with get_readonly_sqlite_conn(db_file) as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM transactions").fetchone()
        assert int(row["cnt"]) == 0


def test_context_packets_sections_and_legacy_rows(temp_db: Path) -> None:
    with get_conn(temp_db) as conn:
        # Agregar cuotas activas (propia y de terceros) en fila legada (credit_card_id IS NULL)
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto,
                cuotas_pendientes, valor_cuota, tx_type, credit_card_id, categorized_by, updated_at
            ) VALUES (?, 'credit_cmr', '2026-11-11', '2026-11', '2026-11',
                      'NOTEBOOK PRO', 'NOTEBOOK PRO', 'Titular', 300000,
                      3, 100000, 'gasto', NULL, 'manual', '2026-11-11 10:00:00')
            """,
            ("seed-legacy-own-inst",),
        )
        conn.execute(
            """
            INSERT INTO transactions (
                dedup_key, account_type, purchase_date, purchase_month, billing_cycle,
                description_raw, description_clean, titular_adicional, monto,
                cuotas_pendientes, valor_cuota, tx_type, third_party_name, credit_card_id, categorized_by, updated_at
            ) VALUES (?, 'credit_cmr', '2026-11-12', '2026-11', '2026-11',
                      'COMPRA AMIGO', 'COMPRA AMIGO', 'Titular', 90000,
                      2, 45000, 'terceros', 'Amigo', NULL, 'manual', '2026-11-12 10:00:00')
            """,
            ("seed-legacy-tp-inst",),
        )

        for sec in ("overview", "credit_cards", "projections", "net_worth", "transactions_summary"):
            packet = build_context_packet(conn, section=sec, month="2026-11")
            assert packet["section"] == sec
            assert packet["month"] == "2026-11"

        overview = build_context_packet(conn, section="overview", month="2026-11")
        assert overview["summary"]["total_gasto"] == 145000
        assert overview["summary"]["total_terceros"] == 45000
        assert overview["summary"]["tx_count"] == 3

        projections = build_context_packet(conn, section="projections", month="2026-11")
        months = projections["projections"]["months"]
        assert months[0]["month"] == "2026-12"
        assert months[0]["total_cuotas"] == 100000
        assert months[0]["total_terceros"] == 45000
        assert months[1]["month"] == "2027-01"
        assert months[1]["total_cuotas"] == 100000
        assert months[1]["total_terceros"] == 0

        cc_packet = build_context_packet(conn, section="credit_cards", month="2026-11")
        legacy_cards = [c for c in cc_packet["credit_cards"]["cards"] if c["is_legacy"] is True]
        assert len(legacy_cards) == 1
        assert legacy_cards[0]["credit_card_id"] is None

        with pytest.raises(ValueError):
            build_context_packet(conn, section="unknown_section", month="2026-11")
