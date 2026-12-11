import os
from dotenv import load_dotenv

load_dotenv()

DATA_DIR = os.getenv("DATA_DIR") or ("/data" if os.name == "posix" and os.path.isdir("/data") else "")


def _int(name: str, default: int) -> int:
    # пустая строка (например, незаданная переменная в GitHub Actions) = "не задано"
    value = os.getenv(name)
    return int(value) if value else default


def _float(name: str, default: float) -> float:
    value = os.getenv(name)
    return float(value) if value else default


TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
# Optional local HTTP/SOCKS5 proxy for Telegram Bot API only.  Market/news
# collectors continue to use the normal network path.
TELEGRAM_PROXY = os.getenv("TELEGRAM_PROXY", "").strip()

REDDIT_CLIENT_ID = os.getenv("REDDIT_CLIENT_ID", "")
REDDIT_CLIENT_SECRET = os.getenv("REDDIT_CLIENT_SECRET", "")
REDDIT_USER_AGENT = os.getenv("REDDIT_USER_AGENT") or "futures-sentiment-bot"

ALERT_WINDOW_MINUTES = _int("ALERT_WINDOW_MINUTES", 20)
ALERT_COOLDOWN_MINUTES = _int("ALERT_COOLDOWN_MINUTES", 60)
COLLECT_INTERVAL_SECONDS = _int("COLLECT_INTERVAL_SECONDS", 300)

# --- Сетевые ретраи для коллекторов ---
# Сколько раз повторять сетевой запрос и с какой паузой (сек), если биржа
# или источник отдал ошибку/таймаут. Убирает шум в логах от разовых сбоев.
HTTP_RETRIES = _int("HTTP_RETRIES", 3)
HTTP_RETRY_BACKOFF_SECONDS = _int("HTTP_RETRY_BACKOFF_SECONDS", 2)

# --- Логирование ---
# Путь к файлу лога. Если пусто - пишем только в консоль.
LOG_FILE = os.getenv("LOG_FILE", os.path.join(DATA_DIR, "logs/futures-bot.log"))
# Час (по Москве) ежедневного отчёта по работе бота (Фаза 7).
DAILY_REPORT_HOUR = _int("DAILY_REPORT_HOUR", 9)

# Reddit по умолчанию выключен (self-service API сейчас недоступен, см. README).
# Если у тебя когда-нибудь появится одобренный доступ - включи флагом в .env.
ENABLE_REDDIT = os.getenv("ENABLE_REDDIT", "false").lower() == "true"

# --- Пороги подтверждения по категориям сигналов ---
# Алерт срабатывает, только если минимум 2 РАЗНЫЕ категории (market/news/social)
# сошлись в одном направлении - это резко снижает число ложных срабатываний
# по сравнению с одним источником.
CATEGORY_THRESHOLDS = {
    "market": {
        "min_signals": _int("MARKET_MIN_SIGNALS", 1),
        "ratio": _float("MARKET_RATIO_THRESHOLD", 0.6),
    },
    "news": {
        "min_signals": _int("NEWS_MIN_SIGNALS", 5),
        "ratio": _float("NEWS_RATIO_THRESHOLD", 0.65),
    },
    "social": {
        "min_signals": _int("SOCIAL_MIN_SIGNALS", 5),
        "ratio": _float("SOCIAL_RATIO_THRESHOLD", 0.65),
    },
    "liq": {
        "min_signals": _int("LIQ_MIN_SIGNALS", 1),
        "ratio": _float("LIQ_RATIO_THRESHOLD", 0.6),
    },
}

# --- Сила сигнала (0-100) в тексте алерта ---
# Вес каждой совпавшей категории и вклад объёма новостей в оценку.
SIGNAL_STRENGTH_CATEGORY_WEIGHT = _float("SIGNAL_STRENGTH_CATEGORY_WEIGHT", 30.0)
SIGNAL_STRENGTH_VOLUME_WEIGHT = _float("SIGNAL_STRENGTH_VOLUME_WEIGHT", 10.0)

# --- Ликвидации (категория "liq") ---
# Минимальный объём одной крупной ликвидации (USDT), чтобы считать её значимой
LIQ_MIN_SIZE_USD = _float("LIQ_MIN_SIZE_USD", 100000)
# Окно ликвидаций, которое тянем с биржи за раз (минут свежих)
LIQ_FETCH_MINUTES = _int("LIQ_FETCH_MINUTES", 60)

