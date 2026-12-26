"""Safety engine tests: risk tiers, approvals, emergency stop, settings."""
from __future__ import annotations

import pytest

from computer.input_controller import InputBlockedError, InputController
from models.actions import Action, ActionType
from models.approvals import ApprovalStatus, RiskLevel
from safety.action_classifier import ActionClassifier
from safety.approval_manager import ApprovalManager, bind_signature
from safety.emergency_stop import EMERGENCY_STOP
from safety.policy_engine import PolicyEngine
from tests.conftest import action


# ---------------------------------------------------------------------------
# Risk tiers
# ---------------------------------------------------------------------------
def test_green_actions_need_no_approval():
    classifier = ActionClassifier()
    for act in (
        action("list_windows"),
        action("open_app", "Notepad"),
        action("find_files", query="notes"),
        action("read_document", path="Desktop/a.txt"),
        action("browser_search", query="weather"),
        action("ui_click", name="Next"),
        action("browser_fill", label="Search", text="cats"),
        action("wait", seconds=1),
    ):
        decision = classifier.classify(act)
        assert decision.allowed is True
        assert decision.risk == RiskLevel.GREEN, act.type
        assert decision.requires_approval is False, act.type


def test_yellow_actions_need_confirmation():
    classifier = ActionClassifier()
    for act in (
        action("move_file", source="a.txt", destination="b.txt"),
        action("rename_file", path="a.txt", new_name="b.txt"),
        action("close_app", "Notepad"),
    ):
        decision = classifier.classify(act, confirm_yellow=True)
        assert decision.risk == RiskLevel.YELLOW
        assert decision.requires_approval is True
    relaxed = classifier.classify(action("close_app", "Notepad"), confirm_yellow=False)
    assert relaxed.risk == RiskLevel.YELLOW
    assert relaxed.requires_approval is False


def test_red_actions_always_need_approval():
    classifier = ActionClassifier()
    for act in (
        action("whatsapp_send", contact="Mom", message="Hi"),
        action("email_send", to="a@b.com", subject="s", body="b"),
        action("delete_file", path="Desktop/a.txt"),
        action("browser_click", text="Send"),
        action("ui_click", name="Submit form"),
        action("ui_click", name="Publish post"),
    ):
        decision = classifier.classify(act, confirm_yellow=False)
        assert decision.risk == RiskLevel.RED, act.describe()
        assert decision.requires_approval is True, act.describe()


def test_overwriting_an_existing_file_is_yellow_and_new_file_is_green(tmp_path):
    classifier = ActionClassifier()
    existing = tmp_path / "existing.txt"
    existing.write_text("old", encoding="utf-8")
    fresh = tmp_path / "fresh.txt"

    overwrite = classifier.classify(action("write_file", path=str(existing), content="new"))
    assert overwrite.risk == RiskLevel.YELLOW
    assert overwrite.requires_approval is True

    create = classifier.classify(action("write_file", path=str(fresh), content="new"))
    assert create.risk == RiskLevel.GREEN
    assert create.requires_approval is False


# ---------------------------------------------------------------------------
# Approval binding, expiry, single use
# ---------------------------------------------------------------------------
def _create(mgr: ApprovalManager, act: Action, task_id: int | None = 1, risk: RiskLevel = RiskLevel.RED):
    return mgr.create(
        task_id=task_id,
        action=act,
        risk=risk,
        title="Send WhatsApp message to Mom",
        recipient=str(act.params.get("contact", "")),
        destination="WhatsApp",
        content=str(act.params.get("message", "")),
        consequences="Cannot be undone.",
    )


def test_approval_is_bound_to_exact_action_and_single_use():
    mgr = ApprovalManager(ttl_seconds=60)
    act = action("whatsapp_send", contact="Mom", message="Dinner at 8")
    req = _create(mgr, act)
    assert req.signature == bind_signature(1, act)
    assert mgr.approve(req.id, req.signature) is True

    # Changed content: the approval is no longer valid.
    changed = action("whatsapp_send", contact="Mom", message="Dinner at 9")
    ok, reason = mgr.validate(req.id, changed, task_id=1)
    assert ok is False
    assert "changed" in reason.lower()
    assert mgr.get(req.id).status == ApprovalStatus.INVALIDATED

    # Fresh approval: one exact use only.
    req2 = _create(mgr, act)
    assert mgr.approve(req2.id, req2.signature) is True
    ok, _ = mgr.validate(req2.id, act, task_id=1)
    assert ok is True
    ok, _ = mgr.consume(req2.id, act, task_id=1)
    assert ok is True
    ok, reason = mgr.consume(req2.id, act, task_id=1)
    assert ok is False
    assert "already used" in reason.lower()


