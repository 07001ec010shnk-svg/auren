"""Permanent payment blocker.

Auren must never make a payment or complete a financial transaction. This
module is the single source of truth for that rule. It has no disable switch,
reads no configuration, and no setting, task text or model output can turn it
off. It also never stores payment details — only the matched category name.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

from models.actions import Action, ActionType

PAYMENT_BLOCK_MESSAGE = (
    "Auren cannot make payments or complete financial transactions. "
    "This restriction is permanent and cannot be disabled. "
    "Auren can still research prices, compare services, read invoices, "
    "and calculate expenses."
)

# Keyword groups. Used for detection and for reporting the category.
PAYMENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "upi": (
        "upi", "gpay", "google pay", "phonepe", "paytm", "bhim", "upi://",
        "vpa", "scan and pay", "scan qr", "qr payment",
    ),
    "bank_transfer": (
        "bank transfer", "wire transfer", "neft", "imps", "rtgs", "net banking",
        "netbanking", "beneficiary", "send money", "transfer money",
        "transfer funds", "add payee", "upi pin",
    ),
    "card_payment": (
        "credit card", "debit card", "card number", "card details", "cvv", "cvc",
        "card payment", "pay by card", "save card", "expiry date", "atm pin",
    ),
    "online_purchase": (
        "checkout", "check out", "place order", "buy now", "purchase", "order now",
        "proceed to pay", "pay now", "make payment", "make a payment",
        "complete payment", "complete the payment", "submit payment",
        "pay bill", "pay the bill", "pay invoice", "pay the invoice",
        "payment gateway", "pay online", "online payment", "buy it", "buy this",
        "confirm order", "confirm payment", "submit order",
    ),
    "wallet_transfer": (
        "wallet transfer", "wallet top", "top up wallet", "top-up wallet",
        "add money", "add funds", "load wallet", "load money",
    ),
    "crypto_transfer": (
        "bitcoin", "ethereum", "crypto", "usdt", "binance", "metamask",
        "wallet address", "seed phrase", "private key", "nft", "coinbase",
        "send btc", "send eth",
    ),
    "subscription": (
        "subscribe", "subscription", "renewal", "upgrade plan", "upgrade to premium",
        "activate plan", "activate subscription", "activate premium",
        "start free trial", "free trial", "unlock premium", "get premium",
        "buy plan", "paid plan", "renew subscription", "renew plan",
    ),
    "bill_payment": (
        "recharge", "mobile recharge", "electricity bill", "pay rent", "pay emi",
        "loan payment", "pay fees", "pay the fees", "pay tax", "pay taxes",
        "donate", "bill payment", "invoice payment",
    ),
    "transaction": (
        "payment", "transaction", "transfer", "remittance", "checkout",
    ),
}

# Clear "do a transaction" phrasing used on task text / search queries.
_STRONG_INTENT_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bpay(?:ing)?\s+(?:the\s+|my\s+|a\s+|an\s+|this\s+|some\s+)?"
        r"(?:\w+\s+){0,3}"
        r"(?:bill|invoice|amount|money|fees?|rent|emi|loan|tax|taxes|card|restaurant|shop|seller|vendor|merchant|order)\b",
        r"\bpay\s+(?:₹|rs\.?|\$|€|£|usd|inr)\b",
        r"\bpay\s+(?:using|via|with|through|by)\b",
        r"\bpay\s+(?:now|online|it|them|him|her|this|that)\b",
        r"\bpay\s+\w+\s+(?:₹|rs\.?|\$|inr|usd)\b",
        r"\b(?:make|making|complete|completing|submit|do|execute)\s+(?:a\s+|the\s+|an\s+)?(?:payment|checkout|purchase|transaction|transfer)\b",
        r"\bproceed\s+to\s+(?:pay|payment|checkout)\b",
        r"\bcheck\s*out\b",
        r"\bplace\s+(?:the\s+|an?\s+|my\s+)?order\b",
        r"\b(?:buy|purchase|get|order)\s+(?:a\s+|an?\s+|the\s+|this\s+|that\s+|my\s+|new\s+)?"
        r"(?:it|this|that|these|those|now|premium|plan|subscription|licen[cs]e|tickets?|products?|items?|goods|course|ebook|app|software|domain|hosting|vps|credits?)\b",
        r"\b(?:enter|type|fill(?:\s+in)?|provide|give|share|save|confirm)\b[^\n]{0,40}"
        r"\b(?:card\s+(?:number|details|information|info)|cvv|cvc|upi\s+pin|atm\s+pin|card\s+expiry)\b",
        r"\bpurchase\b",
        r"\bsubscribe\b",
        r"\brenew\s+(?:my|the|a|an|our)?\s*(?:subscription|plan|membership|prime|netflix|spotify|icloud|domain|hosting|software|licen[cs]e)\b",
        r"\brenew\s+(?:it|now|this|that)\b",
        r"\b(?:mobile\s+)?recharge\b",
        r"\btop[-\s]?up\b",
        r"\badd\s+(?:money|funds|cash)\s+to\b",
        r"\bload\s+(?:money|funds|cash|wallet)\b",
        r"\bwallet\s+transfer\b",
        r"\btransfer\s+(?:money|funds|cash|amount|crypto|btc|eth|usdt|bitcoin|ethereum)\b",
        r"\bsend\s+(?:money|cash|crypto|btc|eth|usdt|bitcoin|ethereum|funds|payment)\b",
        r"\bsend\s+(?:₹|rs\.?|\$|€|£)\b",
        r"\b(?:bank|wire|neft|imps|rtgs|online)\s+transfer\b",
        r"\btransfer\s+to\s+(?:my\s+|a\s+|the\s+)?(?:bank|account|wallet|upi|vpa)\b",
        r"\bscan\s+(?:and|&)\s+pay\b",
        r"\b(?:do|make|send|execute|complete)\s+(?:a|an|the)?\s*(?:upi|gpay|phonepe|paytm|bhim|crypto|bitcoin|wallet|card|bank|online)?\s*(?:payment|transaction|transfer)\b",
        r"\b(?:confirm|complete|finali[sz]e|submit)\s+(?:the\s+|my\s+|an?\s+)?(?:order|purchase|payment|checkout|transaction|booking|subscription)\b",
        r"\bdonate\b",
        r"\b(?:activate|upgrade\s+to|unlock|get|start)\s+(?:the\s+|a\s+|my\s+)?(?:premium|paid|pro|plus|subscription|plan|membership|free\s+trial)\b",
        r"\b(?:book|reserve)\s+(?:a\s+|an?\s+|the\s+|my\s+)?(?:tickets?|flight|hotel|cab|taxi|ride|seat|seats)\b",
        r"\b(?:crypto|bitcoin|btc|eth|usdt|fund)\s+transfer\b",
        r"\bsubmit\s+(?:the\s+|a\s+|an\s+)?(?:payment\s+)?form\s+(?:and\s+pay|to\s+pay)\b",
    )
)

# Payment content inside a concrete computer action (clicks, typing, URLs).
_ACTION_CONTENT_RE = re.compile(
    r"(?i)(?:\b(?:"
    r"checkout|check\s+out|buy\s+now|pay\s+now|purchase|place\s+(?:the\s+|an?\s+|my\s+)?order|"
    r"order\s+now|make\s+(?:a\s+)?payment|complete\s+(?:the\s+)?(?:payment|purchase|order)|"
    r"submit\s+(?:the\s+)?(?:order|payment|purchase)|confirm\s+(?:the\s+)?(?:order|payment|purchase)|"
    r"proceed\s+to\s+(?:pay|payment|checkout)|payment\s+gateway|pay\s+(?:the\s+|my\s+|a\s+|an\s+|this\s+)?"
    r"(?:bill|invoice|amount|fees?|rent|emi|order|using|via|with|through|by|now)|"
    r"send\s+(?:money|cash|crypto|funds|payment)|"
    r"upi(?:\s*(?:id|pin|payment|transfer))?|gpay|google\s+pay|phonepe|paytm|bhim|"
    r"credit\s+card|debit\s+card|card\s+number|\bcvv\b|\bcvc\b|bank\s+transfer|wire\s+transfer|"
    r"\bneft\b|\bimps\b|\brtgs\b|net\s*banking|wallet\s+transfer|wallet\s+address|"
    r"bitcoin|ethereum|\busdt\b|binance|metamask|seed\s+phrase|"
    r"subscribe|subscription|upgrade\s+(?:plan|to\s+premium)|activate\s+(?:plan|subscription|premium)|"
    r"start\s+free\s+trial|free\s+trial|recharge|top[-\s]?up|add\s+(?:money|funds)\s+to|"
    r"load\s+wallet|donate|paypal|stripe\s+checkout|razorpay|ccavenue|\bpayu\b|instamojo"
    r")\b)"
)

# Clickable labels that mean "confirm a transaction".
_PAYMENT_BUTTON_RE = re.compile(
    r"(?i)^\s*(?:pay|buy|order|renew|subscribe|checkout|check out|donate|transfer|"
    r"confirm|submit|place order|buy now|pay now|renew now|order now|send money)\s*$"
)

_PAYMENT_URL_RE = re.compile(
    r"(?i)(?:^(?:upi|gpay|phonepe|paytmmp|bhim|amazonpay|slicepay)://|"
    r"(?:checkout\.stripe\.com|buy\.stripe\.com|razorpay\.com|payu\.in|ccavenue\.com|"
    r"instamojo\.com|paypal\.com/(?:checkout|pay)|paytm\.com/(?:payment|pay)|"
    r"phonepe\.com/(?:pay|payment)|onlinesbi\.sbi|netbanking\.|hdfcbank\.com/netbanking)|"
    r"/(?:checkout|payment|pay-now|paynow|proceed-to-pay|billing/confirm|order/confirm)(?:[/?#]|$))"
)

_INPUT_ACTION_TYPES = {
    ActionType.UI_CLICK,
    ActionType.CLICK,
    ActionType.TYPE_TEXT,
    ActionType.PRESS_KEYS,
    ActionType.BROWSER_CLICK,
    ActionType.BROWSER_FILL,
    ActionType.BROWSER_NAVIGATE,
    ActionType.BROWSER_SEARCH,
    ActionType.OPEN_URL,
    ActionType.WHATSAPP_SEND,
    ActionType.EMAIL_SEND,
    ActionType.WHATSAPP_FIND,
}

_CLICK_ACTION_TYPES = {ActionType.UI_CLICK, ActionType.BROWSER_CLICK}
_URL_ACTION_TYPES = {ActionType.OPEN_URL, ActionType.BROWSER_NAVIGATE}


@dataclass(frozen=True)
class PaymentDecision:
    blocked: bool
    categories: tuple[str, ...] = ()
    reason: str = ""
    message: str = ""


def _keyword_hit(text_lower: str) -> list[str]:
    hits: list[str] = []
    for category, words in PAYMENT_KEYWORDS.items():
        if any(word in text_lower for word in words):
            hits.append(category)
    return hits


def _strong_intent(text: str) -> bool:
    return any(pattern.search(text) for pattern in _STRONG_INTENT_PATTERNS)


def _flatten_text(value: object) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


class PaymentBlocker:
    """Local, always-on payment policy. There is no enable/disable switch."""

    ALWAYS_ENABLED = True

    @property
    def enabled(self) -> bool:
        # Kept as a read-only property so callers can show status. It is
        # hard-wired to True and ignores every setting.
        return True

    # ---- task / text level ------------------------------------------------
    def check_intent(self, text: str) -> PaymentDecision:
        """Check a natural-language instruction for a payment workflow."""
        text = text or ""
        if not _strong_intent(text):
            return PaymentDecision(blocked=False)
        categories = tuple(_keyword_hit(text.lower())) or ("transaction",)
        return PaymentDecision(
            blocked=True,
            categories=categories,
            reason="The instruction asks for a payment or financial transaction.",
            message=PAYMENT_BLOCK_MESSAGE,
        )

    # ---- action level -----------------------------------------------------
    def check_action(self, action: Action, context_text: str = "") -> PaymentDecision:
        """Check one concrete action before execution."""
        if action.type == ActionType.SUBMIT_PAYMENT:
            return self._blocked(("transaction",), "Payment submission actions are permanently blocked.")

        if action.type in _CLICK_ACTION_TYPES:
            label = " ".join(
                str(action.params.get(key, "")) for key in ("name", "text", "selector", "automation_id")
            ).strip() or action.target
            if _PAYMENT_BUTTON_RE.match(label or "") or _PAYMENT_BUTTON_RE.match(action.target or ""):
                return self._blocked(("online_purchase",), "The click target confirms a payment or purchase.")
            if _ACTION_CONTENT_RE.search(label or "") and not _looks_like_navigation(label):
                return self._blocked(("online_purchase",), "The click target is part of a payment or purchase flow.")

        if action.type in _URL_ACTION_TYPES:
            url = str(action.params.get("url", "")) or action.target
            if _PAYMENT_URL_RE.search(url):
                return self._blocked(("online_purchase",), "The URL is a payment or checkout page.")
            if _strong_intent(url):
                return self._blocked(("transaction",), "The URL opens a payment workflow.")

        if action.type in _INPUT_ACTION_TYPES:
            haystack = " ".join(
                part for part in (action.target, _flatten_text(action.params)) if part
            )
            if action.type in (ActionType.CLICK, ActionType.PRESS_KEYS):
                haystack = ""
            if action.type in (ActionType.BROWSER_SEARCH,):
                # Search queries are research unless they clearly ask to execute a payment.
                decision = self._from_intent(haystack)
                if decision.blocked:
                    return decision
            elif haystack:
                if _ACTION_CONTENT_RE.search(haystack) and not (
                    action.type in _URL_ACTION_TYPES and _looks_like_navigation(haystack)
                ):
                    cats = tuple(_keyword_hit(haystack.lower())) or ("transaction",)
                    return self._blocked(cats, "The action enters or submits payment information.")

        if context_text:
            decision = self._from_intent(context_text)
            if decision.blocked:
                return decision

        return PaymentDecision(blocked=False)

    # ---- helpers ----------------------------------------------------------
    def _from_intent(self, text: str) -> PaymentDecision:
        if _strong_intent(text) or _PAYMENT_URL_RE.search(text):
            cats = tuple(_keyword_hit(text.lower())) or ("transaction",)
            return self._blocked(cats, "The text describes a payment or financial transaction.")
        return PaymentDecision(blocked=False)

    def _blocked(self, categories: tuple[str, ...], reason: str) -> PaymentDecision:
        return PaymentDecision(blocked=True, categories=categories, reason=reason, message=PAYMENT_BLOCK_MESSAGE)

    @staticmethod
    def safe_record(action: Action, decision: PaymentDecision) -> dict[str, str]:
        """Metadata safe to store for a blocked attempt (no payment details)."""
        return {
            "action_type": action.type.value,
            "categories": ",".join(decision.categories),
            "reason": decision.reason,
            "message": decision.message,
        }


def _looks_like_navigation(text: str) -> bool:
    """True for plain page URLs with no checkout path."""
    lowered = (text or "").strip().lower()
    return lowered.startswith(("http://", "https://", "www.")) and not _PAYMENT_URL_RE.search(lowered)


# Shared instance. Import this everywhere.
PAYMENT_BLOCKER = PaymentBlocker()