# --- Пороги для рыночных метрик (биржевые данные) ---
# На сколько % должна измениться цена/OI внутри ALERT_WINDOW_MINUTES,
# чтобы это считалось "резким" движением
MARKET_PRICE_SPIKE_PCT = _float("MARKET_PRICE_SPIKE_PCT", 2.5)
MARKET_OI_SPIKE_PCT = _float("MARKET_OI_SPIKE_PCT", 5.0)
# Абсолютное значение funding rate (в %), которое уже считается экстремальным
MARKET_FUNDING_EXTREME_PCT = _float("MARKET_FUNDING_EXTREME_PCT", 0.05)

# --- Фильтры качества сигналов (Фаза 3) ---
# Главный источник ложных алертов - "пустышки": монеты со смехотворным
# объёмом, которые невозможно продать, или без открытого интереса.
# Каждый фильтр можно отключить порогом 0 в .env (тогда он не режет).
# Минимальный 24ч-объём сделок (USDT) по монете, чтобы сигнал не был шумом.
QUALITY_MIN_VOLUME_USD = _float("QUALITY_MIN_VOLUME_USD", 500000)
# Минимальный open interest в USD (у MEXC holdVol в контрактах * price).
QUALITY_MIN_OI_USD = _float("QUALITY_MIN_OI_USD", 100000)
# Порог спреда, выше которого сигнал помечается как низколиквидный (в %).
QUALITY_MAX_SPREAD_PCT = _float("QUALITY_MAX_SPREAD_PCT", 0.5)
# Возраст листинга в часах: монеты моложе считаются "свежими" и получают
# предупреждение о низкой ликвидности/большом спреде в алерте.
QUALITY_FRESH_LISTING_HOURS = _float("QUALITY_FRESH_LISTING_HOURS", 48)
# Тренд-фильтр: если цена ушла против сигнала за последние N часов больше,
# чем на этот %, сигнал помечается как "против тренда" (не отменяется).
QUALITY_TREND_WINDOW_HOURS = _float("QUALITY_TREND_WINDOW_HOURS", 4)
QUALITY_TREND_MAX_COUNTER_PCT = _float("QUALITY_TREND_MAX_COUNTER_PCT", 8.0)
# Скачок-защита: если между моментом сигнала и моментом алерта цена уже ушла
# больше, чем на этот % от price_at_signal, алерт помечается "опоздал".
QUALITY_MAX_LAG_PCT = _float("QUALITY_MAX_LAG_PCT", 2.0)
QUALITY_LOW_VOLUME_USD = _float("QUALITY_LOW_VOLUME_USD", 2_000_000)
QUALITY_UNKNOWN_POLICY = os.getenv("QUALITY_UNKNOWN_POLICY", "warn")
# Включает проверки качества (весь блок). Если False - всё пропускается,
# история копится в alert_log как rejected/фильтры не применяются.
QUALITY_ENABLED = os.getenv("QUALITY_ENABLED", "true").lower() == "true"

DB_PATH = os.getenv("DB_PATH") or os.path.join(DATA_DIR, "futures_bot.db")

# Источники новостей (RSS). Можно свободно добавлять/убирать.
RSS_FEEDS = [
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
    "https://decrypt.co/feed",
    "https://cryptoslate.com/feed/",
    "https://blockworks.co/feed",
    "https://www.theblock.co/rss.xml",
]

# Сколько монет (по капитализации) берём из CoinGecko. Больше монет - шире
# покрытие новостей и больше шансов поймать движение, но ≠ больше алертов:
# алерт всё равно требует подтверждения из другой категории.
TOP_COINS_COUNT = _int("TOP_COINS_COUNT", 10)

# Тикеры, которые не дают полезных фьючерсных сигналов и не имеют контрактов
# USDT-perp на биржах: стейблкоины, обёрнутые токены, индексные. Их исключаем
# из трекинга, чтобы не долбить биржи бесполезными запросами каждый цикл.
EXCLUDE_TICKERS = {t.upper() for t in (
    "USDT", "USDC", "DAI", "TUSD", "FDUSD", "BUSD", "USDE", "PYUSD",
    "WBTC", "WETH", "STETH", "WSTETH", "SOLVBTC", "FIGR_HELOC", "FIGR",
)}

# --- Хранение истории для бэктеста ---
# Сколько дней держать сигналы и снапшоты цен, чтобы backtest мог оценивать
# прогнозы на горизонтах 15м/1ч/4ч/24ч. Агрессивная чистка уничтожает
# историю, на которой строится измерение точности прогнозов.
HISTORY_RETENTION_DAYS = _int("HISTORY_RETENTION_DAYS", 90)