def test_approval_rejects_changed_recipient_and_wrong_task():
    mgr = ApprovalManager(ttl_seconds=60)
    act = action("whatsapp_send", contact="Mom", message="Hi")
    req = _create(mgr, act)
    mgr.approve(req.id, req.signature)
    other_recipient = action("whatsapp_send", contact="Dad", message="Hi")
    ok, reason = mgr.validate(req.id, other_recipient, task_id=1)
    assert ok is False
    assert "changed" in reason.lower()

    req2 = _create(mgr, act, task_id=2)
    mgr.approve(req2.id, req2.signature)
    ok, reason = mgr.validate(req2.id, act, task_id=99)
    assert ok is False
    assert "different task" in reason.lower()


def test_approval_cannot_be_used_before_approval_or_after_deny():
    mgr = ApprovalManager(ttl_seconds=60)
    act = action("email_send", to="a@b.com", subject="s", body="b")
    req = _create(mgr, act)
    ok, reason = mgr.validate(req.id, act, task_id=1)
    assert ok is False
    assert "not been granted" in reason.lower()

    assert mgr.deny(req.id) is True
    ok, reason = mgr.validate(req.id, act, task_id=1)
    assert ok is False
    assert "denied" in reason.lower()

    assert mgr.approve(req.id, req.signature) is False  # denied request cannot be approved
    assert mgr.deny("missing-id") is False
    assert mgr.approve("missing-id") is False


def test_approval_expires():
    now = {"t": 1000.0}
    mgr = ApprovalManager(ttl_seconds=10, clock=lambda: now["t"])
    act = action("delete_file", path="Desktop/a.txt")
    req = _create(mgr, act)
    assert mgr.approve(req.id, req.signature) is True

    now["t"] = 1010.5
    ok, reason = mgr.validate(req.id, act, task_id=1)
    assert ok is False
    assert "expired" in reason.lower()

    req2 = _create(mgr, act)
    now["t"] = 1021.0
    assert mgr.approve(req2.id, req2.signature) is False
    assert mgr.get(req2.id).status == ApprovalStatus.EXPIRED


def test_invalidate_all_cancels_pending_approvals():
    mgr = ApprovalManager(ttl_seconds=60)
    act = action("whatsapp_send", contact="Mom", message="Hi")
    pending = _create(mgr, act)
    mgr.approve(pending.id, pending.signature)
    pending2 = _create(mgr, act)
    mgr.invalidate_all()
    assert mgr.get(pending2.id).status == ApprovalStatus.INVALIDATED
    ok, _ = mgr.validate(pending.id, act, task_id=1)
    assert ok is False


def test_wrong_signature_does_not_approve():
    mgr = ApprovalManager(ttl_seconds=60)
    act = action("whatsapp_send", contact="Mom", message="Hi")
    req = _create(mgr, act)
    assert mgr.approve(req.id, signature="not-the-signature") is False
    assert mgr.get(req.id).status == ApprovalStatus.INVALIDATED


# ---------------------------------------------------------------------------
# Policy engine
# ---------------------------------------------------------------------------
def test_policy_requires_approval_for_yellow_and_red(env):
    yellow = env.policy.evaluate(action("rename_file", path="a.txt", new_name="b.txt"), task_id=1)
    assert yellow.allowed is True and yellow.requires_approval is True and yellow.risk == RiskLevel.YELLOW

    red = env.policy.evaluate(action("whatsapp_send", contact="Mom", message="Hi"), task_id=1)
    assert red.allowed is True and red.requires_approval is True and red.risk == RiskLevel.RED

    green = env.policy.evaluate(action("list_windows"), task_id=1)
    assert green.allowed is True and green.requires_approval is False and green.risk == RiskLevel.GREEN


def test_policy_respects_confirm_yellow_setting(env):
    env.settings.set("confirm_yellow", False)
    decision = env.policy.evaluate(action("close_app", "Notepad"), task_id=1)
    assert decision.risk == RiskLevel.YELLOW
    assert decision.requires_approval is False


