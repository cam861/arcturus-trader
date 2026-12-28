import pytest


def test_contract_mapping_is_unique_and_capped():
    from trader.feed import _contracts

    assert _contracts("") == {}
    for invalid in ("A:1,B:1", "A:1,A:2", "A:3+4", "../:1", "A:0", "SPY"):
        with pytest.raises(ValueError):
            _contracts(invalid)
    lines = [f"S{i}:{i}" for i in range(1, 87)]
    assert len(_contracts(",".join(lines[:85]))) == 85
    with pytest.raises(ValueError):
        _contracts(",".join(lines))