# --- Риск-менеджмент для команды /position (расчёт размера позиции) ---
POSITION_DEFAULT_AMOUNT_USD = _float("POSITION_DEFAULT_AMOUNT_USD", 500)
POSITION_DEFAULT_RISK_PCT = _float("POSITION_DEFAULT_RISK_PCT", 1.0)
POSITION_STOP_PCT = _float("POSITION_STOP_PCT", 1.5)
POSITION_TAKE_PCT = _float("POSITION_TAKE_PCT", 4.5)
POSITION_MIN_NOTIONAL_USD = _float("POSITION_MIN_NOTIONAL_USD", 5.0)

# --- Бумажный счёт (Фаза 2: paper trading) ---
# Включает бумажный счёт в цикле сбора (открытие/закрытие позиций по алертам).
PAPER_ENABLED = os.getenv("PAPER_ENABLED", "true").lower() == "true"
# Виртуальный депозит: ровно тот бюджет, что у пользователя (~$10).
# Никакой реальной торговли: счёт просто проверяет, заработала бы
# стратегия на выставленных сигналах.
PAPER_INITIAL_BALANCE_USD = _float("PAPER_INITIAL_BALANCE_USD", 10.0)
# Доля депозита на одну позицию. С $10 и плечом 3 маржа 5% ($0.50) дала бы
# номинал $1.50 - ниже минимального контракта $5, и ни одна сделка не
# открылась. Рабочий дефолт: 20% ($2 маржи) -> номинал $6 (>= $5).
PAPER_POSITION_FRACTION = _float("PAPER_POSITION_FRACTION", 0.2)
# Плечо для бумажных сделок: номинал = маржа × leverage.
PAPER_LEVERAGE = min(_float("PAPER_LEVERAGE", 3.0), 5.0)
# Стоп-лосс в % от входа (в минус).
PAPER_STOP_PCT = _float("PAPER_STOP_PCT", 1.0)
# Тейк-профит в % от входа (в плюс).
PAPER_TAKE_PCT = _float("PAPER_TAKE_PCT", 2.0)
# Комиссия тейкера, в % на каждую сторону.
PAPER_FEE_RATE = _float("PAPER_FEE_RATE", 0.06)
# Таймаут позиции: если ни стоп ни тейк не сработали - закрываем по рынку.
PAPER_TIMEOUT_HOURS = _float("PAPER_TIMEOUT_HOURS", 24.0)
# Окно свежести алерта для открытия позиции (минут): более старый сигнал уже
# отыгран, входить по нему нечестно. Также используется как запас, если
# свежая цена на вход ещё не пришла.
PAPER_MAX_ALERT_AGE_MINUTES = _int("PAPER_MAX_ALERT_AGE_MINUTES", 20)
# Минимальный номинал контракта на бирже (Bybit ~$5, MEXC ~$5).
PAPER_MIN_NOTIONAL_USD = _float("PAPER_MIN_NOTIONAL_USD", 5.0)
# Максимум одновременно открытых позиций.
PAPER_MAX_OPEN_POSITIONS = _int("PAPER_MAX_OPEN_POSITIONS", 10)

# --- Журнал сделок и статистика точности ---
# id_start/-id_alert (см. bot.py) - в каком формате хранить ссылку на алерт
TRADE_WINDOW_HOURS = _int("TRADE_WINDOW_HOURS", 168)  # 7 дней для /stats

# --- Инфраструктура ---
DAILY_REPORT_HOUR = _int("DAILY_REPORT_HOUR", 9)
HEARTBEAT_FAILURE_CYCLES = _int("HEARTBEAT_FAILURE_CYCLES", 3)
HEALTHCHECK_MAX_AGE_SECONDS = _int("HEALTHCHECK_MAX_AGE_SECONDS", max(900, COLLECT_INTERVAL_SECONDS * 3))
BACKUP_DIR = os.getenv("BACKUP_DIR", "")
BACKUP_RETENTION = _int("BACKUP_RETENTION", 14)
ENABLE_LEGACY_OKX_LIQ = os.getenv("ENABLE_LEGACY_OKX_LIQ", "false").lower() == "true"

# Сабреддиты для мониторинга
SUBREDDITS = ["CryptoCurrency", "CryptoMarkets", "Bitcoin", "ethtrader"]

# Тикер -> варианты упоминания в тексте (для поиска по заголовкам)
COIN_ALIASES = {
    "BTC": ["btc", "bitcoin", "биткоин", "биткойн"],
    "ETH": ["eth", "ethereum", "эфириум", "эфир"],
    "BNB": ["bnb", "binance coin"],
    "SOL": ["sol", "solana", "солана"],
    "XRP": ["xrp", "ripple"],
    "ADA": ["ada", "cardano", "кардано"],
    "DOGE": ["doge", "dogecoin", "доджкоин"],
    "TON": ["ton", "toncoin"],
    "TRX": ["trx", "tron"],
    "AVAX": ["avax", "avalanche"],
}
