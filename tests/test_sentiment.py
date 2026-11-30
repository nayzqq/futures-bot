import sentiment


def test_clear_bullish():
    assert sentiment.classify("Bitcoin surges to new all-time high") == "up"


def test_clear_bearish():
    assert sentiment.classify("Ethereum crashes as exchange hacked") == "down"


def test_positive_pct_move_counts_as_up():
    assert sentiment.classify("BTC gains 12% in one day") == "up"


def test_negative_pct_move_counts_as_down():
    assert sentiment.classify("Solana falls by 8% after outage") == "down"


def test_strong_word_beats_weak_opposite():
    # "crash" (сильный) должен перевесить "growth" (слабый)
    assert sentiment.classify("growth outlook but price crash") == "down"


def test_russian_bullish():
    assert sentiment.classify("Биткоин вырос и обновляет максимум") == "up"


def test_russian_bearish():
    assert sentiment.classify("Солана падает, оттоки и паника") == "down"


def test_empty_is_neutral():
    assert sentiment.classify("") == "neutral"


def test_neutral_text_is_balanced():
    assert sentiment.classify("Bitcoin update today") == "neutral"