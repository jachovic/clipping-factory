"""Full campaign briefs: public guidelines + requirements from the campaign page, store listings, owner-pasted brief,
section-aware rules, and what the factory does with the requirements."""
import json

import httpx

from factory import briefs, campaigns as camp
from factory.config import settings
from factory.marketplaces.content_rewards import campaign_from_detail, resolve_text
from factory.models import Campaign
from factory.reels import script as sc

GUIDE = """THE APP IN ONE LINE
Glowly shows you what you could look like after a cosmetic procedure, before you commit.

WHO WE'RE TALKING TO
People 18 to 34 who love glow up content 😳

THE ONE THING VIEWERS SHOULD REMEMBER
"I can see my result before I ever book a consultation."

STRUCTURE
0 to 2s   HOOK: show the result

CAPTION TEMPLATES
- Rate my AI glow up 1 to 10 #Glowly #ad #lipfiller

Always include: #Glowly and #ad
Optional: #nosejob #glowup

TECH TIPS
- Vertical 9:16, 10 to 60 seconds
"""


def _page(guidelines=GUIDE, requirement=None, rules=None, logo="https://cdn.example.com/logo.webp", cid="cid-1"):
    """A campaign page shaped like the live site: flight-data chunks with the guidelines as a separate text row."""
    obj = {"banner": "b", "id": cid, "name": "Glowly: Show the AI glow up", "status": "active", "type": "cpm",
           "description": "Glowly is an iPhone app that previews cosmetic procedures with AI. Post on TikTok.",
           "organization": {"name": "Glowly Inc", "logoUrl": logo},
           "lockedReferences": 1, "briefCounts": {"contentRules": 1, "creatorRequirements": 0, "references": 1},
           "metrics": {"creatorCount": 3},
           "configuration": {"budget": 100000, "content": {"contentTypes": [{"id": "ugc-faceless"}], "guidelines": "$a9"},
                             "payoutModel": [{"platform": "tiktok", "rate": 150, "minPayout": 150}],
                             "requirement": requirement if requirement is not None else
                             {"linkInBio": True, "linkInBioUrl": "https://apps.apple.com/app/id123456",
                              "draftCaptionRequired": True, "preApproval": False},
                             "rules": rules if rules is not None else {"sound": {"mustUseProvided": False}}}}
    row = f'a9:T{len(guidelines.encode("utf-8")):x},{guidelines}'
    flight = "0:" + json.dumps(obj) + "\n" + row + "\nb0:[\"$\",\"div\"]\n"
    return f'<script>self.__next_f.push([1,{json.dumps(flight)}])</script>'


def test_detail_page_gives_full_guidelines_and_requirements():
    d = campaign_from_detail(_page(), "cid-1")
    assert d.guidelines.startswith("THE APP IN ONE LINE") and "60 seconds" in d.guidelines   # emoji-safe slicing
    r = d.raw["requirements"]
    assert r["link_in_bio"] and r["draft_caption_required"] and r["link_in_bio_url"].endswith("id123456")
    assert "face_on_camera" not in r                                  # switched-off flags are dropped
    assert d.raw["product_links"] == ["https://apps.apple.com/app/id123456"]
    assert d.raw["org_logo"] == "https://cdn.example.com/logo.webp" and d.raw["locked_references"] == 1
    assert "org_logo" not in campaign_from_detail(_page(logo="$undefined"), "cid-1").raw
    assert resolve_text("x", "plain text") == "plain text" and resolve_text("x", "$ff") == ""


def test_rules_from_long_guidelines_are_section_aware():
    r = camp.extract_rules("Glowly is an app.\n" + GUIDE)
    assert r["hashtags"] == ["#Glowly"] and r["disclosures"] == ["#ad"]      # not the optional/example tags
    assert (r["min_s"], r["max_s"]) == (10.0, 60.0)                          # not "0 to 2s HOOK"


def test_prefill_follows_fuller_brief_but_keeps_owner_edits(s):
    c, _ = camp.upsert_campaign(s, campaign_from_detail(_page(), "cid-1"))
    assert c.required_hashtags == ["#Glowly"] and c.max_duration_s == 60.0
    c.required_hashtags = ["#OwnerTag"]                                     # owner typed this
    c.guidelines = GUIDE.replace("Always include: #Glowly and #ad", "Always include: #GlowlyApp and #ad")
    camp.prefill_rules(c)
    assert c.required_hashtags == ["#OwnerTag"]


