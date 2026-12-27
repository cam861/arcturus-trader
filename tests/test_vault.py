"""Ensure provisioning and bootstrap resolve the same profile-specific fields."""

from ops.vault import provider_items


def test_paper_uses_existing_provider_items():
    assert provider_items("Arcturus Trader Paper", False) == {
        "ibkr_account": "IBKR",
        "massive_key": "Massive",
    }


def test_live_does_not_read_paper_items():
    live = provider_items("Arcturus Trader Live", True)
    assert set(live.values()) == {"Arcturus Trader Live Providers"}
    assert set(live) == {"ibkr_account", "massive_key"}
