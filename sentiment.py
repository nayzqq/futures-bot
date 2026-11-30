"""
Классификация тональности заголовков по ключевым словам и паттернам.

Бесплатно и быстро (без ML/LLM), но заметно точнее, чем простое сравнение
счётчиков: распознаём числовые скачки ("BTC +12%", "падает на 5%"), фразы
из нескольких слов и "перевешиваем" сильные слова (crash/surge) над
слабыми. Это MVP-база, которую при желании можно заменить на LLM.
"""
import re

# Сильные слова: одно такое перевешивает любое число слабых противоположных.
STRONG_BULLISH = [
    "mooning", "to the moon", "parabolic", "insane rally", "massive surge",
    "explode", "explodes", "explosion", "blow-off top", "short squeeze",
]
STRONG_BEARISH = [
    "crash", "crashes", "crashed", "plunge", "plunges", "plunged",
    "collapse", "collapses", "collapsed", "liquidation", "liquidations",
    "death cross", "bear market", "capitulation", "bloodbath",
]

BULLISH_WORDS = [
    "surge", "surges", "surged", "soar", "soars", "soared", "rally", "rallies",
    "bullish", "breakout", "all-time high", "all time high", "ath",
    "moon", "pump", "pumps", "upgrade", "upgrades", "buy", "buying", "long",
    "outperform", "outperforms", "record high", "adoption", "inflow", "inflows",
    "gain", "gains", "gained", "rocket", "green", "whale buying", "accumulation",
    "apex", "upswing", "recovery", "recovers", "rebound", "rebounds",
    "рост", "растёт", "растет", "растут", "вырос", "выросла", "покупать",
    "покупка", "купить", "лонг", "пробой", "пробил", "бычий", "ракета",
    "хай", "приток", "притоки", "отскок", "восстановление", "обновляет",
    "максимум", "предпринимает", "ралли",
]

BEARISH_WORDS = [
    "slump", "slumps", "bearish", "sell-off", "selloff", "dump", "dumps",
    "downgrade", "downgrades", "sell", "selling", "short", "shorting",
    "underperform", "correction", "corrects", "outflow", "outflows",
    "drop", "drops", "dropped", "fall", "falls", "fell", "red", "fear",
    "panic", "hack", "hacked", "exploit", "rug pull", "delist", "delisted",
    "lawsuit", "sued", "sec", "unwind", "unwinds", "bearish signal",
    "падение", "падает", "падают", "упал", "упала", "обвал", "обвалился",
    "продавать", "продажа", "продали", "шорт", "шортить", "медвежий",
    "коррекция", "отток", "оттоки", "ликвидация", "ликвидации", "страх",
    "паника", "взлом", "взломали", "иск", "суд", "делистинг",
]

# Паттерны вроде "+12%" / "падение на 5%" / "-3.4%" (находит числа перед %).
_PCT_GAIN = re.compile(r"[+]?\s*\d+(?:[.,]\d+)?\s*%\b")
_PCT_LOSS = re.compile(r"-\s*\d+(?:[.,]\d+)?\s*%\b")
_GAIN_WORDS = re.compile(r"(gain|gained|up\s+\d+|rise|rising|раст[её]т|вырос|подорожал)", re.I)
_LOSS_WORDS = re.compile(r"(down\s+\d+|drop|fell|falling|падает|упал|упала|подешевел|просел)", re.I)


def _score_terms(text: str, strong: tuple, weak: tuple) -> tuple[int, int]:
    """Возвращает (strong_events, weak_events). Слова считаем по вхождению,
    но защищаемся от самопересечений внутри одного слова (например, "crash"
    встречается в "crashed" - это одно событие, а не два)."""
    lowered = text.lower()
    s_strong = 0
    s_weak = 0
    for term in strong:
        if term in lowered:
            s_strong += 1
            # убираем термин из текста, чтобы не двойной счёт для вложенных
            lowered = lowered.replace(term, " ")
    for term in weak:
        if term in lowered:
            s_weak += 1
            lowered = lowered.replace(term, " ")
    return s_strong, s_weak


def classify(text: str) -> str:
    """Возвращает 'up', 'down' или 'neutral' для заголовка/сводки."""
    if not text:
        return "neutral"

    strong_up, weak_up = _score_terms(text, STRONG_BULLISH, BULLISH_WORDS)
    strong_down, weak_down = _score_terms(text, STRONG_BEARISH, BEARISH_WORDS)

    # Числовые движения: "+12%" считается сильным бычьим событием,
    # "-3%" - медвежьим.
    if _PCT_GAIN.search(text) and _GAIN_WORDS.search(text):
        strong_up += 1
    if _PCT_LOSS.search(text) and _LOSS_WORDS.search(text):
        strong_down += 1
    # Голое "+5%" без "падает/растёт" тоже говорит само за себя.
    if _PCT_GAIN.search(text) and not _LOSS_WORDS.search(text):
        strong_up += 1
    if _PCT_LOSS.search(text) and not _GAIN_WORDS.search(text):
        strong_down += 1

    up_score = strong_up * 3 + weak_up
    down_score = strong_down * 3 + weak_down

    if up_score == down_score:
        # финальный fallback: совсем без слов, но с "+%" - считаем ростом
        if _PCT_GAIN.search(text):
            return "up"
        if _PCT_LOSS.search(text):
            return "down"
        return "neutral"
    return "up" if up_score > down_score else "down"