def test_facts_from_guidelines_and_store_listing():
    facts = sc.facts_from_guidelines(GUIDE)
    assert facts and facts[0].startswith("Glowly shows you what you could look like")
    assert not any("18 to 34" in f or "HOOK" in f for f in facts)
    c = Campaign(id=4242, marketplace="content_rewards", external_id="x", name="Glowly", description="",
                 guidelines=GUIDE, raw={"store_listing": [{"description": "Glowly previews a nose job, lip filler "
                                                           "or jawline change on your own selfie.\nSubscription "
                                                           "renews automatically unless cancelled."}]})
    all_facts = sc.campaign_facts(c)
    assert any("selfie" in f for f in all_facts)
    assert not any("Subscription" in f or f.startswith('"') or "I can see" in f for f in all_facts)


def _mock_client():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "itunes.apple.com":
            return httpx.Response(200, json={"resultCount": 1, "results": [{
                "trackName": "Glowly", "sellerName": "Glowly Inc", "primaryGenreName": "Lifestyle",
                "description": "Glowly previews a nose job or lip filler on your own selfie in seconds."}]})
        if req.url.host == "play.google.com":
            return httpx.Response(200, text='<meta property="og:title" content="Glowly &amp; Co">'
                                            '<meta name="description" content="Preview procedures with AI.">')
        if req.url.host == "cdn.example.com":
            return httpx.Response(200, content=b"\x89PNGfake")
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_store_listings_official_sources():
    cl = _mock_client()
    a = briefs.store_listing("https://apps.apple.com/us/app/glowly/id123456", cl)
    assert a["name"] == "Glowly" and "selfie" in a["description"]
    g = briefs.store_listing("https://play.google.com/store/apps/details?id=com.glowly", cl)
    assert g["name"] == "Glowly & Co" and g["description"] == "Preview procedures with AI."
    assert briefs.store_listing("https://example.com/app", cl) is None


def test_refresh_briefs_reads_page_store_and_logo(s, monkeypatch):
    page = _page(rules={"branding": {"logoRequired": True}})
    c, _ = camp.upsert_campaign(s, campaign_from_detail(page, "cid-1"))
    c.selected = True
    s.flush()

    class FakeAdapter:
        def fetch_campaign(self, external_id):
            return campaign_from_detail(page, external_id)
    monkeypatch.setattr("factory.marketplaces.get_adapter", lambda name: FakeAdapter())
    out = briefs.refresh_briefs(s, client=_mock_client())
    assert out["refreshed"] == 1 and out["store_listings"] == 1 and out["logos"] == 1, out
    assert (settings.data_dir / "inbox" / str(c.id) / "logo.webp").exists()
    assert c.raw["store_listing"][0]["name"] == "Glowly" and c.raw["brief_fetched_at"]
    assert "Official store listing" in briefs.full_brief(c)
    assert briefs.refresh_briefs(s, client=_mock_client())["refreshed"] == 0     # not due again for 3 days


def test_requirements_drive_tasks_production_and_publishing(s):
    c, _ = camp.upsert_campaign(s, campaign_from_detail(
        _page(rules={"sound": {"mustUseProvided": True}, "faceOnCamera": False}), "cid-1"))
    tasks = briefs.requirement_tasks(c)
    assert any("link w bio" in t.lower() or "bio" in t for t in tasks)
    assert any("dźwięk" in t for t in tasks) and any("zalogowaniu" in t for t in tasks)
    assert briefs.needs_owner_publishing(c) and camp.producible(c)
    face, _ = camp.upsert_campaign(s, campaign_from_detail(_page(requirement={"faceOnCamera": True}, cid="cid-2"), "cid-2"))
    assert not camp.producible(face)


def test_owner_pasted_brief_updates_rules(s):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    c, _ = camp.upsert_campaign(s, campaign_from_detail(_page(guidelines="Please read the Google Doc above."), "cid-1"))
    s.commit()
    r = TestClient(app).post(f"/brief/{c.id}", data={"brief": "Rules: always include #GlowlyApp and #ad. "
                                                              "Videos 15-45 seconds."}, follow_redirects=False)
    assert r.status_code == 303
    s.expire_all()
    c = s.get(Campaign, c.id)
    assert "#GlowlyApp" in c.required_hashtags and c.max_duration_s == 45.0
    assert "Glowly" in briefs.owner_brief(c) or "GlowlyApp" in briefs.owner_brief(c)
