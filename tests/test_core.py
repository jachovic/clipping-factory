import datetime as dt
import json

import pytest

from factory import campaigns as camp
from factory.integrations import seed
from factory.marketplaces.base import CampaignData, parse_money
from factory.marketplaces.content_rewards import parse_detail, parse_discover
from factory.marketplaces.vyro import parse_board
from factory.models import Campaign, Clip, Job, LedgerEntry, SocialAccount, SourceAsset, Submission, now
from factory.ops import (RetryLater, SpendLimitExceeded, check_spend, claim_next_job, enqueue, record_cost,
                         recover_stale_jobs, redact, run_job, set_flag)


# ------------------------------------------------------------------ parsers
def _rsc_page(obj) -> str:
    payload = json.dumps(json.dumps(obj, separators=(",", ":")))[1:-1]  # JSON string-escaped, as Next.js embeds it
    return f'<script>self.__next_f.push([1,"{payload}"])</script>'


def test_parse_money():
    assert parse_money("$$1.50") == (1.5, 1.5)
    assert parse_money("⁦$0.50–$1⁩") == (0.5, 1.0)
    assert parse_money("$2,000") == (2000.0, 2000.0)
    assert parse_money(None) == (None, None)


def test_content_rewards_discover_and_detail():
    camp_obj = {"campaign": {"id": "abc", "title": "$$5,000 Test", "brand": "B", "category": "Gaming",
                             "ratePer1kLabel": "$$1.50", "type": "cpm", "maxPayoutCents": 50000,
                             "budgetTotalRaw": 5000, "availableBudgetRaw": 4000, "platforms": ["tiktok", "youtube"],
                             "requiresApplication": False, "opensAt": None, "creatorCountRaw": 3,
                             "submissionCountRaw": 9, "description": "Clip it"}, "metrics": {"totalViews": 1}}
    found = parse_discover(_rsc_page({"queries": [{"state": {"data": [camp_obj]}}]}))
    assert len(found) == 1
    c = found[0]
    assert c.name == "$5,000 Test" and c.cpm_usd == 1.5 and c.max_payout_per_video_usd == 500
    detail = {"banner": "x", "id": "abc", "description": "Use stream 1 only", "status": "active",
              "configuration": {"payoutModel": [{"platform": "tiktok", "rate": 100, "minPayout": 500, "maxPayout": 30000},
                                                {"platform": "youtube", "rate": 0, "minPayout": 0, "maxPayout": 0}],
                                "requirement": {"preApproval": True}, "budget": 500000},
              "briefCounts": {"contentRules": 2, "creatorRequirements": 0, "references": 1}}
    c = parse_detail(_rsc_page(detail), c)
    assert c.platforms == ["tiktok"]            # rate-0 platform dropped
    assert c.cpm_usd == 1.0 and c.min_payout_usd == 5.0 and c.max_payout_per_video_usd == 300.0
    assert c.requires_application is True and c.brief_complete is False


def test_vyro_board():
    md = ("[### Brand A\n\n9h ago•\n\nPer View\n\nCampaign One\n\nCampaign One\n\n$1,400\n\nPer 1M Views]"
          "(https://vyro.com/campaigns/one-abc)\n\n[### Brand B\n\n4d ago•\n\nPer View\n\nLocked for new posts\n\n"
          "Two\n\nTwo\n\n$2,000\n\nPer 1M Views](https://vyro.com/campaigns/two-def)")
    out = parse_board(md)
    assert [(c.name, c.cpm_usd, c.status) for c in out] == [("Campaign One", 1.4, "active"), ("Two", 2.0, "locked")]


# --------------------------------------------------------- campaign engine
def _cd(**kw):
    base = dict(marketplace="content_rewards", external_id="e1", name="Clip campaign", url="u", payment_model="cpm",
                cpm_usd=2.0, budget_total_usd=10000, budget_available_usd=9000, platforms=["tiktok", "youtube"],
                max_payout_per_video_usd=500, min_payout_usd=None)
    base.update(kw)
    return CampaignData(**base)


def test_upsert_change_detection_and_scoring(s):
    seed(s)
    c, ev = camp.upsert_campaign(s, _cd())
    assert ev == ["new"]
    c2, ev = camp.upsert_campaign(s, _cd(cpm_usd=1.0))
    assert c2.id == c.id and ev == ["changed"]
    camp.rescore_all(s)
    assert 0 < c.score <= 100 and c.priority in ("HIGH", "MEDIUM", "LOW")
    _, ev = camp.upsert_campaign(s, _cd(status="closed"))
    assert ev == ["closed"]
    camp.rescore_all(s)
    assert c.score == 0 and c.priority == "LOW"


def test_ugc_campaigns_not_producible(s):
    seed(s)
    c, _ = camp.upsert_campaign(s, _cd(external_id="ugc", raw={"content_types": ["ugc-with-face"]}))
    ok, _ = camp.upsert_campaign(s, _cd(external_id="clip", raw={"content_types": ["clipping", "ugc-faceless"]}))
    camp.rescore_all(s)
    assert c.score == 0 and c.priority == "LOW"
    assert ok.score > 0


def test_min_payout_threshold_kills_expected_value(s):
    seed(s)
    hi, _ = camp.upsert_campaign(s, _cd(external_id="a"))
    lo, _ = camp.upsert_campaign(s, _cd(external_id="b", min_payout_usd=20))  # needs 10k views/clip
    camp.rescore_all(s)
    assert lo.profitability["expected"]["gross_usd"] == 0
    assert lo.profitability["min_views_to_earn"] == 10000
    assert hi.score > lo.score


def test_profit_capped_by_budget_and_video_cap(s):
    c, _ = camp.upsert_campaign(s, _cd(budget_available_usd=10, max_payout_per_video_usd=1))
    p = camp.profitability(s, c, clips=6)
    assert p["high"]["gross_usd"] <= 10
    assert camp.clip_gross(c, 1_000_000) == 1


def test_sitemap_parse_and_listing_flag():
    from factory.marketplaces import ADAPTERS
    from factory.marketplaces.content_rewards import parse_sitemap
    xml = ("<url><loc>https://contentrewards.com/c/campaigns/6b1b00c6-14ca-4d33-a7c7-0018b4f9673e</loc>\n"
           "<lastmod>2026-11-21T15:33:26.000Z</lastmod></url>")
    assert parse_sitemap(xml) == [("6b1b00c6-14ca-4d33-a7c7-0018b4f9673e", "2026-11-21T15:33:26.000Z")]
    assert ADAPTERS["content_rewards"].listing_exhaustive is False and ADAPTERS["vyro"].listing_exhaustive is True


