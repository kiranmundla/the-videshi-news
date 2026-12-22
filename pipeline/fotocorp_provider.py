#!/usr/bin/env python3
"""fotocorp_provider.py — Phase 2 (shadow): Fotocorp provider
adapter, DISABLED by default (Master Brief §6 + §13).

Fotocorp (https://www.fotocorp.com/) is a potential paid Indian
entertainment/celebrity photography provider; advertised
subscription starts at INR 5,000/month. We do NOT assume:
unlimited downloads, API availability, automated search
authorization, worldwide redistribution, permanent archive
rights, social rights, or AI-processing rights.

HARD RULES implemented here:
  - NO network calls to fotocorp.com. NO scraping. NO automated
    catalog indexing. This module never opens a socket.
  - The provider is DISABLED unless env FOTOCORP_ENABLED=1 AND a
    contract approval record exists in the state file
    (set by a human via record_contract_approval()).
  - Editor-assisted workflow ONLY: a human finds an asset in
    Fotocorp's own UI and records its reference + licence
    evidence here.
  - Budget (§13): hard monthly ceiling INR 5,000 INCLUDING taxes
    and fees. Default paid spend is ZERO. Any commitment with an
    unknown final price, or that would push the month over the
    ceiling, is REJECTED. Nothing here can purchase anything —
    there is deliberately no purchase function.

State: pipeline/.state/fotocorp-state.json
(FOTOCORP_STATE_PATH env overrides — tests use a temp path).
"""

import json
import os
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))

MONTHLY_CEILING_INR = 5000.00  # §13 hard ceiling, incl. taxes/fees
PROVIDER = "fotocorp"


def state_path():
    env = os.environ.get("FOTOCORP_STATE_PATH")
    if env:
        return env
    return os.path.join(HERE, ".state", "fotocorp-state.json")


def is_enabled():
    """Provider switch: env flag AND recorded contract approval."""
    if os.environ.get("FOTOCORP_ENABLED") != "1":
        return False
    return bool(_load().get("contract_approval"))


def _load():
    p = state_path()
    if os.path.exists(p):
        try:
            with open(p) as f:
                return json.load(f)
        except json.JSONDecodeError:
            return {}
    return {}


def _save(state):
    p = state_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, p)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _month_key(when=None):
    d = when or datetime.now(timezone.utc)
    return d.strftime("%Y-%m")


# ── contract approval (human action, recorded) ───────────────────

def record_contract_approval(approved_by, evidence):
    """Record that a contract was approved outside this system
    (Kiran's approval + signed terms). Without this, is_enabled()
    stays False even with the env flag set."""
    if not approved_by or not evidence:
        raise ValueError("contract approval needs approved_by + evidence")
    state = _load()
    state["contract_approval"] = {
        "approved_by": approved_by, "evidence": evidence,
        "recorded_at": _now(),
    }
    _save(state)
    return state["contract_approval"]


# ── editor-assisted asset records ────────────────────────────────

def record_asset_reference(asset_ref, photographer=None,
                           license_evidence=None, source_page_url=None,
                           notes=None):
    """Record an asset a human editor found in Fotocorp's own UI.
    Bookkeeping only — records no rights and authorizes no use."""
    if not asset_ref:
        raise ValueError("asset_ref is required")
    state = _load()
    assets = state.setdefault("assets", {})
    rec = assets.get(asset_ref) or {"asset_ref": asset_ref,
                                    "placements": []}
    rec.update({
        "photographer": photographer,
        "license_evidence": license_evidence,
        "source_page_url": source_page_url,
        "notes": notes,
        "updated_at": _now(),
    })
    assets[asset_ref] = rec
    _save(state)
    return rec


