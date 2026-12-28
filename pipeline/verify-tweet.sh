#!/bin/bash
# Verify a tweet ID exists and return its data
# Usage: verify-tweet.sh TWEET_ID
# Returns: exit 0 + VALID line if data available; exit 1 otherwise.
#
# Outcomes:
#   VALID|@user|photos=N|videos=N|<text>  — tweet data fetched (react-tweet)
#   EXISTS_NO_DATA — tweet proven to exist (X oEmbed 200) but no data
#                    available. NOT a deletion: callers must treat this as
#                    unverified, never as not-found. (Health: no auto-removal.
#                    Enrich: requires VALID, so no promotion.)
#   NOT_FOUND      — tweet proven deleted/nonexistent (X oEmbed 404). This
#                    is the ONLY outcome that may be treated as deletion.
#   ERROR          — verification itself failed; treat as unverified.
#
# Why the oEmbed cross-check exists (2026-12-28): the react-tweet demo
# endpoint proxies X's syndication API, which X degraded — it returns no
# data for tweets that demonstrably exist. The old script mapped that
# silence to NOT_FOUND, and videshi-health's fix mode stripped live embeds
# on the strength of it (5 published articles lost X embeds, all alive).

TWEET_ID="$1"
if [ -z "$TWEET_ID" ]; then
  echo "Usage: verify-tweet.sh TWEET_ID" >&2
  exit 1
fi

# --max-time 15: the egress proxy occasionally blackholes instead of refusing,
# which would hang curl forever. The parent (videshi-health.py _verify) kills
# the bash wrapper at 20s, but the orphaned curl grandchild would then run
# forever, leaking processes. Fail fast instead; ERROR output is handled.
RESPONSE=$(curl -s --max-time 15 "https://react-tweet.vercel.app/api/tweet/$TWEET_ID" 2>/dev/null)
HAS_DATA=$(echo "$RESPONSE" | python3 -c "
import json, sys
try:
    d = json.load(sys.stdin)
    if d.get('data') is not None:
        text = d['data'].get('text','')[:100]
        user = d['data'].get('user',{}).get('screen_name','?')
        photos = len([m for m in d['data'].get('mediaDetails',[]) if m.get('type')=='photo'])
        videos = len([m for m in d['data'].get('mediaDetails',[]) if m.get('type')=='video'])
        print(f'VALID|@{user}|photos={photos}|videos={videos}|{text}')
    else:
        print('NO_DATA')
except:
    print('ERROR')
" 2>/dev/null)

if [[ "$HAS_DATA" == VALID* ]]; then
  echo "$HAS_DATA"
  exit 0
fi

if [[ "$HAS_DATA" == "ERROR" ]]; then
  echo "ERROR"
  exit 1
fi

# No data from react-tweet — cross-check existence with X's own oEmbed
# service (publish.x.com), which is authoritative and free:
# 200 = the tweet exists, 404 = deleted or never existed.
OEMBED_CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 15 "https://publish.x.com/oembed?url=https://x.com/i/status/$TWEET_ID" 2>/dev/null)
if [[ "$OEMBED_CODE" == "404" ]]; then
  echo "NOT_FOUND"
  exit 1
elif [[ "$OEMBED_CODE" == "200" ]]; then
  echo "EXISTS_NO_DATA"
  exit 1
else
  echo "ERROR"
  exit 1
fi
