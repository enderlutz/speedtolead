"""Fence heights the estimator prices (Alan, 2026-12-19): 4, 5, 6, 6.5, 7,
8 and 10 ft. A 4 ft fence used to be priced as 6 ft."""
import pytest

from services.estimator import calculate_fence_staining, parse_fence_height


@pytest.mark.parametrize("answer, feet", [
    ("4ft", 4.0), ("4 feet", 4.0), ("5ft", 5.0), ("6ft standard", 6.0),
    ("6.5ft standard with rot board", 6.5), ("6.5ft (Standard with rot board)", 6.5),
    ("7ft", 7.0), ("8ft", 8.0), ("10ft", 10.0), ("10 feet", 10.0),
    ("", 6.0), ("Not sure", 6.0), ("Didn't answer", 6.0),
])
def test_parse_fence_height(answer, feet):
    assert parse_fence_height(answer) == feet


def test_four_foot_fence_prices_on_four_foot_sqft():
    *_, meta = calculate_fence_staining({"linear_feet": 750, "fence_height": "4ft", "fence_age": "1-6 years"}, "77433")
    assert meta["sqft"] == 3000 and meta["height"] == 4.0
