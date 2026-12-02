"""Read-only, offline CLI for persisted forecast outcomes."""

import argparse
import json
import sys

import backtest


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Оценка сохранённых прогнозов без биржевых API")
    parser.add_argument("--days", type=float, default=30, help="Длина окна в днях (по умолчанию 30)")
    parser.add_argument("--horizon", choices=[*backtest.HORIZONS, "all"], default="all")
    strength = parser.add_mutually_exclusive_group()
    strength.add_argument("--min-strength", type=float, help="Сила >= значения (например 70)")
    strength.add_argument("--strength-gt", type=float, help="Сила строго > значения (например 70)")
    parser.add_argument("--source", choices=["alerts", "signals"], default="alerts")
    parser.add_argument("--compare-filters", action="store_true", help="Принятые против всех кандидатов за то же окно")
    parser.add_argument("--end", help="Конец окна и данных ISO 8601; время без зоны трактуется как UTC")
    parser.add_argument("--json", action="store_true", help="Полный машиночитаемый отчёт")
    parser.add_argument("--entry-tolerance-minutes", type=float, default=5)
    parser.add_argument("--exit-tolerance-minutes", type=float, default=5)
    args = parser.parse_args(argv)
    options = vars(args).copy()
    as_json = options.pop("json")
    try:
        report = backtest.analyze(**options)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
          if as_json else backtest.format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