def test_language_detection():
    assert camp.detect_language("Sherine Music || Arabic Campaign", "") == "ar"
    assert camp.detect_language("FR Yomi Denzel", "") == "fr"
    assert camp.detect_language("Clip campaign", "You must clip the stream and post with the hashtag for this brand") == "en"


# -------------------------------------------------------------- job queue
def test_job_dedupe_claim_retry_and_failure(s):
    assert enqueue(s, "x", dedupe_key="k1") is not None
    assert enqueue(s, "x", dedupe_key="k1") is None
    s.commit()
    job = claim_next_job(s)
    assert job and job.status == "running"
    calls = {"n": 0}

    def boom(sess, j):
        calls["n"] += 1
        raise ValueError("nope")
    run_job(job.id, {"x": boom})
    s.expire_all()
    j = s.get(Job, job.id)
    assert j.status == "queued" and j.attempts == 1 and "nope" in j.last_error
    j.run_at, j.attempts = now(), j.max_attempts - 1
    s.commit()
    job = claim_next_job(s)
    run_job(job.id, {"x": boom})
    s.expire_all()
    assert s.get(Job, job.id).status == "failed"


def test_retry_later_does_not_burn_attempts(s):
    enqueue(s, "y")
    s.commit()
    job = claim_next_job(s)

    def later(sess, j):
        raise RetryLater("wait", dt.timedelta(minutes=10))
    run_job(job.id, {"y": later})
    s.expire_all()
    j = s.get(Job, job.id)
    assert j.status == "queued" and j.attempts == 0 and j.run_at > now()


def test_pause_blocks_new_work_and_stop_blocks_all(s):
    enqueue(s, "publish", {"submission_id": 1})
    enqueue(s, "metrics")
    set_flag(s, "run_state", "paused")
    s.commit()
    assert claim_next_job(s).kind == "metrics"
    assert claim_next_job(s) is None          # publish withheld while paused
    set_flag(s, "run_state", "stopped")
    enqueue(s, "metrics")
    s.commit()
    assert claim_next_job(s) is None


def test_stale_job_recovery(s):
    j = enqueue(s, "z")
    j.status, j.locked_at = "running", now() - dt.timedelta(hours=2)
    s.commit()
    assert recover_stale_jobs(s) == 1


# ------------------------------------------------------------ money & safety
def test_spend_limits(s, monkeypatch):
    monkeypatch.setenv("DAILY_SPEND_LIMIT_USD", "1.0")
    record_cost(s, "crayo_credits", 0.8)
    s.flush()
    check_spend(s, 0.1, "ok")
    with pytest.raises(SpendLimitExceeded):
        check_spend(s, 0.5, "too much")


def test_redact():
    assert "abc123" not in redact("Authorization: Bearer abc123 and crayo_sk_live_999")
    assert "crayo_sk_***" in redact("key crayo_sk_live_999")


def _published_setup(s):
    seed(s)
    c, _ = camp.upsert_campaign(s, _cd(marketplace="clipster", external_id="cl1"))
    c.brief_complete = True
    src = SourceAsset(campaign_id=c.id, path="/tmp/x.mp4", rights="campaign brief u, provided for clipping")
    s.add(src)
    s.flush()
    clip = Clip(campaign_id=c.id, source_id=src.id, status="qc_approved", path="/tmp/x.mp4",
                qc_report={"decision": "ready"})
    s.add(clip)
    s.flush()
    return c, clip


def test_plan_submissions_no_duplicates(s):
    from factory.pipeline import plan_submissions
    c, clip = _published_setup(s)
    first = plan_submissions(s, clip)
    assert first, "should plan at least one submission"
    assert len({x.platform for x in first}) == len(first)   # one per platform
    assert plan_submissions(s, clip) == []                   # idempotent


def test_published_url_dedupe_and_deadline(s):
    from factory.pipeline import mark_published, plan_submissions
    c, clip = _published_setup(s)
    subs = plan_submissions(s, clip)
    mark_published(s, subs[0], "https://www.tiktok.com/@a/video/1")
    assert subs[0].status == "awaiting_submission"
    assert subs[0].submission_deadline_at is not None        # Clipster: 24h window
    if len(subs) > 1:
        with pytest.raises(ValueError):
            mark_published(s, subs[1], "https://www.tiktok.com/@a/video/1")


def test_rejection_creates_rule(s):
    from factory.models import ComplianceRule
    from factory.pipeline import plan_submissions, record_rejection
    c, clip = _published_setup(s)
    sub = plan_submissions(s, clip)[0]
    record_rejection(s, sub, "duration", "Clips must be under 45s")
    rule = s.query(ComplianceRule).one()
    assert rule.check == {"type": "max_duration", "value": 45.0}


# ------------------------------------------------------------------ telegram
def test_telegram_only_owner(s):
    from factory.telegram_bot import handle_text
    assert handle_text("/status", "999") is None
    out = handle_text("/status", "4242")
    assert "run_state" in out
    assert "Paused" in handle_text("/pause", "4242")
    assert "Resumed" in handle_text("/resume", "4242")


def test_paid_is_only_cash(s):
    from factory.manager import money
    from factory.telegram_bot import handle_text
    handle_text("/paid 12.5 content_rewards first payout", "4242")
    s.expire_all()
    m = money(s)
    assert m["paid"] == 12.5 and m["estimated"] == 0


# ----------------------------------------------------------------- dashboard
def test_dashboard_pages_render(s):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import SECTIONS, app
    seed(s)
    camp.upsert_campaign(s, _cd())
    camp.rescore_all(s)
    s.commit()
    client = TestClient(app)
    for key, _ in SECTIONS:
        r = client.get(f"/s/{key}")
        assert r.status_code == 200, key
    assert client.get("/healthz").json()["ok"] is True


def test_cost_metrics_and_subscriptions(s):
    import json as _json
    from factory.manager import cost_metrics, h_subscriptions, period_report
    from factory.ops import set_flag
    set_flag(s, "subscriptions", _json.dumps({"crayo": 30}))
    h_subscriptions(s, None)
    h_subscriptions(s, None)                 # idempotent within a month
    s.flush()
    m = cost_metrics(s)
    assert m["costs"] == 30 and m["received"] == 0 and m["net"] == -30
    assert "Weekly report" in period_report(s, 7)


