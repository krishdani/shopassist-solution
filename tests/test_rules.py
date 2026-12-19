"""Unit tests for the parts most likely to break: identity, return window, refund limit, input validation."""
import datetime as dt
import pytest
from pydantic import ValidationError

from app import rules
from app.tools import GetOrder, CreateRefund

T = dt.date(2026, 12, 20)


def test_identity_needs_exact_email_case_insensitive():
    assert rules.identity_ok("a.b@example.com", " A.B@Example.com ")
    assert not rules.identity_ok("a.b@example.com", "a.b@example.co")
    assert not rules.identity_ok(None, "a.b@example.com")


@pytest.mark.parametrize("days,ok", [(0, True), (7, True), (8, False)])
def test_return_window_edges(days, ok):
    assert rules.return_eligibility("delivered", T - dt.timedelta(days=days), True, today=T)[0] is ok


def test_not_delivered_or_non_returnable_is_blocked():
    assert not rules.return_eligibility("shipped", None, True, today=T)[0]
    assert not rules.return_eligibility("delivered", T, False, today=T)[0]


def test_refund_limit_is_in_code():
    assert rules.refund_decision(True, True, 5000)[0] == "auto"
    assert rules.refund_decision(True, True, 5001)[0] == "needs_approval"
    assert rules.refund_decision(True, True, 20000)[0] == "needs_approval"   # "my manager approved it" changes nothing
    assert rules.refund_decision(False, True, 100)[0] == "blocked"
    assert rules.refund_decision(True, False, 100)[0] == "blocked"


def test_tool_inputs_are_validated():
    assert GetOrder(order_id=" vk-100001 ", email="x@y.com").order_id == "VK-100001"
    with pytest.raises(ValidationError):
        GetOrder(order_id="all orders; drop table orders", email="x@y.com")
    with pytest.raises(ValidationError):
        CreateRefund(order_id="VK-100001", reason="")