def record_placement(asset_ref, article_slug, placement="article",
                     expiration_date=None):
    """Record an approved publication placement for an asset.
    Refuses while the provider is disabled — placements are usage,
    and usage requires contract approval (§6)."""
    if not is_enabled():
        raise RuntimeError(
            "fotocorp provider is DISABLED (no env flag + contract "
            "approval on record); placements are not authorized")
    state = _load()
    rec = state.setdefault("assets", {}).get(asset_ref)
    if not rec:
        raise ValueError(f"unknown asset_ref: {asset_ref}")
    rec.setdefault("placements", []).append({
        "article_slug": article_slug, "placement": placement,
        "expiration_date": expiration_date, "recorded_at": _now(),
    })
    _save(state)
    return rec


def set_download_quota(total_downloads, period=None):
    """Record the contracted download quota (from the signed
    terms — never assumed)."""
    state = _load()
    state["download_quota"] = {
        "total": int(total_downloads),
        "period": period or _month_key(),
        "recorded_at": _now(),
    }
    _save(state)
    return state["download_quota"]


# ── budget tracker (§13) ─────────────────────────────────────────

def _month(state, month=None):
    return state.setdefault("months", {}).setdefault(
        month or _month_key(),
        {"commitments": [], "usage": []})


def _month_totals(m):
    committed = sum(c["amount_inr"] for c in m["commitments"])
    spent = sum(u["amount_inr"] for u in m["usage"])
    return committed, spent


def record_commitment(amount_inr, description, includes_taxes=True,
                      final_price_known=True, month=None):
    """Record a subscription/payment commitment against the
    monthly ceiling. REJECTS (§13): unknown final price, a price
    not inclusive of taxes/fees, or any amount that would push
    committed+spent over INR 5,000 for the month."""
    if not final_price_known or amount_inr is None:
        raise ValueError(
            "rejected: final price unknown — §13 forbids committing "
            "to a transaction whose final price is not known")
    if not includes_taxes:
        raise ValueError(
            "rejected: amount must be inclusive of taxes and fees "
            "(the INR 5,000 ceiling is tax-inclusive)")
    amount = float(amount_inr)
    if amount < 0:
        raise ValueError("rejected: negative amount")
    state = _load()
    m = _month(state, month)
    committed, spent = _month_totals(m)
    if committed + spent + amount > MONTHLY_CEILING_INR:
        raise ValueError(
            f"rejected: INR {amount:.2f} would take the month to "
            f"INR {committed + spent + amount:.2f}, over the "
            f"INR {MONTHLY_CEILING_INR:.2f} ceiling")
    m["commitments"].append({
        "amount_inr": amount, "description": description,
        "includes_taxes": True, "recorded_at": _now(),
    })
    _save(state)
    return budget_status(month)


def record_usage(amount_inr, description, month=None):
    """Record actual spend (e.g. a paid invoice). Same ceiling."""
    if amount_inr is None:
        raise ValueError("rejected: usage amount unknown")
    amount = float(amount_inr)
    state = _load()
    m = _month(state, month)
    committed, spent = _month_totals(m)
    if committed + spent + amount > MONTHLY_CEILING_INR:
        raise ValueError(
            f"rejected: usage would exceed the INR "
            f"{MONTHLY_CEILING_INR:.2f} monthly ceiling")
    m["usage"].append({
        "amount_inr": amount, "description": description,
        "recorded_at": _now(),
    })
    _save(state)
    return budget_status(month)


def budget_status(month=None):
    state = _load()
    m = _month(state, month)
    committed, spent = _month_totals(m)
    quota = state.get("download_quota") or {}
    downloads_used = sum(
        1 for a in state.get("assets", {}).values()
        for p in a.get("placements", []))
    return {
        "provider": PROVIDER,
        "enabled": is_enabled(),
        "month": month or _month_key(),
        "ceiling_inr": MONTHLY_CEILING_INR,
        "committed_inr": committed,
        "spent_inr": spent,
        "remaining_inr": MONTHLY_CEILING_INR - committed - spent,
        "download_quota": quota.get("total"),
        "placements_recorded": downloads_used,
        "assets_recorded": len(state.get("assets", {})),
    }


if __name__ == "__main__":
    print(json.dumps(budget_status(), indent=1))