def test_setup_page_saves_env_and_blocks_cross_origin(s, tmp_path, monkeypatch):
    import os
    from fastapi.testclient import TestClient
    from factory import config
    from factory.dashboard.app import app
    env = tmp_path / ".env"
    env.write_text("# comment\nDAILY_SPEND_LIMIT_USD=5\n")
    monkeypatch.setattr(config, "ENV_FILE", env)
    monkeypatch.delenv("CRAYO_API_KEY", raising=False)
    seed(s)
    s.commit()
    c = TestClient(app)
    assert c.get("/s/setup").status_code == 200
    r = c.post("/setup/save", data={"CRAYO_API_KEY": "crayo_sk_test", "DAILY_SPEND_LIMIT_USD": "7"},
               follow_redirects=False)
    assert r.status_code == 303
    text = env.read_text()
    assert "crayo_sk_test" in text and "DAILY_SPEND_LIMIT_USD=7" in text and "# comment" in text
    assert os.environ["CRAYO_API_KEY"] == "crayo_sk_test"
    page = c.get("/s/setup").text
    assert "crayo_sk_test" not in page and "ustawione" in page        # never echoed back
    bad = c.post("/setup/save", data={"CRAYO_API_KEY": "x"}, headers={"origin": "https://evil.example"})
    assert bad.status_code == 403
    monkeypatch.delenv("CRAYO_API_KEY", raising=False)


def test_upload_source_goes_to_inbox(s):
    from fastapi.testclient import TestClient
    from factory.config import settings
    from factory.dashboard.app import app
    from factory.models import Job
    c, _ = camp.upsert_campaign(s, _cd(external_id="up"))
    c.selected = True
    s.commit()
    client = TestClient(app)
    assert "Wgraj" in client.get("/s/setup").text
    r = client.post(f"/upload/{c.id}", files={"file": ("brief clip.mp4", b"\x00" * 1024, "video/mp4")},
                    follow_redirects=False)
    assert r.status_code == 303
    assert (settings.data_dir / "inbox" / str(c.id) / "briefclip.mp4").exists()
    bad = client.post(f"/upload/{c.id}", files={"file": ("x.exe", b"MZ", "application/octet-stream")},
                      follow_redirects=False)
    assert "wideo" in bad.headers["location"]
    s.expire_all()
    assert s.query(Job).filter(Job.kind == "inbox").count() >= 1


def test_platform_captions_keep_mandatory_items():
    from factory.qc import platform_caption, youtube_title
    c = Campaign(required_hashtags=["ad", "brandx"], required_tags=["brand"], required_disclosures=["#sponsored"])
    clip = Clip(hook="This is an extremely long hook " * 20)
    x = platform_caption("x", clip, c, ["#gaming", "#viral", "#fyp"])
    assert len(x) <= 280 and all(t in x for t in ("#ad", "#brandx", "@brand", "#sponsored"))
    yt = platform_caption("youtube", clip, c)
    assert "#shorts" in yt
    assert len(youtube_title(clip)) <= 100
    assert platform_caption("tiktok", Clip(hook="Hi"), None) == "Hi"


def test_todo_page_flow(s):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    from factory.pipeline import plan_submissions
    c, clip = _published_setup(s)
    sub = plan_submissions(s, clip)[0]
    s.commit()
    client = TestClient(app)
    page = client.get("/s/todo").text
    assert f"#{sub.id}" in page and "Opublikowane" in page
    r = client.post(f"/todo/posted/{sub.id}", data={"url": "https://www.tiktok.com/@a/video/9"}, follow_redirects=False)
    assert r.status_code == 303
    s.expire_all()
    assert s.get(Submission, sub.id).status == "awaiting_submission"
    client.post(f"/todo/submitted/{sub.id}", follow_redirects=False)
    s.expire_all()
    assert s.get(Submission, sub.id).status == "submitted"


def test_ai_rerank_with_fake_client(s):
    import json as _json
    from types import SimpleNamespace as NS
    from factory import ai_rank
    from factory.production import Moment

    cands = [Moment(0, 30, f"Excerpt number {i}.", [], score=50.0 + i) for i in range(4)]
    reply = {"rankings": [{"id": 0, "score": 95, "hook": "Why nobody tells you this", "reason": "strong"},
                          {"id": 3, "score": 0, "hook": "x", "reason": "breaks brief"}]}

    class FakeBeta:
        def __init__(self):
            self.messages = self
            self.kwargs = None

        def create(self, **kw):
            self.kwargs = kw
            return NS(stop_reason="end_turn", content=[NS(type="text", text=_json.dumps(reply))],
                      usage=NS(input_tokens=1000, output_tokens=500))

    fake = NS(beta=FakeBeta())
    out = ai_rank.rerank(s, None, cands, 2, client=fake)
    assert out[0].hook == "Why nobody tells you this"          # AI favourite promoted
    assert all(m.score > 0 for m in out) and cands[3] not in out  # brief-breaking excerpt dropped
    assert fake.beta.kwargs["model"] == "claude-opus-5-5"
    assert fake.beta.kwargs["output_config"]["format"]["type"] == "json_schema"
    s.flush()
    assert s.query(LedgerEntry).filter(LedgerEntry.category == "ai_api").one().amount_usd == 0.014


def test_doctor_offline_report(s):
    from factory.doctor import render_text, run_checks
    checks = run_checks(download_model=False, network=False)
    names = {c.name for c in checks}
    assert {"Python", "FFmpeg", "Baza danych", "Klucz Crayo", "Bot Telegram"} <= names
    text = render_text(checks)
    assert "crayo_sk" not in text and ("GOTOWE" in text or "Do naprawy" in text)


def test_campaign_rules_form_updates_captions_and_approves(s):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    from factory.models import Approval
    from factory.ops import is_approved
    from factory.pipeline import plan_submissions
    c, clip = _published_setup(s)
    c.brief_complete, c.selected = False, True
    clip.path = ""          # no media in this unit test -> QC rejects; we check the rule plumbing
    subs = plan_submissions(s, clip)
    s.commit()
    client = TestClient(app)
    assert "Przeczytałem zasady" in client.get("/s/setup").text
    r = client.post(f"/campaign-rules/{c.id}", data={"hashtags": "brandx, #clip", "mentions": "brand",
                                                    "max_s": "45", "rules_ok": "1", "source_mode": "music"},
                    follow_redirects=False)
    assert r.status_code == 303
    s.expire_all()
    c2 = s.get(Campaign, c.id)
    assert c2.required_hashtags == ["#brandx", "#clip"] and c2.required_tags == ["@brand"]
    assert c2.max_duration_s == 45 and c2.brief_complete and c2.raw["source_mode"] == "music"
    assert is_approved(s, "publish_unclear_rules", f"campaign {c.id} rules")
    assert s.get(Submission, subs[0].id).status == "planned"   # broken clip is held back, not published


