"""Container/process health probe. Does not create or mutate the database."""
from operations import check_liveness


def main() -> int:
    healthy, detail = check_liveness()
    print(detail)
    return 0 if healthy else 1


if __name__ == "__main__":
    raise SystemExit(main())
