"""Run-budget pacing for x-autopost.py (pure logic, tested directly).

The cron wrapper runs x-autopost.py under `timeout 1500`. A run
whose posts + 30s inter-post pacing sleeps exceed 1500s is killed
MID-SLEEP (2026-12-07 run log: "Waiting 30s..." -> EXIT 124): the
sleep is truncated, the summary never prints, and the rest of the
queue is stranded until the next run with no record of where the
run stopped.

The autopost therefore keeps its OWN budget, safely inside the
wrapper's: before each pacing sleep it asks should_stop_for_budget
whether the sleep plus one more post still fits. When it no longer
fits, the run stops cleanly BEFORE the sleep — every sleep that
starts runs its full 30 seconds, the summary prints, and unposted
articles stay untweeted for the next run. Nothing about spend
policy or the link throttle lives here; this is wall-clock only.
"""

# The wrapper kills the run at 1500s; the run's own budget leaves
# 120s of headroom for the summary write and process teardown.
RUN_BUDGET_S = 1380
# The designed inter-post pacing sleep (x-autopost.py).
SLEEP_S = 30
# Conservative allowance for one post's work (card generation,
# image uploads through the proxy — a single upload timeout is
# 60s — and the create_tweet call itself).
POST_ALLOWANCE_S = 120


def should_stop_for_budget(elapsed_s, budget_s=RUN_BUDGET_S,
                           sleep_s=SLEEP_S,
                           post_allowance_s=POST_ALLOWANCE_S):
    """True when starting another post cycle (pacing sleep + one
    post's work) would overrun the run budget — i.e. the run should
    stop BEFORE the sleep rather than be killed during it."""
    return elapsed_s + sleep_s + post_allowance_s > budget_s