def test_content_rewards_geo_rates():
    c = CampaignData(marketplace="content_rewards", external_id="geo", name="Geo", url="u", payment_model="cpm")
    detail = {"banner": "x", "id": "geo", "status": "active", "configuration": {
        "payoutModel": [{"platform": "tiktok", "rate": 0, "minPayout": 200, "maxPayout": 60000}],
        "geoRates": {"restOfWorld": [{"platform": "tiktok", "rate": 200}, {"platform": "instagram", "rate": 150}],
                     "tiers": [{"countries": ["IN"], "label": "India", "platform": "tiktok", "rate": 0}]}},
        "briefCounts": {}}
    c = parse_detail(_rsc_page(detail), c)
    assert c.platforms == ["instagram", "tiktok"] and c.cpm_usd == 1.5 and c.cpm_max_usd == 2.0
    assert c.min_payout_usd == 2.0 and c.max_payout_per_video_usd == 600.0
    assert "India" in c.eligibility


def test_extract_rules_from_brief():
    r = camp.extract_rules("Clips must be 15-60 seconds. Use #GTA6 #KaiCenat and tag @reach. Add #ad. "
                           "Email us at team@brand.com. See https://x.com/#anchor")
    assert r["hashtags"] == ["#GTA6", "#KaiCenat"] and r["disclosures"] == ["#ad"]
    assert r["mentions"] == ["@reach"]
    assert (r["min_s"], r["max_s"]) == (15.0, 60.0)
    assert camp.extract_rules("Keep it under 2 minutes")["max_s"] == 120.0


def test_prefill_does_not_override_confirmed(s):
    c, _ = camp.upsert_campaign(s, _cd(external_id="pf", description="Use #brandx, max 45 seconds"))
    assert c.required_hashtags == ["#brandx"] and c.max_duration_s == 45
    c.brief_complete, c.required_hashtags = True, ["#mine"]
    camp.upsert_campaign(s, _cd(external_id="pf", description="Use #other"))
    assert c.required_hashtags == ["#mine"]


def test_account_factory_plan_and_activate(s):
    from fastapi.testclient import TestClient
    from factory import account_planner as ap
    from factory.config import settings
    from factory.dashboard.app import app
    seed(s)
    for i in range(4):  # a music niche with several campaigns on TikTok
        camp.upsert_campaign(s, _cd(external_id=f"m{i}", name=f"Artist live performance {i}", category="Music",
                                    platforms=["tiktok"], cpm_usd=1.5, budget_available_usd=5000))
    camp.rescore_all(s)
    s.commit()
    recs = ap.recommend(s)
    assert recs and recs[0]["niche"] == "music" and recs[0]["estimate_month_usd"]["mid"] > 0
    client = TestClient(app)
    assert "Zaplanuj konto" in client.get("/s/account_factory").text
    client.post("/af/plan", data={"platform": "tiktok", "niche": "music", "language": "en"}, follow_redirects=False)
    s.expire_all()
    acc = s.query(SocialAccount).filter(SocialAccount.status == "planned").one()
    kit = settings.data_dir / "account_kits" / "tiktok-music-en"
    assert (kit / "avatar.png").exists() and "14 dni" in (kit / "README.md").read_text(encoding="utf-8")
    assert client.get("/af/kit/tiktok-music-en/avatar.png").status_code == 200
    assert client.get("/af/kit/..%2F..%2Fetc/avatar.png").status_code == 404
    # planned accounts never receive campaign work until the owner creates them
    from factory.accounts import account_fit
    c = s.query(Campaign).first()
    assert account_fit(acc, c)[0] == 0
    client.post(f"/af/created/{acc.id}", data={"username": "@musiccuts"}, follow_redirects=False)
    s.expire_all()
    acc = s.get(SocialAccount, acc.id)
    assert acc.status == "registered" and acc.username == "musiccuts" and account_fit(acc, c)[0] > 0


def test_network_health_and_data_entry(s):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    from factory.models import AccountMetric
    from factory.network import account_health, ensure_planned_pipeline
    seed(s)
    for i in range(4):
        camp.upsert_campaign(s, _cd(external_id=f"mu{i}", name=f"Live performance {i}", category="Music",
                                    platforms=["youtube"], cpm_usd=1.5, budget_available_usd=4000))
    camp.rescore_all(s)
    planned = ensure_planned_pipeline(s)
    assert planned and ensure_planned_pipeline(s) == []           # idempotent once the pipeline is full
    s.commit()
    client = TestClient(app)
    page = client.get("/s/data").text
    assert "Nowe konta do założenia" in page and "Zapisz — konto założone" in page
    acc = s.query(SocialAccount).filter(SocialAccount.status == "planned").first()
    r = client.post(f"/data/account/{acc.id}", data={"username": "@livecuts", "profile_url": "https://youtube.com/@livecuts",
                                                      "ck_avatar": "1", "ck_bio": "1"}, follow_redirects=False)
    assert r.status_code == 303
    s.expire_all()
    acc = s.get(SocialAccount, acc.id)
    assert acc.status == "registered" and acc.checklist["created"] and acc.checklist["avatar"]
    client.post("/data/metrics", data={f"f_{acc.id}": "120", f"v_{acc.id}": "3400"}, follow_redirects=False)
    s.expire_all()
    assert s.get(SocialAccount, acc.id).followers == 120 and s.query(AccountMetric).count() == 1
    client.post("/data/payout", data={"amount": "12,50", "marketplace": "clipster"}, follow_redirects=False)
    s.expire_all()
    assert s.query(LedgerEntry).filter(LedgerEntry.kind == "revenue").one().amount_usd == 12.5
    rows = {r["label"]: r for r in account_health(s)}
    assert "brak @nazwy" in rows["tiktok-1"]["flags"] and rows[acc.label]["status"] == "registered"
    assert client.get("/s/network").status_code == 200


def test_result_form_records_paid_and_rejection(s):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    from factory.models import ComplianceRule
    from factory.pipeline import mark_published, mark_submitted, plan_submissions
    c, clip = _published_setup(s)
    subs = plan_submissions(s, clip)
    mark_published(s, subs[0], "https://www.tiktok.com/@a/video/5")
    mark_submitted(s, subs[0])
    s.commit()
    client = TestClient(app)
    assert f"#{subs[0].id}" in client.get("/s/data").text
    client.post(f"/data/result/{subs[0].id}", data={"status": "approved", "eligible_views": "5000", "approved": "10",
                                                    "paid": "10"}, follow_redirects=False)
    s.expire_all()
    x = s.get(Submission, subs[0].id)
    assert x.status == "approved" and x.eligible_views == 5000 and x.earnings_paid_usd == 10
    assert s.query(LedgerEntry).filter(LedgerEntry.kind == "revenue").one().amount_usd == 10
    if len(subs) > 1:
        mark_published(s, subs[1], "https://www.youtube.com/shorts/x")
        mark_submitted(s, subs[1])
        s.commit()
        client.post(f"/data/result/{subs[1].id}", data={"status": "rejected", "category": "duration",
                                                        "reason": "must be under 30s"}, follow_redirects=False)
        s.expire_all()
        assert s.query(ComplianceRule).one().check == {"type": "max_duration", "value": 30.0}


