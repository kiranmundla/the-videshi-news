"""x_errors.py — error classification for the X (Twitter) posting scripts.

Kept as a tiny pure module so x-autopost.py's fail-fast behaviour can be
unit-tested without importing that top-level script (which loads env
files and fetches articles at import time).
"""

# Distinct exit code for "X credits depleted — run aborted on purpose".
# Not 0 (the run did NOT complete), not 1 (not a crash), not 124 (not a
# cron timeout kill). Callers/cron can key on 4 = money, top up X credits.
EXIT_CREDITS_DEPLETED = 4


def is_credits_depleted_error(exc) -> bool:
    """True only for X API HTTP 402 / Payment Required (credits depleted).

    Deliberately narrow: 429s, network errors and per-post content
    errors must NOT match — those keep their existing per-post handling
    in x-autopost.py. Matches on, in order:
      1. an HTTP status code of 402 on the exception or its response;
      2. the phrases "payment required", "credits depleted" or
         "creditsdepleted" in the message;
      3. "402" together with "credit" in the message (tweepy's
         HTTPException stringifies as "402 Payment Required ...").
    """
    if exc is None:
        return False
    for obj in (exc, getattr(exc, "response", None)):
        status = getattr(obj, "status_code", None)
        if status == 402:
            return True
    text = str(exc).lower()
    if "payment required" in text or "credits depleted" in text \
            or "creditsdepleted" in text.replace(" ", ""):
        return True
    if "credit" in text and "deplet" in text:
        return True
    return "402" in text and "credit" in text
