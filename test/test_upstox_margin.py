"""Upstox margin: a basket costs what is blocked after the hedge benefit.

Upstox answers with two totals. ``required_margin`` adds the legs up as if each
stood alone; ``final_margin`` is what it blocks in the account. OpenAlgo's
margin answer includes the hedge benefit (docs/api/account-services/margin.md),
as the Zerodha and Arrow plugins report it. Reading the first one overstated a
20-leg NIFTY basket by 21 lakh rupees on 1 January 2027.
"""

import pytest

from broker.upstox.mapping.margin_data import parse_margin_response


def answer(**totals):
    """A reply in Upstox's own shape, for one sold NIFTY put (1 January 2027)."""
    leg = {
        "span_margin": 132918.5,
        "exposure_margin": 32886.82,
        "equity_margin": 0.0,
        "net_buy_premium": 0.0,
        "additional_margin": 0.0,
        "total_margin": 165805.32,
        "tender_margin": 0.0,
    }
    return {"status": "success", "data": {"margins": [leg], **totals}}


def test_the_total_is_the_margin_after_the_hedge_benefit():
    reply = parse_margin_response(answer(required_margin=9468490.1, final_margin=7352143.4))

    assert reply["status"] == "success"
    assert reply["data"]["total_margin_required"] == 7352143.4
    assert reply["data"]["margin_benefit"] == pytest.approx(2116346.7)
    assert reply["data"]["span_margin"] == 132918.5
    assert reply["data"]["exposure_margin"] == 32886.82


def test_a_basket_that_needs_no_margin_is_zero_not_the_sum_of_its_legs():
    reply = parse_margin_response(answer(required_margin=5000.0, final_margin=0))
    assert reply["data"]["total_margin_required"] == 0


def test_without_a_final_margin_the_higher_total_stands():
    reply = parse_margin_response(answer(required_margin=165805.3))
    assert reply["data"]["total_margin_required"] == 165805.3


@pytest.mark.parametrize("data", [{}, {"margins": []}, None])
def test_an_answer_with_no_total_is_an_error_never_a_zero(data):
    """A zero would let an order through as if it needed no margin."""
    reply = parse_margin_response({"status": "success", "data": data})
    assert reply["status"] == "error"
    assert "margin" in reply["message"].lower()