def test_auto_migration_adds_missing_columns(tmp_path):
    import sqlite3
    from sqlalchemy import create_engine, inspect
    from factory import models
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE social_accounts (id INTEGER PRIMARY KEY, platform VARCHAR(32), label VARCHAR(64))")
    con.commit(); con.close()
    old = models.engine
    models.engine = create_engine(f"sqlite:///{db}")
    try:
        added = models.migrate()
        cols = {c["name"] for c in inspect(models.engine).get_columns("social_accounts")}
        assert "profile_url" in added[0] or "social_accounts.profile_url" in added
        assert {"profile_url", "checklist", "username"} <= cols
        assert models.migrate() == []
    finally:
        models.engine = old


def test_account_fit_prefers_matching_niche(s):
    from factory.accounts import account_fit
    c, _ = camp.upsert_campaign(s, _cd(external_id="pod", name="First Press Podcast", category="Podcasts",
                                       platforms=["tiktok"]))
    pod = SocialAccount(platform="tiktok", label="t-pod", niche="podcasts_business", language="en", status="active")
    gam = SocialAccount(platform="tiktok", label="t-gam", niche="gaming", language="en", status="active")
    assert account_fit(pod, c)[0] > account_fit(gam, c)[0] > 0


def test_posting_window(monkeypatch):
    import datetime as _dt
    from factory.accounts import into_window
    monkeypatch.setenv("OWNER_TIMEZONE", "Europe/Warsaw")
    monkeypatch.setenv("POST_WINDOW", "9-23")
    night = _dt.datetime(2026, 12, 10, 2, 0)          # 03:00 in Warsaw (UTC+1)
    assert into_window(night) == _dt.datetime(2026, 12, 10, 8, 0)   # 09:00 Warsaw
    late = _dt.datetime(2026, 12, 10, 22, 30)         # 23:30 Warsaw -> next morning
    assert into_window(late) == _dt.datetime(2026, 12, 11, 8, 0)
    day = _dt.datetime(2026, 12, 10, 14, 0)
    assert into_window(day) == day


def test_clips_spread_across_accounts_of_same_platform(s):
    from factory.models import Assignment
    from factory.pipeline import plan_submissions
    c, clip1 = _published_setup(s)
    tts = s.query(SocialAccount).filter(SocialAccount.platform == "tiktok").limit(2).all()
    for a in tts:
        a.status = "active"
    s.query(Assignment).delete()
    for a in tts:
        s.add(Assignment(campaign_id=c.id, account_id=a.id))
    s.flush()
    clip2 = Clip(campaign_id=c.id, source_id=clip1.source_id, status="qc_approved", path="/tmp/y.mp4",
                 qc_report={"decision": "ready"})
    s.add(clip2)
    s.flush()
    got = [plan_submissions(s, clip1)[0].account_id, plan_submissions(s, clip2)[0].account_id]
    assert sorted(got) == sorted(a.id for a in tts)       # one clip each, not both on the first account


def test_new_account_warmup_caps():
    import datetime as _dt
    from factory.accounts import daily_cap
    a = SocialAccount(platform="tiktok", label="w", daily_post_cap=3)
    a.created_on = now() - _dt.timedelta(days=1)
    assert daily_cap(a) == 1
    a.created_on = now() - _dt.timedelta(days=7)
    assert daily_cap(a) == 2
    a.created_on = now() - _dt.timedelta(days=30)
    assert daily_cap(a) == 3
    a.created_on = None
    assert daily_cap(a) == 3


def test_worker_lanes_and_heavy_stale_grace(s):
    import datetime as _dt
    enqueue(s, "produce_clip", {"campaign_id": 1, "source_id": 1})
    enqueue(s, "deadlines")
    s.commit()
    assert claim_next_job(s, "light").kind == "deadlines"
    assert claim_next_job(s, "light") is None
    heavy = claim_next_job(s, "heavy")
    assert heavy.kind == "produce_clip"
    heavy.locked_at = now() - _dt.timedelta(minutes=90)     # long render, worker still alive
    s.commit()
    assert recover_stale_jobs(s) == 0
    heavy.locked_at = now() - _dt.timedelta(hours=7)        # really abandoned
    s.commit()
    assert recover_stale_jobs(s) == 1


def test_one_click_account_wizard(s):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    seed(s)
    s.commit()
    client = TestClient(app)
    assert "Załóż konto jednym kliknięciem" in client.get("/s/account_factory").text
    r = client.post("/af/quick/tiktok", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/af/wizard/")
    page = client.get(r.headers["location"]).text
    assert "https://www.tiktok.com/signup" in page and "Kopiuj" in page and "Pobierz avatar" in page
    again = client.post("/af/quick/tiktok", follow_redirects=False)          # reuses the same planned account
    assert again.headers["location"] == r.headers["location"]
    aid = int(r.headers["location"].rsplit("/", 1)[1])
    client.post(f"/data/account/{aid}", data={"username": "@cutsdaily", "ck_created": "1", "ck_avatar": "1",
                                              "ck_bio": "1"}, follow_redirects=False)
    s.expire_all()
    acc = s.get(SocialAccount, aid)
    assert acc.status == "registered" and acc.username == "cutsdaily"
    assert client.post("/af/quick/myspace", follow_redirects=False).status_code == 303


def test_start_checklist_is_home_and_ticks(s, monkeypatch):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    seed(s)
    s.commit()
    client = TestClient(app)
    home = client.get("/").text
    assert "Start fabryki" in home and "Następny krok" in home
    monkeypatch.setenv("CRAYO_API_KEY", "crayo_sk_x")
    page = client.get("/s/start").text
    assert "crayo_sk_x" not in page
    from factory.dashboard.data_page import start_steps
    assert next(x for x in start_steps() if x["title"] == "Klucz Crayo")["done"]


def test_transcript_reused_for_identical_file(s):
    from factory.production import transcribe
    a = SourceAsset(path="/x/a.mp4", rights="brief u", sha256="abc", transcript={"words": [{"w": "hi", "s": 0, "e": 1, "p": 1}]})
    b = SourceAsset(path="/x/b.mp4", rights="brief v", sha256="abc", transcript={})
    s.add_all([a, b])
    s.flush()
    t = transcribe(s, b)                 # would need the Whisper model if not reused
    assert t["words"][0]["w"] == "hi" and t["reused_from"] == a.id


def test_heavy_workers_setting(monkeypatch):
    from factory.cli import heavy_workers
    monkeypatch.setenv("HEAVY_WORKERS", "3")
    assert heavy_workers() == 3
    monkeypatch.delenv("HEAVY_WORKERS")
    assert 1 <= heavy_workers() <= 3


def test_light_lane_can_write_while_heavy_holds_session(s):
    """A long production must not block other threads' writes (SQLite write lock released per clip)."""
    import threading
    from factory.ops import session as new_session
    c, _ = camp.upsert_campaign(s, _cd(external_id="lock"))
    src = SourceAsset(campaign_id=c.id, path="/x.mp4", rights="brief rights note")
    s.add(src)
    s.commit()
    clip = Clip(campaign_id=c.id, source_id=src.id, status="in_production")
    s.add(clip)
    s.commit()                      # what produce_local now does before rendering
    errors = []

    def other_lane():
        try:
            with new_session() as s2:
                enqueue(s2, "deadlines")
        except Exception as e:      # noqa: BLE001
            errors.append(e)
    t = threading.Thread(target=other_lane)
    t.start(); t.join(20)
    assert not errors


def test_selection_capacity_scales_with_accounts(s, monkeypatch):
    from factory.manager import selection_capacity
    seed(s)
    assert selection_capacity(s) == 2                     # no named accounts yet
    for i, a in enumerate(s.query(SocialAccount).all()):
        a.username, a.status = f"acc{i}", "active"
    s.flush()
    assert selection_capacity(s) == 2 + 11 // 3
    monkeypatch.setenv("MAX_SELECTED", "9")
    assert selection_capacity(s) == 9


def test_retire_underperforming_campaign(s):
    import datetime as _dt
    from factory.manager import retire_campaigns
    from factory.models import Assignment
    from factory.pipeline import plan_submissions
    c, clip = _published_setup(s)
    c.selected = True
    subs = plan_submissions(s, clip)
    for x in subs:
        x.status = "rejected"
    for i in range(5 - len(subs)):
        extra = Clip(campaign_id=c.id, source_id=clip.source_id, status="published")
        s.add(extra); s.flush()
        s.add(Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=extra.id,
                         account_id=subs[0].account_id, platform="tiktok", status="rejected"))
    s.flush()
    assert c.id in retire_campaigns(s)
    assert not c.selected and "odrzuconych" in c.raw["retired_reason"]
    assert s.query(Assignment).filter(Assignment.campaign_id == c.id, Assignment.active).count() == 0


