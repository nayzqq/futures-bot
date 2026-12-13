import markets


class Response:
    def raise_for_status(self):
        pass

    def json(self):
        return [
            {
                "symbol": "btc",
                "name": "Bitcoin",
                "image": "https://assets.coingecko.com/coins/images/1/large/bitcoin.png",
            },
            {
                "symbol": "bad",
                "name": "Bad Token",
                "image": "http://example.com/token.png",
            },
        ]


def test_coin_images_are_cached_only_from_https_coingecko(monkeypatch, tmp_path):
    monkeypatch.setattr(markets, "CACHE_FILE", str(tmp_path / "cache.json"))
    monkeypatch.setattr(markets, "_coin_images", {})
    monkeypatch.setattr(markets.requests, "get", lambda *args, **kwargs: Response())

    aliases = markets.get_top10_aliases(fallback={})

    assert "BTC" in aliases
    assert markets.get_coin_image_url("BTC") == (
        "https://assets.coingecko.com/coins/images/1/large/bitcoin.png"
    )
    assert markets.get_coin_image_url("BAD") is None


def test_unsafe_cached_coin_image_is_ignored(monkeypatch, tmp_path):
    cache_file = tmp_path / "cache.json"
    cache_file.write_text(
        '{"ts": 9999999999, "aliases": {"BTC": ["btc"]}, '
        '"images": {"BTC": "https://example.com/image.png"}}',
        encoding="utf-8",
    )
    monkeypatch.setattr(markets, "CACHE_FILE", str(cache_file))
    monkeypatch.setattr(markets, "_coin_images", {})
    monkeypatch.setattr(
        markets.requests,
        "get",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("fresh cache should not call CoinGecko")
        ),
    )

    markets.get_top10_aliases(fallback={})

    assert markets.get_coin_image_url("BTC") is None
