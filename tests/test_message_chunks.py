import bot


def test_market_scan_request_accepts_button_and_plain_text():
    assert bot._is_market_scan_request("GO!!")
    assert bot._is_market_scan_request("go")
    assert bot._is_market_scan_request(" Go!! ")
    assert not bot._is_market_scan_request("GO HOME")
    assert not bot._is_market_scan_request(None)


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