def test_retire_campaign_without_source_after_3_days(s):
    import datetime as _dt
    from factory.manager import retire_campaigns
    c, _ = camp.upsert_campaign(s, _cd(external_id="nosrc"))
    c.selected = True
    c.raw = {"selected_at": (now() - _dt.timedelta(days=4)).isoformat()}
    s.flush()
    assert c.id in retire_campaigns(s) and "materiału" in c.raw["retired_reason"]


def test_learned_priors_shrink_toward_global(s):
    from factory.campaigns import SCENARIOS, views_prior
    c, clip = _published_setup(s)
    base = views_prior(s, c)
    assert base["expected"][0] == SCENARIOS["expected"][0]
    from factory.pipeline import plan_submissions
    sub = plan_submissions(s, clip)[0]
    sub.published_at, sub.views, sub.eligible_views, sub.status = now(), 900_000, 900_000, "approved"
    s.flush()
    one = views_prior(s, c)["expected"][0]
    assert SCENARIOS["expected"][0] < one < 15_000       # one viral post moves the forecast only a little


def test_realized_earnings_raise_score(s):
    from factory.pipeline import plan_submissions
    seed(s)
    c, clip = _published_setup(s)
    camp.rescore_all(s)
    before = c.score_breakdown["expected_value"]
    for i in range(6):
        k = Clip(campaign_id=c.id, source_id=clip.source_id, status="published"); s.add(k); s.flush()
        s.add(Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=k.id, account_id=1, platform="tiktok",
                         status="paid", published_at=now(), earnings_paid_usd=40.0, views=20000, eligible_views=20000))
    s.flush()
    camp.rescore_all(s)
    assert c.score_breakdown["expected_value"] >= before


def test_consistent_results_move_forecast(s):
    from factory.campaigns import SCENARIOS, views_prior
    c, clip = _published_setup(s)
    for i in range(20):
        k = Clip(campaign_id=c.id, source_id=clip.source_id, status="published"); s.add(k); s.flush()
        s.add(Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=k.id, account_id=1, platform="tiktok",
                         status="approved", published_at=now(), views=20000))
    s.flush()
    assert views_prior(s, c)["expected"][0] > 3 * SCENARIOS["expected"][0]


def test_value_based_account_allocation(s):
    from factory.accounts import assign_accounts, expected_value_per_post, platform_cpm
    c, _ = camp.upsert_campaign(s, _cd(external_id="pp", platforms=["tiktok", "youtube"], cpm_usd=1.0,
                                       raw={"detail": {"payoutModel": [{"platform": "tiktok", "rate": 100},
                                                                       {"platform": "youtube", "rate": 300}]}}))
    assert platform_cpm(c, "youtube") == 3.0 and platform_cpm(c, "tiktok") == 1.0
    yt = SocialAccount(platform="youtube", label="yt-x", username="y", status="active", language="en")
    tt = SocialAccount(platform="tiktok", label="tt-x", username="t", status="active", language="en")
    strong = SocialAccount(platform="tiktok", label="tt-strong", username="ts", status="active", language="en",
                           avg_views=60_000)
    s.add_all([yt, tt, strong]); s.flush()
    assert expected_value_per_post(s, yt, c) > expected_value_per_post(s, tt, c)
    assert expected_value_per_post(s, strong, c) > expected_value_per_post(s, tt, c)
    chosen = {s.get(SocialAccount, x.account_id).label for x in assign_accounts(s, c)}
    assert "tt-strong" in chosen and "yt-x" in chosen


def test_maintenance_prunes_files_and_rows(s, tmp_path):
    import datetime as _dt
    from factory.config import settings
    from factory.maintenance import prune
    from factory.models import AuditLog
    old = now() - _dt.timedelta(days=100)
    c, _ = camp.upsert_campaign(s, _cd(external_id="mnt", status="closed"))
    f = settings.data_dir / "inbox" / "old_src.mp4"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"x" * 2048)
    outside = tmp_path / "keep.mp4"; outside.write_bytes(b"y")
    s.add(SourceAsset(campaign_id=c.id, path=str(f), rights="brief rights note", created_at=old))
    s.add(SourceAsset(campaign_id=c.id, path=str(outside), rights="brief rights note", created_at=old))
    s.add(AuditLog(actor="t", action="x", at=old))
    s.add(Job(kind="x", status="done", finished_at=old))
    s.flush()
    out = prune(s)
    assert not f.exists() and outside.exists()                # never deletes outside the data folder
    assert out["sources_removed"] >= 1 and out["audit_rows"] >= 1 and out["job_rows"] >= 1


