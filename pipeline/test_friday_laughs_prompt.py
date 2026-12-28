#!/usr/bin/env python3
"""Tests for friday-laughs.py's image-prompt character coverage.

2026-12-25 ('Grocery Shock'): Priya had dialogue in the strip but
was missing from the script's declared `characters` list, so
build_image_prompt never described her and the generated art omitted
her — while her speech bubbles were composited on top. The prompt's
character set is now derived from the panel dialogue (unioned with
the declared list), so every speaking character is described.

Run: python3 -u test_friday_laughs_prompt.py
"""
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(
        name, os.path.join(HERE, filename))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FL = _load("friday_laughs", "friday-laughs.py")

FAILURES = []
TOTAL = [0]


def check(name, cond):
    TOTAL[0] += 1
    if cond:
        print(f"  ok  {name}")
    else:
        FAILURES.append(name)
        print(f"FAIL  {name}")


def panel(n, scene, dialogue):
    return {"panel": n, "scene": scene, "dialogue": dialogue}


# The Dec 25 shape: Priya speaks in panels 2-4 but is NOT declared.
script = {
    "title": "Grocery Shock",
    "characters": ["raj"],
    "panels": [
        panel(1, "Raj at the grocery store", {"raj": "Eggs are HOW much?"}),
        panel(2, "Raj calls Priya", {"priya": "Check the unit price."}),
        panel(3, "Checkout line", {"raj": "In India this was ₹40.",
                                  "priya": "Welcome to California."}),
        panel(4, "Home, unpacking", {"priya": "We eat the receipt too."}),
    ],
}
check("speaking-but-undeclared character is included",
      FL.strip_characters(script) == ["raj", "priya"])

prompt = FL.build_image_prompt(script, {"id": "grocery", "label": "x"})
check("image prompt describes the undeclared speaker",
      "Priya Mehta" in prompt)
check("image prompt describes the declared character",
      "Raj Mehta" in prompt)

# Declared-but-silent characters still appear (they may be drawn
# in a scene without dialogue).
script2 = {
    "characters": ["raj", "amma"],
    "panels": [panel(1, "Video call", {"raj": "Hi Amma"})],
}
check("declared-but-silent character is kept",
      FL.strip_characters(script2) == ["raj", "amma"])

# Mixed-case dialogue keys (GPT casing drift) still resolve.
script3 = {
    "characters": [],
    "panels": [panel(1, "Office", {"Vik": "Told you so."})],
}
check("mixed-case speaker key resolves to the bible entry",
      FL.strip_characters(script3) == ["vik"])

print(f"\n{TOTAL[0] - len(FAILURES)}/{TOTAL[0]} checks passed")
if FAILURES:
    print("FAILURES:", FAILURES)
    sys.exit(1)
