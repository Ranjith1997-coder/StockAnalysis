"""ContractRoller: the chain follows the exchange's nearest unexpired expiry."""
from __future__ import annotations

from datetime import date, datetime
from unittest.mock import MagicMock

from common.Stock import Stock
from common.token_registry import TokenInfo, TokenType, TokenRegistry
from services.market_data.contract_roller import ContractRoller
from services.market_data.instruments import InstrumentMaster


class _FakeKite:
    def __init__(self, rows):
        self.rows = rows

    def instruments(self):
        return self.rows


def _rows(today: date, nxt: date):
    rows = []
    token = 1
    for expiry in (today, nxt):
        for strike in (24000.0, 24050.0):
            for side in ("CE", "PE"):
                rows.append({
                    "instrument_token": token, "segment": "NFO-OPT",
                    "name": "NIFTY", "expiry": expiry, "strike": strike,
                    "instrument_type": side, "tradingsymbol": f"N{token}{side}",
                })
                token += 1
    return rows


def _setup(today=date(2026, 12, 15), nxt=date(2026, 12, 22)):
    stock = Stock("Nifty 50", "NIFTY", is_index=True)
    stock._tick_store._zerodha_data["last_price"] = 24500.0
    stock._tick_store.set_options_expiry("2026-12-14")
    stock._tick_store.update_option_tick(24000.0, "CE", {"last_price": 100.0})

    registry = TokenRegistry()
    registry.register(TokenInfo(
        token=101, token_type=TokenType.OPTION, parent_symbol="NIFTY",
        tradingsymbol="OLD", strike=24000.0, option_type="CE",
        expiry="2026-12-14",
    ))
    manager = MagicMock()
    master = InstrumentMaster(_FakeKite(_rows(today, nxt)), ttl_seconds=0)
    redis = MagicMock()
    roller = ContractRoller(
        manager, registry, master, redis,
        stock_by_symbol={"NIFTY": stock},
        now_fn=lambda: datetime(2026, 12, 15, 8, 50),
        is_trading_day_fn=lambda day: True,
        poll_s=3600,
    )
    return roller, manager, registry, redis, stock


def test_preopen_roll_moves_to_nearest_unexpired_expiry():
    roller, manager, registry, redis, stock = _setup()
    assert roller.tick_once(datetime(2026, 12, 15, 8, 50)) == ["NIFTY"]

    tokens = registry.get_tokens_by_type("NIFTY", TokenType.OPTION)
    assert tokens == {1, 2, 3, 4}           # today's contracts only
    assert stock._tick_store.options_aggregate["expiry"] == "2026-12-15"
    assert stock._tick_store.options_live == {}   # old chain cleared
    manager.unsubscribe.assert_called_once_with([101], ws_name="options")
    manager.subscribe_options_for_symbol.assert_called_once_with("NIFTY", 24500.0)
    mapping = redis.hset.call_args.kwargs["mapping"]
    assert mapping["chain_expiry_NIFTY"] == "2026-12-15"
    assert mapping["contract_rolls"] == "1"


def test_roll_is_idempotent_when_chain_already_current():
    roller, manager, registry, _, stock = _setup()
    stock._tick_store.set_options_expiry("2026-12-15")
    manager.reset_mock()
    assert roller.tick_once(datetime(2026, 12, 15, 8, 50)) == []
    manager.unsubscribe.assert_not_called()


def test_mid_session_repairs_only_an_expired_chain():
    roller, manager, _, _, stock = _setup()
    assert roller.tick_once(datetime(2026, 12, 15, 10, 0)) == ["NIFTY"]

    roller2, manager2, _, _, stock2 = _setup()
    stock2._tick_store.set_options_expiry("2026-12-15")
    assert roller2.tick_once(datetime(2026, 12, 15, 10, 0)) == []
    manager2.unsubscribe.assert_not_called()


def test_no_roll_overnight():
    roller, manager, _, _, _ = _setup()
    assert roller.tick_once(datetime(2026, 12, 15, 0, 30)) == []
    manager.unsubscribe.assert_not_called()


def test_after_close_rolls_to_the_next_expiry():
    roller, _, registry, _, stock = _setup()
    assert roller.tick_once(datetime(2026, 12, 15, 15, 40)) == ["NIFTY"]
    assert stock._tick_store.options_aggregate["expiry"] == "2026-12-22"
    tokens = registry.get_tokens_by_type("NIFTY", TokenType.OPTION)
    assert tokens == {5, 6, 7, 8}


def test_subscription_waits_for_a_spot_then_retries():
    roller, manager, _, _, stock = _setup()
    stock._tick_store._zerodha_data.pop("last_price", None)
    assert roller.tick_once(datetime(2026, 12, 15, 8, 50)) == ["NIFTY"]
    manager.subscribe_options_for_symbol.assert_not_called()

    stock._tick_store._zerodha_data["last_price"] = 24510.0
    assert roller.tick_once(datetime(2026, 12, 15, 8, 51)) == []
    manager.subscribe_options_for_symbol.assert_called_once_with("NIFTY", 24510.0)


def test_no_instrument_refresh_during_session():
    from datetime import datetime

    from common.Stock import Stock
    from common.token_registry import TokenRegistry
    from services.market_data.contract_roller import ContractRoller
    from services.market_data.instruments import InstrumentMaster

    class _CountingKite:
        def __init__(self, rows):
            self.rows = rows
            self.calls = 0

        def instruments(self):
            self.calls += 1
            return self.rows

    today, nxt = date(2026, 12, 15), date(2026, 12, 22)
    kite = _CountingKite(_rows(today, nxt))
    master = InstrumentMaster(kite, ttl_seconds=0)   # every refresh would hit the network
    master.refresh()
    assert kite.calls == 1
    stock = Stock("Nifty 50", "NIFTY", is_index=True)
    stock._tick_store.set_options_expiry("2026-12-15")
    roller = ContractRoller(
        MagicMock(), TokenRegistry(), master, MagicMock(),
        stock_by_symbol={"NIFTY": stock},
        now_fn=lambda: datetime(2026, 12, 15, 10, 0),
        is_trading_day_fn=lambda day: True, poll_s=3600,
    )
    roller.tick_once(datetime(2026, 12, 15, 10, 0))   # mid-session: no refresh
    assert kite.calls == 1
    roller.tick_once(datetime(2026, 12, 15, 8, 40))   # pre-open: refresh allowed
    assert kite.calls == 2