def test_watchdog_alerts_once(s):
    import datetime as _dt
    from factory.maintenance import watchdog
    for _ in range(6):
        s.add(Job(kind="x", status="failed", finished_at=now(), created_at=now() - _dt.timedelta(hours=10)))
    s.flush()
    problems = watchdog(s)
    assert any("nieudanych" in p for p in problems) and any("wyszukiwanie" in p for p in problems)


def test_backup_offsite_copy(tmp_path, monkeypatch):
    from factory.maintenance import copy_backup_offsite
    src = tmp_path / "factory-20261211-000000.db"; src.write_bytes(b"db")
    assert copy_backup_offsite(src) is None
    monkeypatch.setenv("BACKUP_COPY_DIR", str(tmp_path / "drive"))
    assert copy_backup_offsite(src).read_bytes() == b"db"


def test_production_paused_when_publish_backlog_full(s, monkeypatch):
    from factory.manager import h_produce
    from factory.ops import RetryLater
    monkeypatch.setenv("PUBLISH_BACKLOG_LIMIT", "5")
    c, clip = _published_setup(s)
    for a in s.query(SocialAccount):          # tiny network: the configured limit applies, not network capacity
        a.status = "paused"
    for i in range(5):
        s.add(Submission(campaign_id=c.id, marketplace=c.marketplace, clip_id=clip.id, account_id=i + 1,
                         platform=f"p{i}", status="ready_to_publish"))
    s.flush()
    job = Job(kind="produce_clip", payload={"campaign_id": c.id, "source_id": clip.source_id})
    with pytest.raises(RetryLater):
        h_produce(s, job)


def test_stale_posts_expire_and_todo_sorted(s):
    import datetime as _dt
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    from factory.manager import expire_stale_posts
    from factory.pipeline import plan_submissions
    c, clip = _published_setup(s)
    subs = plan_submissions(s, clip)
    subs[0].created_at = now() - _dt.timedelta(days=6)
    s.flush()
    assert expire_stale_posts(s) == 1 and subs[0].status == "planned"
    s.commit()
    assert TestClient(app).get("/s/todo").status_code == 200


def test_concluded_experiment_changes_production_defaults(s):
    from factory.growth import evaluate_experiments, seed_experiments
    from factory.ops import get_flag
    from factory.production import DURATION_PREFS, Moment, detect_moments
    seed_experiments(s)
    s.flush()
    b = {"duration": {"20-35s": {"n": 12, "median_views": 9000, "enough_data": True},
                      "50s+": {"n": 11, "median_views": 2000, "enough_data": True}}}
    evaluate_experiments(s, b)
    assert get_flag(s, "pref_duration") == "20-35s"
    words = [{"w": w, "s": i * 0.4, "e": i * 0.4 + 0.3, "p": 0.9} for i, w in
             enumerate(("Why does this work? " + "It is simple and you learn the rule. " * 30).split())]
    src = SourceAsset(path="/dev/null", rights="x", transcript={"words": words})
    ms = detect_moments(src, None, n=2, prefs={"duration": "20-35s"})
    lo, hi = DURATION_PREFS["20-35s"]
    assert ms and all(lo - 1 <= m.end - m.start <= hi + 1 for m in ms)


def test_sitemap_index_is_followed():
    from factory.marketplaces.content_rewards import ContentRewardsAdapter

    class FakeResp:
        def __init__(self, text): self.text = text

    idx = ('<?xml version="1.0"?><sitemapindex><sitemap><loc>https://contentrewards.com/sitemap-pages.xml</loc></sitemap>'
           '<sitemap><loc>https://contentrewards.com/sitemap-campaigns.xml</loc></sitemap></sitemapindex>')
    camps = ('<urlset><url><loc>https://contentrewards.com/c/campaigns/000c62fd-0761-40d7-bb07-b828fddf80b8</loc>'
             '<lastmod>2026-12-09T22:01:32.482Z</lastmod></url></urlset>')
    a = ContentRewardsAdapter()
    a._get = lambda url, **kw: FakeResp(idx if url.endswith("/sitemap.xml") else camps)
    assert a.sitemap() == [("000c62fd-0761-40d7-bb07-b828fddf80b8", "2026-12-09T22:01:32.482Z")]


def test_vyro_board_new_layout():
    md = ("[GOOD DEED ENTERTAINMENT, LLC5h agoPer View\n\nThe Christmas Writer Promo\n\nThe Christmas Writer Promo\n\n"
          "$1,050\n\nPer 1M Views](https://vyro.com/campaigns/the-christmas-writer-promo-Hynuikn8)\n\n"
          "[MrBeast13d agoPer ViewLocked for new posts\n\nDrive Around Earth\n\nDrive Around Earth\n\n$1,000\n\n"
          "Per 1M Views](https://vyro.com/campaigns/drive-Ze_k_l1-)\n\n"
          "[Vyro for Vyro3d agoPer View\n\nMake UGC for Vyro\n\nMake UGC for Vyro\n\n$2,500\n\nPer 1M Views]"
          "(https://vyro.com/campaigns/make-ugc-for-vyro-vVl-cw0F)")
    out = parse_board(md)
    assert [(c.brand, c.name, c.cpm_usd, c.status) for c in out[:2]] == [
        ("GOOD DEED ENTERTAINMENT, LLC", "The Christmas Writer Promo", 1.05, "active"),
        ("MrBeast", "Drive Around Earth", 1.0, "locked")]
    assert out[2].raw["content_types"] == ["ugc"]


def test_crayo_used_only_when_it_pays(s, monkeypatch):
    from factory.pipeline import crayo_allowed, crayo_worth_it
    c, _ = camp.upsert_campaign(s, _cd(external_id="roi", cpm_usd=0.3))
    camp.rescore_all(s)
    assert crayo_worth_it(c)[0]                               # unknown credit price -> no ROI gate
    monkeypatch.setenv("CRAYO_USD_PER_EXPORT_CREDIT", "0.05")  # 60 s clip = $3
    ok, why = crayo_worth_it(c)
    assert not ok and "Crayo cost" in why
    monkeypatch.setenv("CRAYO_API_KEY", "crayo_sk_x")
    assert crayo_allowed(s, 2, c)[0] is False


def test_telegram_tasks_command(s):
    from factory.pipeline import plan_submissions
    from factory.telegram_bot import handle_text
    c, clip = _published_setup(s)
    plan_submissions(s, clip)
    s.commit()
    out = handle_text("/zadania", "4242")
    assert "PUBLIKUJ #" in out


