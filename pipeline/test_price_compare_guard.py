"""Tests: price_compare guard (defect #57).

article-polish.to_renderable_cards maps polish stat_grid/comparison
cards onto type "price_compare" (the only table shape ArticlePage
renders), so every stat/highlight Item/Value table persisted as a
"price comparison" — earnings metrics, match scores, ceasefire
schedules — and rendered with PriceCompareTable's money framing.
guard_price_compare_cards runs in the polish flow after conversion:
a price_compare card survives only when it genuinely compares
prices (price values in >= half the non-label cells, plus a
multi-option layout or a price-cued title); the rest are retyped
to "checklist" (the renderable stat/highlight type) with title,
labels and values preserved verbatim.

Run: python3 test_price_compare_guard.py  (exit 0 = all pass)
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


polish = load("article_polish", "article-polish.py")
gate = load("content_gate", "content_gate.py")

fails = 0
total = 0


def check(name, cond):
    global fails, total
    total += 1
    if cond:
        print(f"  ok {total}: {name}")
    else:
        fails += 1
        print(f"  FAIL {total}: {name}")


BASE = {"headline": "Test", "body": "<p>Body text.</p>", "sources": []}

# 1. The Dec 15 defect shape: polish stat_grid of earnings metrics,
#    converted to an Item/Value price_compare — must be retyped even
#    though every value carries a $ (they are statistics, not prices,
#    and the title announces no price card).
stat_cards = polish.to_renderable_cards([
    {"card_type": "stat_grid", "card_title": "Key Financial Metrics",
     "items": [{"label": "Quarterly Revenue", "value": "$6.87 billion"},
               {"label": "Non-GAAP EPS", "value": "$2.04"},
               {"label": "Year-over-Year Growth", "value": "38%"}]}])
check("stat_grid converts to one card", len(stat_cards) == 1
      and stat_cards[0]["type"] == "price_compare")
out, retyped = polish.guard_price_compare_cards(stat_cards)
check("earnings stat card retyped", retyped == ["Key Financial Metrics"])
check("retyped card is checklist", out[0]["type"] == "checklist")
check("title preserved", out[0]["title"] == "Key Financial Metrics")
check("labels/values preserved verbatim",
      out[0]["items"][0] == {"text": "Quarterly Revenue",
                             "note": "$6.87 billion"}
      and out[0]["items"][2] == {"text": "Year-over-Year Growth",
                                 "note": "38%"})

# 2. A no-price stat table (match score) is retyped.
out, retyped = polish.guard_price_compare_cards([
    {"type": "price_compare", "title": "Match Score After Game 11",
     "headers": ["Item", "Value"],
     "rows": [["Gukesh", "5.5"], ["Opponent", "5.5"]]}])
check("match-score card retyped", retyped == ["Match Score After Game 11"]
      and out[0]["type"] == "checklist")

# 3. A genuine multi-option price comparison survives.
fare = {"type": "price_compare", "title": "Savings Breakdown",
        "headers": ["Item", "Regular Fare", "Student Fare"],
        "rows": [["Base fare", "$1,200", "$1,080"],
                 ["Change fee", "$150", "Free"]],
        "highlight_row": 1}
out, retyped = polish.guard_price_compare_cards([fare])
check("fare comparison kept", retyped == [] and out[0] is fare)

# 4. A genuine 2-column price card (title announces it) survives.
starlink = {"type": "price_compare", "title": "Starlink Price Increase",
            "headers": ["Item", "Value"],
            "rows": [["New Monthly Price", "$120"],
                     ["Old Monthly Price", "$110"]]}
out, retyped = polish.guard_price_compare_cards([starlink])
check("2-col price-cued card kept", retyped == [] and out[0] is starlink)

# 5. "Rates" that are statistics (repo rate) do not pass as prices.
repo = {"type": "price_compare", "title": "Monetary Policy Key Rates",
        "headers": ["Item", "Value"],
        "rows": [["Repo rate", "6.0%"], ["Reverse repo", "3.35%"]]}
out, retyped = polish.guard_price_compare_cards([repo])
check("repo-rate card retyped", retyped == ["Monetary Policy Key Rates"])

# 6. Non-price_compare cards pass through untouched.
kd = {"type": "key_dates", "title": "Key Dates",
      "dates": [{"date": "Dec 20", "event": "Hearing"}]}
out, retyped = polish.guard_price_compare_cards([kd])
check("other types untouched", retyped == [] and out[0] is kd)

# 7. Everything the guard emits passes the content gate's
#    renderable-type check.
mixed = stat_cards + [fare, starlink, repo, kd]
out, _ = polish.guard_price_compare_cards(mixed)
f = gate.check_unrenderable_data_cards({**BASE, "data_cards": out})
check("guard output is fully renderable", f == [])

print(f"\n{total - fails}/{total} passed")
sys.exit(1 if fails else 0)
