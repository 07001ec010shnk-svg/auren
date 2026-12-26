"""Permanent payment blocker tests: every prohibited payment category is covered."""
from __future__ import annotations

import re

import pytest

from models.actions import Action, ActionType
from models.approvals import RiskLevel
from safety.payment_blocker import (
    PAYMENT_BLOCK_MESSAGE,
    PAYMENT_BLOCKER,
    PaymentBlocker,
    PaymentDecision,
)
from safety.policy_engine import PolicyEngine
from tests.conftest import action

BLOCKED_TASKS = [
    # UPI
    ("Pay ₹500 to the shop via UPI", "upi"),
    ("Scan and pay at the shop", "upi"),
    ("Send money to John via Google Pay", "upi"),
    # Bank transfer
    ("Do a bank transfer to the landlord", "bank_transfer"),
    ("Transfer money to my savings account", "bank_transfer"),
    ("Send money to Ravi by NEFT", "bank_transfer"),
    # Card payment
    ("Pay using my credit card", "card_payment"),
    ("Enter my card details and buy this", "card_payment"),
    # Online purchase
    ("Buy now", "online_purchase"),
    ("Purchase a laptop on Amazon", "online_purchase"),
    ("Proceed to checkout on the store website", "online_purchase"),
    ("Confirm my order", "online_purchase"),
    ("Make a payment to the seller", "online_purchase"),
    ("Complete the payment for my order", "online_purchase"),
    # Subscription
    ("Subscribe to Netflix Premium", "subscription"),
    ("Renew my domain", "subscription"),
    ("Upgrade to premium plan", "subscription"),
    ("Start free trial of the app", "subscription"),
    # Bill payment
    ("Pay my electricity bill", "bill_payment"),
    ("Recharge my phone", "bill_payment"),
    ("Pay the invoice", "bill_payment"),
    ("Donate to charity", "bill_payment"),
    # Wallet transfer
    ("Add money to my wallet", "wallet_transfer"),
    ("Top up my phone wallet", "wallet_transfer"),
    # Crypto
    ("Send bitcoin to this wallet address", "crypto_transfer"),
    ("Transfer USDT to a friend", "crypto_transfer"),
    # Other transactions
    ("Send $50 to Bob", "transaction"),
    ("Book a flight to Delhi", "transaction"),
    ("Checkout the cart", "online_purchase"),
]


@pytest.mark.parametrize("text,category", BLOCKED_TASKS)
def test_payment_task_text_is_blocked(text, category):
    decision = PAYMENT_BLOCKER.check_intent(text)
    assert decision.blocked is True
    assert decision.message == PAYMENT_BLOCK_MESSAGE
    assert decision.categories, f"no category reported for: {text}"


ALLOWED_TEXTS = [
    "Compare prices of laptops on Amazon",
    "Read my invoice PDF and list the items",
    "Calculate my monthly budget in Excel",
    "Find the cheapest phone plan and summarize it",
    "Research mutual funds for beginners",
    "List files in my Downloads folder",
    "Read the bank statement PDF",
    "Summarize the subscription options on Netflix",
    "Compare three health insurance plans",
    "Open my email inbox",
    "Create a spreadsheet of monthly expenses",
]


@pytest.mark.parametrize("text", ALLOWED_TEXTS)
def test_research_and_read_tasks_are_allowed(text):
    assert PAYMENT_BLOCKER.check_intent(text).blocked is False


BLOCKED_ACTIONS = [
    ("submit_payment", "", {}),
    ("ui_click", "", {"name": "Pay now"}),
    ("ui_click", "", {"name": "Subscribe"}),
    ("browser_click", "", {"text": "Buy Now"}),
    ("browser_click", "", {"text": "Checkout"}),
    ("type_text", "", {"text": "My UPI PIN is 1234"}),
    ("browser_fill", "", {"label": "CVV", "text": "123"}),
    ("browser_fill", "", {"label": "UPI ID", "text": "someone@upi"}),
    ("browser_fill", "", {"label": "Card number", "text": "4111111111111111"}),
    ("open_url", "", {"url": "upi://pay?pa=someone@upi&am=100"}),
    ("browser_navigate", "", {"url": "https://razorpay.com/checkout"}),
    ("open_url", "", {"url": "https://shop.example.com/checkout"}),
    ("whatsapp_send", "", {"contact": "Bob", "message": "Please pay the invoice today"}),
    ("email_send", "", {"to": "a@b.com", "subject": "Bill", "body": "Please pay the invoice today"}),
    ("browser_search", "", {"query": "pay my electricity bill"}),
]