def test_deadline_reminders_not_spammed(s):
    import datetime as _dt
    from factory.models import AuditLog
    from factory.pipeline import check_deadlines, mark_published, plan_submissions
    c, clip = _published_setup(s)
    sub = plan_submissions(s, clip)[0]
    mark_published(s, sub, "https://www.tiktok.com/@a/video/77")
    sub.submission_deadline_at = now() + _dt.timedelta(hours=5)
    s.flush()
    sent = [check_deadlines(s) for _ in range(4)]
    assert sent == [1, 0, 0, 0]
    sub.submission_deadline_at = now() + _dt.timedelta(minutes=30)
    s.flush()
    assert check_deadlines(s) == 1 and check_deadlines(s) == 0


def test_metrics_refresh_cadence(s):
    import datetime as _dt
    from factory.models import MetricSnapshot
    from factory.pipeline import metrics_due
    from factory.pipeline import plan_submissions
    c, clip = _published_setup(s)
    sub = plan_submissions(s, clip)[0]
    sub.published_at = now() - _dt.timedelta(days=1)
    s.flush()
    assert metrics_due(s, sub)
    s.add(MetricSnapshot(submission_id=sub.id, source="t", observed_at=now() - _dt.timedelta(hours=2)))
    s.flush()
    assert not metrics_due(s, sub)                                 # 2 h ago, young post -> wait for 6 h
    sub.published_at = now() - _dt.timedelta(days=40)
    assert not metrics_due(s, sub)                                 # past the earning window


def test_source_window_from_brief_and_form():
    assert camp.extract_window("Any footage from 2:56:29 until the end of stream is acceptable.") == [10589.0, None]
    assert camp.extract_window("Clip only between 10:00 and 45:30 of the podcast") == [600.0, 2730.0]
    assert camp.extract_window("Clip anything you like") is None
    assert camp.parse_window("2:56:29-") == [10589.0, None]
    assert camp.parse_window("10:00-45:30") == [600.0, 2730.0]
    assert camp.fmt_window([10589.0, None]) == "2:56:29-"


def test_upsert_keeps_our_raw_keys(s):
    c, _ = camp.upsert_campaign(s, _cd(external_id="rk"))
    c.raw = {**c.raw, "selected_at": "2026-12-01T00:00:00", "retired_at": "2026-12-02T00:00:00"}
    camp.upsert_campaign(s, _cd(external_id="rk", raw={"detail": {"x": 1}}))
    assert c.raw["selected_at"] and c.raw["retired_at"] and c.raw["detail"] == {"x": 1}


def test_owner_rule_confirmation_survives_discovery(s):
    c, _ = camp.upsert_campaign(s, _cd(external_id="bc"))
    c.brief_complete, c.required_hashtags = True, ["#mine"]
    camp.upsert_campaign(s, _cd(external_id="bc", brief_complete=False))
    assert c.brief_complete and c.required_hashtags == ["#mine"]


def test_bad_inbox_file_does_not_block_others(s, tmp_path):
    import subprocess
    from factory.config import settings
    from factory.manager import h_inbox
    c, _ = camp.upsert_campaign(s, _cd(external_id="inb"))
    s.commit()
    d = settings.data_dir / "inbox" / str(c.id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "a_broken.mp4").write_bytes(b"\x00" * 100)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:d=2", "-c:v", "libx264",
                    "-preset", "ultrafast", str(d / "b_good.mp4")], check=True)
    out = h_inbox(s, None)
    assert out["ingested"] == 1
    assert (d / "odrzucone" / "a_broken.mp4").exists() and (d / "ingested" / "b_good.mp4").exists()


def test_metrics_stop_on_crayo_auth_error(s, monkeypatch):
    from factory import crayo, pipeline
    from factory.pipeline import mark_published, plan_submissions
    monkeypatch.setenv("CRAYO_API_KEY", "crayo_sk_bad")
    calls = {"n": 0}

    class FakeClient:
        def post_stats(self, platform, url):
            calls["n"] += 1
            raise crayo.CrayoError(401, "unauthorized", "bad key")
    monkeypatch.setattr(crayo, "CrayoClient", FakeClient)
    c, clip = _published_setup(s)
    for i, x in enumerate(plan_submissions(s, clip)):
        mark_published(s, x, f"https://www.tiktok.com/@a/video/{900 + i}")
    s.flush()
    pipeline.refresh_metrics(s)
    assert calls["n"] == 1


def test_crayo_paused_after_credit_error(s, monkeypatch):
    from factory import crayo, pipeline, production
    from factory.pipeline import crayo_allowed
    monkeypatch.setenv("CRAYO_API_KEY", "crayo_sk_x")
    c, clip = _published_setup(s)
    c.status = "active"
    src = s.get(SourceAsset, clip.source_id)

    def boom(*a, **k):
        raise crayo.CrayoError(402, "insufficient_credits", "no credits")
    monkeypatch.setattr(pipeline, "produce_crayo", boom)
    monkeypatch.setattr(production, "produce_local", lambda *a, **k: [])
    assert crayo_allowed(s, 2, c)[0]
    pipeline.produce(s, c.id, src.id, 2)
    ok, why = crayo_allowed(s, 2, c)
    assert not ok and "paused" in why


def test_dashboard_auth_local_vs_remote(monkeypatch):
    from fastapi.testclient import TestClient
    from factory.dashboard.app import app
    monkeypatch.setenv("DASHBOARD_TOKEN", "change-me-long-random")       # placeholder from an old template
    assert TestClient(app).get("/s/start").status_code == 200            # own PC: no token needed
    remote = TestClient(app, client=("203.0.113.5", 5000))
    assert remote.get("/s/start").status_code == 403                     # placeholder is not a real token
    monkeypatch.setenv("DASHBOARD_TOKEN", "s3cret-real-token-value")
    assert remote.get("/s/start").status_code == 401
    assert remote.get("/s/start?token=s3cret-real-token-value").status_code == 200
    proxied = TestClient(app, headers={"x-forwarded-for": "203.0.113.9"})
    assert proxied.get("/s/start").status_code == 401                    # behind a reverse proxy -> token


def test_ffmpeg_found_outside_path(monkeypatch, tmp_path):
    import os
    from factory.config import ensure_ffmpeg_on_path
    exe = tmp_path / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    exe.write_text("#!/bin/sh\n"); exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "nothing-here"))
    monkeypatch.setenv("FFMPEG_DIR", str(tmp_path))
    assert ensure_ffmpeg_on_path() == str(exe)
    assert os.environ["PATH"].startswith(str(tmp_path))


def test_integration_status_written_to_data(s):
    from factory.config import settings
    from factory.integrations import seed, write_status_md
    seed(s)
    write_status_md(s)
    assert (settings.data_dir / "INTEGRATION_STATUS.md").exists()
