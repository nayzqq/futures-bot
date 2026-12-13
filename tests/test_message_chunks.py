import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bot


def test_market_scan_request_accepts_button_and_plain_text():
    assert bot._is_market_scan_request("GO!!")
    assert bot._is_market_scan_request("go")
    assert bot._is_market_scan_request(" Go!! ")
    assert not bot._is_market_scan_request("GO HOME")
    assert not bot._is_market_scan_request(None)


def test_market_scan_sends_coin_logo_when_available(monkeypatch):
    async def run():
        report = {
            "scanned": 1,
            "candidates": [{
                "coin": "BTC",
                "direction": "up",
                "score": 50,
                "confirmed": False,
                "price": 100.0,
                "exchange": "bybit",
                "changes": {},
                "horizon": None,
                "volume": None,
                "oi_usd": None,
                "spread_pct": None,
                "funding_rate": None,
                "signal_up": 0,
                "signal_down": 0,
                "image_url": "https://assets.coingecko.com/coins/images/1/large/bitcoin.png",
            }],
        }
        monkeypatch.setattr(bot.scanner, "scan_market", lambda: report)
        monkeypatch.setattr(bot.scanner, "format_report", lambda _: "report")
        send_photo = AsyncMock()
        monkeypatch.setattr(bot.bot, "send_photo", send_photo)
        status = SimpleNamespace(
            edit_text=AsyncMock(),
            delete=AsyncMock(),
        )
        message = SimpleNamespace(
            chat=SimpleNamespace(id=42),
            answer=AsyncMock(return_value=status),
        )

        await bot.cmd_market_scan(message)

        send_photo.assert_awaited_once()
        assert send_photo.await_args.kwargs["photo"] == report["candidates"][0]["image_url"]
        status.delete.assert_awaited_once()
        status.edit_text.assert_not_awaited()

    asyncio.run(run())


def test_split_message_keeps_long_report_under_telegram_limit():
    text = "\n".join(f"<b>COIN{i}</b>: 1 сигнал" for i in range(500))

    chunks = bot._split_message(text)

    assert len(chunks) > 1
    assert all(len(chunk) <= bot.TELEGRAM_MESSAGE_LIMIT for chunk in chunks)
    assert "\n".join(chunks) == text


def test_split_message_splits_single_oversized_line():
    text = "x" * (bot.TELEGRAM_MESSAGE_LIMIT + 25)

    chunks = bot._split_message(text)

    assert "".join(chunks) == text
    assert all(len(chunk) <= bot.TELEGRAM_MESSAGE_LIMIT for chunk in chunks)