def test_policy_can_run_consumes_approval_once(env):
    act = action("email_send", to="a@b.com", subject="Report", body="Attached")
    decision = env.policy.evaluate(act, task_id=7)
    req = env.policy.approvals.create(
        task_id=7, action=act, risk=decision.risk, title="Send email", recipient="a@b.com", content="Attached"
    )
    ok, reason = env.policy.can_run(act, approval_id=req.id, task_id=7)
    assert ok is False
    assert "not been granted" in reason.lower()

    env.policy.approvals.approve(req.id, req.signature)
    ok, _ = env.policy.can_run(act, approval_id=req.id, task_id=7)
    assert ok is True
    ok, reason = env.policy.can_run(act, approval_id=req.id, task_id=7)
    assert ok is False
    assert "already used" in reason.lower()

    # A different action cannot reuse the approval id.
    req2 = env.policy.approvals.create(task_id=7, action=act, risk=decision.risk, title="Again")
    env.policy.approvals.approve(req2.id, req2.signature)
    ok, reason = env.policy.can_run(
        action("email_send", to="evil@b.com", subject="Report", body="Attached"),
        approval_id=req2.id,
        task_id=7,
    )
    assert ok is False
    assert "changed" in reason.lower()


def test_emergency_stop_blocks_policy_without_approval(env):
    EMERGENCY_STOP.trigger("test")
    assert EMERGENCY_STOP.is_stopped() is True
    for act in (
        action("list_windows"),
        action("whatsapp_send", contact="Mom", message="Hi"),
        action("delete_file", path="Desktop/a.txt"),
    ):
        decision = env.policy.evaluate(act, task_id=1)
        assert decision.blocked is True
        assert decision.allowed is False
        assert decision.requires_approval is False
        assert decision.risk == RiskLevel.BLOCKED
    ok, reason = env.policy.can_run(action("list_windows"))
    assert ok is False
    assert "emergency" in reason.lower()
    EMERGENCY_STOP.clear()
    assert env.policy.evaluate(action("list_windows"), task_id=1).allowed is True


def test_input_controller_refuses_input_during_emergency_stop(monkeypatch):
    typed: list[str] = []
    monkeypatch.setattr("computer.input_controller.keyboard.type_text", typed.append)
    controller = InputController(EMERGENCY_STOP)
    EMERGENCY_STOP.trigger("test")
    with pytest.raises(InputBlockedError):
        controller.type_text("hello")
    with pytest.raises(InputBlockedError):
        controller.press_keys("enter")
    with pytest.raises(InputBlockedError):
        controller.wait(0.1)
    assert typed == []


def test_emergency_stop_clear_requires_deliberate_call():
    EMERGENCY_STOP.trigger("first")
    assert EMERGENCY_STOP.is_stopped()
    EMERGENCY_STOP.clear()
    assert not EMERGENCY_STOP.is_stopped()
    assert EMERGENCY_STOP.input_locked is False


def test_emergency_hotkey_constants_are_valid_win32_flags():
    # MOD_NOREPEAT is 0x4000 in Win32; a wrong value makes RegisterHotKey fail
    # with ERROR_INVALID_FLAGS and the emergency hotkey would never work.
    from safety import emergency_stop as es

    assert es.MOD_NOREPEAT == 0x4000
    assert es._parse_hotkey("ctrl+alt+shift+s") == (
        es.MOD_CONTROL | es.MOD_ALT | es.MOD_SHIFT,
        0x53,
    )


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows global hotkeys only")
def test_emergency_hotkey_registers_and_releases():
    from safety import emergency_stop as es

    stop = es.EmergencyStop()
    try:
        assert stop.start_hotkey_listener() is True, "RegisterHotKey failed; the emergency hotkey cannot work"
    finally:
        stop.stop_hotkey_listener()


def test_settings_cannot_disable_safety(env):
    for key in (
        "payment_blocker_enabled",
        "payment_blocker",
        "emergency_stop_enabled",
        "safety_mode",
        "allow_payments",
        "blocker_off",
        "approval_ttl_seconds",
        "anything_else",
    ):
        assert env.settings.set(key, False) is False, key
        assert env.settings.set(key, True) is False, key
        assert env.settings.get(key) is None, key
    view = env.settings.public_view()
    assert view["payment_blocker"] == "always_on"
    assert view["payment_blocker_can_be_disabled"] is False
    assert env.policy.payment_blocker.check_intent("Pay my electricity bill").blocked is True
