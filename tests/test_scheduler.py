"""
target_chat_id 기본값 로직 회귀 테스트. 재기동 직후 target_chat_id가 None으로
남아있어서 능동형 알림/자정 일기 전송이 스킵되던 실제 프로덕션 버그
(scheduler.py의 _default_target_chat_id 도입 배경)를 다시 잡아내기 위함.
"""
import scheduler


def test_default_target_chat_id_parses_valid_numeric_id(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "681097799")
    assert scheduler._default_target_chat_id() == 681097799


def test_default_target_chat_id_returns_none_when_unset(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "")
    assert scheduler._default_target_chat_id() is None


def test_default_target_chat_id_returns_none_for_non_numeric_value(monkeypatch):
    monkeypatch.setattr(scheduler, "ALLOWED_TELEGRAM_USER_ID", "not-a-number")
    assert scheduler._default_target_chat_id() is None


def test_module_level_target_chat_id_set_at_import_time():
    # conftest.py가 import 전에 ALLOWED_TELEGRAM_USER_ID="12345"를 세팅해두므로,
    # 재시작 직후(=이 모듈이 막 import된 시점)에도 target_chat_id가 이미
    # 채워져 있어야 한다 — 이게 바로 그 버그가 고쳐졌는지 보는 핵심 단언.
    assert scheduler.target_chat_id == 12345


def test_set_and_get_target_chat_id_roundtrip():
    original = scheduler.get_target_chat_id()
    try:
        scheduler.set_target_chat_id(999)
        assert scheduler.get_target_chat_id() == 999
    finally:
        scheduler.set_target_chat_id(original)
