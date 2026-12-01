from app.tools.policy_limits import check_refund


def decide(**kw):
    base = dict(tier="plus", contract_status="active", amount=40, refunded_this_year=0, category="outage_credit")
    return check_refund(**{**base, **kw})


def test_within_limits_is_allowed():
    d = decide()
    assert d.allowed and d.remaining_annual == 260


def test_per_request_limit_enforced():
    assert decide(amount=151).reason == "exceeds_per_request_limit"


def test_annual_limit_enforced():
    assert decide(amount=100, refunded_this_year=250).reason == "exceeds_annual_limit"


def test_goodwill_cap():
    assert decide(category="goodwill", amount=30).reason == "exceeds_goodwill_cap"


def test_inactive_accounts_blocked():
    assert decide(contract_status="suspended").reason == "account_not_active"


def test_business_limits():
    assert decide(tier="business", amount=500).allowed
    assert not decide(tier="basic", amount=51).allowed
