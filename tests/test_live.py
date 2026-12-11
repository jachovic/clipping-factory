"""Live canary against the real marketplace sites. Skipped unless LIVE=1 (run daily by .github/workflows/canary.yml)."""
import os

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("LIVE") != "1", reason="live canary only (LIVE=1)")


def test_content_rewards_live():
    from factory.marketplaces import get_adapter
    a = get_adapter("content_rewards")
    assert len(a.discover()) >= 5, "discover page parsed no campaigns"
    sm = a.sitemap()
    assert len(sm) >= 50, "sitemap returned too few campaigns"
    newest = sorted(sm, key=lambda e: e[1], reverse=True)[:5]
    parsed = [a.fetch_campaign(ext) for ext, _ in newest]
    assert sum(1 for d in parsed if d and d.name) >= 3, "campaign detail pages no longer parse"


def test_vyro_live():
    from factory.marketplaces import get_adapter
    v = get_adapter("vyro")
    found = v.discover()
    assert found, "Vyro board parsed no campaigns"
    assert all(c.name and c.url.startswith("https://vyro.com/campaigns/") for c in found)
    assert any(c.cpm_usd for c in found), "Vyro rates no longer parse"