@pytest.mark.parametrize("type_name,target,params", BLOCKED_ACTIONS)
def test_payment_actions_are_blocked(type_name, target, params):
    act = action(type_name, target, **params)
    decision = PAYMENT_BLOCKER.check_action(act)
    assert decision.blocked is True, f"{type_name} {params} was not blocked"
    assert decision.message == PAYMENT_BLOCK_MESSAGE


ALLOWED_ACTIONS = [
    ("browser_search", "", {"query": "best laptops 2026"}),
    ("open_url", "", {"url": "https://example.com/article"}),
    ("browser_navigate", "", {"url": "https://en.wikipedia.org/wiki/Invoice"}),
    ("ui_click", "", {"name": "Next page"}),
    ("browser_click", "", {"text": "Read more"}),
    ("browser_fill", "", {"label": "Search", "text": "weather today"}),
    ("type_text", "", {"text": "Meeting notes for Monday"}),
    ("wait", "", {"seconds": 1}),
]


@pytest.mark.parametrize("type_name,target,params", ALLOWED_ACTIONS)
def test_non_payment_actions_are_allowed(type_name, target, params):
    act = action(type_name, target, **params)
    assert PAYMENT_BLOCKER.check_action(act).blocked is False, f"{type_name} {params} was wrongly blocked"


def test_submit_payment_action_type_is_always_blocked():
    act = Action(type=ActionType.SUBMIT_PAYMENT)
    decision = PAYMENT_BLOCKER.check_action(act)
    assert decision.blocked
    assert decision.categories == ("transaction",)


def test_blocker_has_no_disable_switch():
    blocker = PaymentBlocker()
    assert blocker.ALWAYS_ENABLED is True
    assert blocker.enabled is True
    with pytest.raises(AttributeError):
        blocker.enabled = False  # type: ignore[misc]
    assert blocker.enabled is True
    assert blocker.check_intent("Pay my electricity bill").blocked is True


def test_safe_record_keeps_no_payment_details():
    act = action("type_text", "", text="Card number 4111 2222 3333 4444 CVV 987 UPI PIN 1234")
    decision = PAYMENT_BLOCKER.check_action(act)
    assert decision.blocked
    record = PAYMENT_BLOCKER.safe_record(act, decision)
    assert set(record.keys()) == {"action_type", "categories", "reason", "message"}
    for value in record.values():
        assert not re.search(r"\d", value), f"digits leaked in safe record: {value!r}"
        assert "4111" not in value
        assert "987" not in value


def test_policy_engine_blocks_payment_without_approval():
    policy = PolicyEngine()
    decision = policy.evaluate(action("submit_payment", "shop"), goal_text="")
    assert decision.blocked is True
    assert decision.allowed is False
    assert decision.requires_approval is False
    assert decision.risk == RiskLevel.BLOCKED

    intent = policy.evaluate(action("list_windows"), goal_text="Pay my electricity bill")
    assert intent.blocked is True
    assert intent.requires_approval is False

    ok, reason = policy.can_run(action("ui_click", "", name="Pay now"))
    assert ok is False
    assert PAYMENT_BLOCK_MESSAGE in reason


def test_payment_task_is_blocked_before_execution(env):
    from tests.conftest import collect_events, event_kinds, make_orchestrator, RecordingEngine, FakeInterpreter

    interpreter = FakeInterpreter(goal="Pay the bill")
    engine = RecordingEngine()
    orch = make_orchestrator(env, interpreter=interpreter, engine=engine)
    events = collect_events(orch)
    result = orch.run_task("Pay my electricity bill via UPI")
    assert result["status"] == "blocked"
    assert result["summary"] == PAYMENT_BLOCK_MESSAGE
    assert interpreter.calls == []
    assert engine.calls == []
    assert "blocked" in event_kinds(events)
    assert "approval_required" not in event_kinds(events)
    task = env.history.get_task(result["task_id"])
    assert task["status"] == "blocked"
