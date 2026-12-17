"""Opt-in live checks with public examples. No account, secrets, submission or purchase."""

import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile


def require(condition, message):
    if not condition:
        raise SystemExit("FAILED " + message)


def verify(skill, work):
    def read(*args):
        # Only anonymous discovery, estimates and a review of an unavailable free route.
        if args[0] not in ("matrix", "quote", "plan") and args[:3] != ("--tier", "free", "search") and (
                args[0] != "search" or "--quote-gaps" not in args):
            raise ValueError("Unexpected command")
        if set(args) & {"--max-credits", "--fill-gaps", "--confirm", "--accept-tinyfish-charges",
                       "--check-reuse", "--base-url"}:
            raise ValueError("Unexpected spending, account or endpoint option")
        proc = subprocess.run(
            [sys.executable, "-IB", str(skill / "scripts/run.py"), *args],
            cwd=work, capture_output=True, text=True, timeout=45,
            env={"HOME": str(work), "PATH": os.defpath, "LANG": "en_US.UTF-8",
                 "YICHEN_DISABLE_LOCAL_EXT": "1", "YICHEN_RESEARCH_STATE_DIR": str(work / "state")})
        require(proc.returncode == 0 or (args[0] == "--tier" and proc.returncode == 2),
                f"{args[0]} exit {proc.returncode} {proc.stdout[:160]} {proc.stderr[:160]}")
        value = json.loads(proc.stdout)
        require(not value.get("submitted") and not value.get("charged_credits"), "unexpected purchase")
        return value

    matrix = read("matrix", "--live", "--rates")
    platforms = matrix["platforms"]
    counts = dict(search_accounts=14, search_posts=16, profile=16, account_posts=16, collection=4,
                  post=16, comments=16, transcript=16, trending=10)
    require(len(platforms) == 16 and set(matrix["products"]) == set(counts), "platform or product drift")
    for product, expected in counts.items():
        cells = [p["products"][product] for p in platforms.values()]
        actual = sum(c["paid"] == "available" for c in cells)
        require(actual == expected and all(bool(c.get("rate")) == (c["paid"] == "available") for c in cells),
                f"{product} has {actual} available, expected {expected}. Check rate coverage.")
    print(f"16 x 9 products, {sum(counts.values())} available rates")

    def rate(platform, product):
        return platforms[platform]["products"][product]["rate"]

    for platform, product, action, target, options in [
        ("kuaishou", "profile", "profile", "https://www.kuaishou.com/profile/3x4sm73aye7jq7i", ["--no-posts"]),
        ("wechat", "account_posts", "profile", "wechat_mp:gh_example", ["--history-only", "--limit", "20"]),
        ("youtube", "search_posts", "search", "youtube:3blue1brown", ["--limit", "2"]),
        ("tiktok", "comments", "comments", "https://www.tiktok.com/@crumbl/video/7711421287968673037",
         ["--limit", "20"]),
        ("youtube", "post", "post", "https://youtu.be/dQw4w9WgXcQ", []),
    ]:
        q = read("quote", "--action", action, "--target", target, *options)
        unit = "directory_credits" if "--history-only" in options else "credits"
        require(q["valid_items"] == 1 and q["requested_products"] == [product] and
                q["estimated_credits"] == rate(platform, product)[unit], f"{platform} {product} price or scope")
        print(platform, product, q["estimated_credits"])

    for platform, url in [("youtube", "https://youtu.be/dQw4w9WgXcQ"),
                          ("wechat_channels", "https://weixin.qq.com/sph/AwsGU4v7Fd")]:
        options = ("quote", "--action", "post", "--target", url, "--include-transcript")
        t = rate(platform, "transcript")
        q = read(*options)
        require(q.get("status") == "needs_transcript_budget" and q["submitted"] is False
                and not q.get("confirmation") and q["valid_items"] == 1
                and q["estimated_credits"] == t["post_credits"] + t["subtitle_addon_credits"]
                and q["transcript_pricing"]["speech_to_text_per_minute_credits"] == t["stt_per_minute_credits"],
                f"{platform} metered transcript quote")
        cap = 6135
        capped = read(*options, "--transcript-budget-credits", str(cap))
        require(capped["max_total_credits_paid_tier"] == cap
                and capped["transcript_pricing"]["transcript_budget_credits"] == cap
                and capped["transcript_pricing"]["paid_billing_mode"] == "capped", f"{platform} cap")
        print(platform, "transcript hold", q["estimated_credits"], "requote cap", cap)

    for platform, product, options in [
        ("xiaohongshu", "search_accounts", ["--query", "coffee", "--limit", "40"]),
        ("facebook", "search_accounts", ["--query", "coffee", "--limit", "40"]),
        ("douyin", "trending", []),
        ("youtube", "collection", ["--query", "PLZHQObOWTQDNU6R1_67000Dx_ZCJB-3pi"]),
    ]:
        plan = read("plan", "--platform", platform, "--goal", product, *options)
        unit = rate(platform, product)
        steps = plan["steps"]
        if product == "search_accounts":
            require(plan["effective_limit"] == unit["max_items"] == 40
                    and steps[0]["billing_basis"] == unit["billing_basis"] == "searched_units"
                    and steps[0]["billing_unit_items"] == unit["items_per_block"] == 20, platform + " blocks")
        blocks = 2 if product == "search_accounts" else 1
        require(plan["status"] == "ready" and plan["step_products"] == [product]
                and plan["reserved_credits"] == blocks * unit["credits"], f"{platform} {product} plan")
        print(platform, product, plan["reserved_credits"])

    search = ("search", "--query", "xiaohongshu:咖啡", "--search-type", "accounts", "--limit", "40")
    review = read("--tier", "free", *search, "--review-gaps")
    quote = read(*search, "--quote-gaps", review["follow_up"]["plan"])
    require(quote["submitted"] is False and quote["charged_credits"] == 0 and quote.get("confirmation")
            and quote["ceiling_credits"] == 2 * rate("xiaohongshu", "search_accounts")["credits"],
            "account supplement quote")
    print("Free review to anonymous supplement quote OK. No orders submitted.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skill-dir", type=Path, help="Check an installed Skill instead of the checkout")
    args = parser.parse_args()
    package = runpy.run_path(str(Path(__file__).with_name("package_skill.py")))
    if not args.skill_dir:
        require(not package["skill_drift"](), "rebuild the bundled Skill before testing")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # Keep the entry point away from checkout/src so the bundled runtime is exercised.
        staged = root / "yichen-research"
        shutil.copytree(args.skill_dir or package["SKILL"], staged, ignore=shutil.ignore_patterns("__pycache__"))
        verify(staged, root)
