"""Offline forecast evaluation using only prices present in SQLite.

Accepted alert decisions are the default population. A decision can precede its
Telegram delivery; this module never describes the population as sent alerts.
Raw signals are an explicitly separate population, with no invented historical
strength or reconstructed multi-category confirmation.
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import math

import db


HORIZONS = {"15m": 15, "1h": 60, "4h": 240, "24h": 1440}


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def _positive(value):
    value = _number(value)
    return value if value is not None and value > 0 else None


def _categories(row, source):
    if source == "signals":
        return [str(row.get("category") or "unknown")]
    try:
        values = json.loads(row.get("categories_json") or "[]")
    except (ValueError, TypeError):
        values = []
    if isinstance(values, dict):
        values = list(values)
    if not isinstance(values, list):
        return []
    return sorted({v for v in values if isinstance(v, str)})


def _table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,),
    ).fetchone() is not None


def _read_history(source, start, end, entry_tolerance):
    table = "alert_log" if source == "alerts" else "signals"
    with db.get_conn() as conn:
        if not _table_exists(conn, table):
            return [], {}, False
        rows = conn.execute(
            f"SELECT * FROM {table} WHERE julianday(created_at) >= julianday(?) "
            "AND julianday(created_at) <= julianday(?) AND direction IN ('up', 'down') "
            "ORDER BY julianday(created_at), id", (start.isoformat(), end.isoformat()),
        ).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            event["time"] = _utc(event["created_at"])
            event["coin"] = str(event["coin"]).upper()
            event["exchange"] = str(event.get("exchange") or "").lower()
            event["strength"] = _number(event.get("strength"))
            if event["strength"] is not None and not 0 <= event["strength"] <= 100:
                event["strength"] = None
            event["categories"] = _categories(event, source)
            event["category_count"] = event.get("category_count") or len(event["categories"])
            event["category_count"] = str(event["category_count"] or "unknown")
            event["status"] = event.get("status", "unknown") if source == "alerts" else "accepted"
            if event["status"] in ("accepted", "rejected"):
                events.append(event)
        snapshots = defaultdict(list)
        if events and _table_exists(conn, "market_snapshots"):
            # One range scan; bisect below avoids a DB query for every horizon.
            rows = conn.execute(
                "SELECT coin, exchange, price, created_at FROM market_snapshots "
                "WHERE julianday(created_at) >= julianday(?) "
                "AND julianday(created_at) <= julianday(?) ORDER BY julianday(created_at), id",
                ((start - entry_tolerance).isoformat(), end.isoformat()),
            ).fetchall()
            coins = {event["coin"] for event in events}
            for row in rows:
                coin = str(row["coin"]).upper()
                price = _positive(row["price"])
                exchange = str(row["exchange"] or "").lower()
                if coin in coins and price is not None and exchange:
                    snapshots[coin, exchange].append((_utc(row["created_at"]), price))
    return events, dict(snapshots), True


class _PriceHistory:
    def __init__(self, snapshots):
        self.snapshots = snapshots
        self.times = {key: [s[0] for s in values] for key, values in snapshots.items()}
        self.exchanges = defaultdict(set)
        for coin, exchange in snapshots:
            self.exchanges[coin].add(exchange)

    def entry(self, event, source, tolerance):
        recorded = _positive(event.get("price_at_signal"))
        exchange = event["exchange"]
        if recorded is not None and exchange:
            return recorded, exchange, False
        if source != "signals":
            return None
        # Legacy raw signals may use the freshest known observation, never a
        # future snapshot. Its exchange is then fixed for the exit lookup.
        choices = []
        exchanges = [exchange] if exchange else sorted(self.exchanges[event["coin"]])
        for venue in exchanges:
            key = event["coin"], venue
            index = bisect_right(self.times.get(key, []), event["time"]) - 1
            if index >= 0:
                observed_at, price = self.snapshots[key][index]
                if event["time"] - observed_at <= tolerance:
                    choices.append((observed_at, venue, price))
        if not choices:
            return None
        _, venue, price = max(choices)
        return price, venue, True

    def exit(self, coin, exchange, target, tolerance):
        key = coin, exchange
        times = self.times.get(key, [])
        index = bisect_left(times, target)
        # Prefer the first quote at/after the target. If absent, allow only a
        # closely preceding quote. Arbitrarily stale final prices are excluded.
        if index < len(times) and times[index] - target <= tolerance:
            return (*self.snapshots[key][index], False)
        if index > 0 and target - times[index - 1] <= tolerance:
            return (*self.snapshots[key][index - 1], True)
        return None


def _evaluate(event, history, source, horizon, end, entry_tolerance,
              exit_tolerance, threshold_pct, leverage, fee_rate):
    result = {"event": event, "state": "pending"}
    target = event["time"] + timedelta(minutes=HORIZONS[horizon])
    # Even a near-target preceding quote cannot mature an unfinished horizon.
    if target > end:
        return result
    entry = history.entry(event, source, entry_tolerance)
    if entry is None:
        result["state"] = "missing_entry"
        return result
    entry_price, exchange, inferred = entry
    result["inferred_entry"] = inferred
    quote = history.exit(event["coin"], exchange, target, exit_tolerance)
    if quote is None:
        result["state"] = "missing_exit"
        return result
    exit_at, exit_price, preceding = quote
    # Very short custom horizons/tolerances must not reuse an entry observation.
    if exit_at <= event["time"]:
        result["state"] = "missing_exit"
        return result
    underlying_pct = (exit_price / entry_price - 1) * 100
    directed_pct = underlying_pct * (1 if event["direction"] == "up" else -1)
    result.update(
        state="evaluated", entry_price=entry_price, exit_price=exit_price,
        exchange=exchange, exit_at=exit_at.isoformat(), exit_before_target=preceding,
        underlying_return_pct=underlying_pct, direction_return_pct=directed_pct,
        success=directed_pct >= threshold_pct - 1e-10,
        net_return_pct=directed_pct * leverage - 2 * fee_rate * leverage * 100,
    )
    return result


def _wilson(successes, count):
    if not count:
        return None
    z = 1.959963984540054
    proportion = successes / count
    denom = 1 + z * z / count
    center = (proportion + z * z / (2 * count)) / denom
    half = z * math.sqrt(proportion * (1 - proportion) / count + z * z / (4 * count**2)) / denom
    return [max(0, center - half) * 100, min(1, center + half) * 100]


def _metrics(outcomes, margin_fraction):
    evaluated = [item for item in outcomes if item["state"] == "evaluated"]
    returns = [item["net_return_pct"] for item in evaluated]
    successes = sum(item["success"] for item in evaluated)
    gains = sum(value for value in returns if value > 0)
    losses = -sum(value for value in returns if value < 0)
    equity = peak = 100.0
    max_drawdown = 0.0
    for value in returns:
        equity = max(0.0, equity * (1 + margin_fraction * value / 100))
        peak = max(peak, equity)
        max_drawdown = max(max_drawdown, (peak - equity) / peak * 100)
    count = len(evaluated)
    return {
        "total": len(outcomes), "evaluated": count, "successful": successes,
        "accuracy_pct": successes / count * 100 if count else None,
        "accuracy_ci95_pct": _wilson(successes, count),
        "coverage_pct": count / len(outcomes) * 100 if outcomes else None,
        "pending": sum(item["state"] == "pending" for item in outcomes),
        "missing_entry": sum(item["state"] == "missing_entry" for item in outcomes),
        "missing_exit": sum(item["state"] == "missing_exit" for item in outcomes),
        "inferred_entries": sum(item.get("inferred_entry", False) for item in evaluated),
        "exit_before_target": sum(item.get("exit_before_target", False) for item in evaluated),
        "profitable": sum(value > 0 for value in returns),
        "profit_factor": gains / losses if losses else None,
        "profit_factor_status": "defined" if losses else "no_losses" if gains else "no_returns",
        "expected_net_return_pct": sum(returns) / count if count else None,
        "mean_direction_return_pct": (
            sum(item["direction_return_pct"] for item in evaluated) / count if count else None
        ),
        "max_drawdown_pct": max_drawdown if count else None,
        "sequential_equity_return_pct": equity - 100 if count else None,
        "small_sample": count < 50,
    }


def _strength_band(event):
    value = event["strength"]
    if value is None:
        return "unknown"
    if value <= 40:
        return "0-40"
    return "41-70" if value <= 70 else "71-100"


def _breakdowns(outcomes, margin_fraction):
    getters = {
        "direction": lambda e: e["direction"],
        "category_count": lambda e: e["category_count"],
        "strength": _strength_band,
        "coin": lambda e: e["coin"],
        "categories": lambda e: "+".join(e["categories"]) or "unknown",
    }
    groups = {}
    for name, getter in getters.items():
        buckets = defaultdict(list)
        for outcome in outcomes:
            buckets[getter(outcome["event"])].append(outcome)
        groups[name] = {key: _metrics(values, margin_fraction) for key, values in sorted(buckets.items())}
    return groups


def analyze(days=30, horizon="1h", min_strength=None, source="alerts", end=None,
            strength_gt=None, compare_filters=False, entry_tolerance_minutes=5,
            exit_tolerance_minutes=5, leverage=3, fee_rate=0.0006,
            threshold_pct=0.5, margin_fraction=0.05):
    """Evaluate a fixed UTC window, returning JSON-serializable observations.

    ``min_strength`` means >=; ``strength_gt`` means strictly >. Unknown stored
    strength is excluded from either filter. ``end`` is both the signal-window
    end and the latest usable observation time, so historical runs cannot look
    beyond that point. ``horizon='all'`` evaluates all four supported horizons.
    Rates in the result use percentage points (1.0 means 1%), except fee_rate and
    margin_fraction, which are fractions. No SQL writes or HTTP requests occur.
    """
    if source not in ("alerts", "signals"):
        raise ValueError("source must be alerts or signals")
    if horizon not in (*HORIZONS, "all"):
        raise ValueError("horizon must be 15m, 1h, 4h, 24h or all")
    if _positive(days) is None:
        raise ValueError("days must be positive")
    if min_strength is not None and strength_gt is not None:
        raise ValueError("choose min_strength or strength_gt, not both")
    for strength in (min_strength, strength_gt):
        if strength is not None and (_number(strength) is None or not 0 <= float(strength) <= 100):
            raise ValueError("strength must be between 0 and 100")
    for value in (entry_tolerance_minutes, exit_tolerance_minutes, fee_rate, threshold_pct):
        if _number(value) is None or float(value) < 0:
            raise ValueError("tolerances, fee and threshold must be nonnegative")
    if _positive(leverage) is None or _positive(margin_fraction) is None or margin_fraction > 1:
        raise ValueError("leverage must be positive; margin_fraction must be in (0, 1]")
    now = _utc(db.utcnow())
    end = _utc(end) if end is not None else now
    if end > now:
        raise ValueError("end cannot be in the future")
    start = end - timedelta(days=float(days))
    entry_tolerance = timedelta(minutes=float(entry_tolerance_minutes))
    exit_tolerance = timedelta(minutes=float(exit_tolerance_minutes))
    events, snapshots, table_exists = _read_history(source, start, end, entry_tolerance)
    history = _PriceHistory(snapshots)
    unknown_strength = sum(event["strength"] is None for event in events)
    strength_threshold = min_strength if min_strength is not None else strength_gt
    selected = events
    if strength_threshold is not None:
        selected = [event for event in events if event["strength"] is not None and (
            event["strength"] >= float(min_strength) if min_strength is not None
            else event["strength"] > float(strength_gt)
        )]
    accepted = [event for event in selected if event["status"] == "accepted"]
    report = {
        "source": source, "table_exists": table_exists, "days": days,
        "start": start.isoformat(), "end": end.isoformat(), "horizon": horizon,
        "min_strength": min_strength, "strength_gt": strength_gt,
        "candidates_before_strength_filter": len(events),
        "unknown_strength": unknown_strength,
        "strength_filter_excluded": len(events) - len(selected),
        "total": len(accepted), "horizons": {},
        "method": {
            "success_threshold_pct": threshold_pct, "leverage": leverage, "fee_rate": fee_rate,
            "roundtrip_fee_margin_pct": 2 * fee_rate * leverage * 100,
            "margin_fraction": margin_fraction,
            "entry_tolerance_minutes": entry_tolerance_minutes,
            "exit_tolerance_minutes": exit_tolerance_minutes,
            "drawdown": "sequential_compounded_fixed_margin_fraction_in_signal_time_order",
        },
    }
    for name in HORIZONS if horizon == "all" else [horizon]:
        outcomes = [
            _evaluate(event, history, source, name, end, entry_tolerance, exit_tolerance,
                      threshold_pct, leverage, fee_rate) for event in selected
        ]
        passed = [outcome for outcome in outcomes if outcome["event"]["status"] == "accepted"]
        summary = _metrics(passed, margin_fraction)
        summary["breakdowns"] = _breakdowns(passed, margin_fraction)
        if compare_filters and source == "alerts":
            baseline = _metrics(outcomes, margin_fraction)
            rejected = _metrics(
                [item for item in outcomes if item["event"]["status"] == "rejected"], margin_fraction,
            )
            summary["comparison"] = {
                "all_candidates": baseline,
                "accepted": _metrics(passed, margin_fraction), "rejected": rejected,
                "reduction_factor": len(outcomes) / len(passed) if passed else None,
                "accuracy_delta_pp": (
                    summary["accuracy_pct"] - baseline["accuracy_pct"]
                    if summary["accuracy_pct"] is not None and baseline["accuracy_pct"] is not None else None
                ),
                "same_window": True,
            }
        report["horizons"][name] = summary
    if horizon != "all":
        report.update(report["horizons"][horizon])
    return report


def _pct(value, signed=False):
    return "нет данных" if value is None else format(value, "+.2f" if signed else ".1f") + "%"


def _factor(metrics):
    if metrics["profit_factor"] is not None:
        return f"{metrics['profit_factor']:.2f}"
    return "∞ (нет убытков)" if metrics["profit_factor_status"] == "no_losses" else "нет данных"


def format_report(report):
    """Plain text; the Telegram caller must html.escape it for HTML parse mode."""
    source_label = "принятые решения об алертах" if report["source"] == "alerts" else "сырые сигналы (не алерты)"
    lines = [f"Backtest: {source_label}",
             f"Окно UTC: {report['start'][:16]} → {report['end'][:16]}"]
    if report["min_strength"] is not None:
        lines.append(f"Сила ≥ {report['min_strength']:g}/100")
    elif report["strength_gt"] is not None:
        lines.append(f"Сила > {report['strength_gt']:g}/100")
    if report["unknown_strength"]:
        lines.append(f"Без сохранённой силы: {report['unknown_strength']} (не входят в фильтр силы).")
    if not report["table_exists"]:
        lines.append("Журнал ещё не создан; история отправленных алертов не восстанавливалась.")
    lines.append(f"Отобрано: {report['total']}; успех = движение по направлению ≥ "
                 f"{report['method']['success_threshold_pct']:g}%.")
    for name, metrics in report["horizons"].items():
        lines.extend([
            f"{name}: {_pct(metrics['accuracy_pct'])} ({metrics['successful']}/{metrics['evaluated']}); "
            f"оценено {metrics['evaluated']}/{metrics['total']}",
            f"  Ждут: {metrics['pending']}; нет входа: {metrics['missing_entry']}; "
            f"нет выхода: {metrics['missing_exit']}.",
            f"  PF {_factor(metrics)}; среднее net {_pct(metrics['expected_net_return_pct'], True)}; "
            f"просадка {_pct(metrics['max_drawdown_pct'])}.",
        ])
        ci = metrics["accuracy_ci95_pct"]
        if ci:
            lines.append(f"  Интервал 95%: {ci[0]:.1f}–{ci[1]:.1f}% (без поправки на зависимость сигналов).")
        if "comparison" in metrics:
            comparison = metrics["comparison"]
            baseline = comparison["all_candidates"]
            lines.append(
                f"  Фильтры, то же окно: все {baseline['total']} / принято {metrics['total']}; "
                f"точность {_pct(baseline['accuracy_pct'])} → {_pct(metrics['accuracy_pct'])}."
            )
            if not comparison["rejected"]["total"]:
                lines.append("  Отклонённых кандидатов нет: эффект фильтров пока не измерен.")
    detail_horizon = "1h" if report["horizon"] == "all" else report["horizon"]
    detail = report["horizons"][detail_horizon]
    labels = {"direction": "Направления", "category_count": "Число категорий",
              "strength": "Сила", "coin": "Монеты", "categories": "Комбинации"}
    if detail["total"]:
        lines.append(f"Разрезы для {detail_horizon} (успехи/оценённые):")
        for key, title in labels.items():
            items = list(detail["breakdowns"][key].items())
            items.sort(key=lambda item: (-item[1]["evaluated"], item[0]))
            entries = [f"{label}: {_pct(values['accuracy_pct'])} "
                       f"({values['successful']}/{values['evaluated']})" for label, values in items[:8]]
            if entries:
                lines.append(f"{title}: " + "; ".join(entries))
    method = report["method"]
    lines.extend([
        f"Вход: сохранённая цена; для старых сырых сигналов — предыдущий срез ≤ "
        f"{method['entry_tolerance_minutes']:g} мин. "
        f"Выход: срез той же биржи в пределах ±{method['exit_tolerance_minutes']:g} мин.",
        f"В разрезе {detail_horizon}: вход восстановлен у {detail['inferred_entries']}; "
        f"выход до целевого времени у {detail['exit_before_target']}.",
        f"Net: ×{method['leverage']:g}, комиссия {method['fee_rate'] * 100:g}% в каждую сторону. "
        f"Просадка: последовательная серия, {method['margin_fraction'] * 100:g}% капитала под маржу.",
        "Это оценка прогнозов, не доход реального портфеля: пересечения сделок, "
        "проскальзывание, funding и ликвидации не моделируются.",
    ])
    if detail["small_sample"]:
        lines.append("Малая выборка: для выводов о точности данных недостаточно.")
    return "\n".join(lines)
