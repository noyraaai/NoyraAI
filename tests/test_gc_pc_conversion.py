import pytest

from app.credit_conversion import calculate_gc_pc_conversion


def test_partial_conversion_charges_fee_separately_from_remaining_gc():
    result = calculate_gc_pc_conversion(100, 20)
    assert result == {
        "requested": 20,
        "fee": 5,
        "gc_debit": 25,
        "pc_credit": 20,
        "gc_remaining": 75,
    }


def test_full_balance_conversion_deducts_fee_from_requested_amount():
    result = calculate_gc_pc_conversion(100, 100)
    assert result == {
        "requested": 100,
        "fee": 5,
        "gc_debit": 100,
        "pc_credit": 95,
        "gc_remaining": 0,
    }


def test_minimum_conversion_is_ten():
    assert calculate_gc_pc_conversion(15, 10)["pc_credit"] == 10
    with pytest.raises(ValueError, match="Minimum conversion"):
        calculate_gc_pc_conversion(100, 9)


def test_partial_conversion_requires_fee_in_addition_to_requested_amount():
    with pytest.raises(ValueError, match="including the 5-credit fee"):
        calculate_gc_pc_conversion(14, 10)


def test_cannot_convert_more_than_available_gc():
    with pytest.raises(ValueError, match="only 9"):
        calculate_gc_pc_conversion(9, 10)


def test_all_in_minimum_conversion_outputs_five_paid_credits():
    result = calculate_gc_pc_conversion(10, 10)
    assert result["pc_credit"] == 5
    assert result["gc_remaining"] == 0
