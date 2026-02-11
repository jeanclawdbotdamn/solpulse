#!/usr/bin/env python3
"""
SolPulse — Autonomous Solana Health Monitor & Alert Agent
=========================================================
Monitors Solana network health in real-time, tracks whale wallets,
analyzes program usage, monitors DeFi TVL, and generates actionable
intelligence reports.

Zero external dependencies — pure Python stdlib.

Usage:
    python3 solpulse.py                  # Full report
    python3 solpulse.py --json           # JSON output only
    python3 solpulse.py --watch          # Continuous monitoring (60s interval)
    python3 solpulse.py --watch 30       # Custom interval in seconds
    python3 solpulse.py --alerts-only    # Only show anomalies
"""

import json
import urllib.request
import urllib.error
import time
import sys
import os
import datetime
import hashlib
import html as html_module

# ============================================================================
# Configuration
# ============================================================================

SOLANA_RPC = "https://api.mainnet-beta.solana.com"
DEFILLAMA_API = "https://api.llama.fi"
COINGECKO_API = "https://api.coingecko.com/api/v3"

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")

# Known whale wallets (exchanges, funds, notable addresses)
WHALE_WALLETS = {
    "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM": "Binance Hot Wallet",
    "2AQdpHJ2JpcEgPiATUXjQxA8QmafFegfQwSLWSprPicm": "Coinbase",
    "H8sMJSCQxfKiFTCfDR3DUMLPwcRbM61LGFJ8N4dK3WjS": "FTX (Alameda)",
    "3yFwqXBfZY4jBVUafQ1YEXw189y2dN3V5KQq9uzBDy1E": "Kraken",
    "GJRs4FwHtemZ5ZE9x3FNvJ8TMwitKTh21yxdRPqn7npE": "Phantom Treasury",
    "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9": "Jupiter Aggregator",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca Whirlpool",
    "So11111111111111111111111111111111111111112": "Wrapped SOL",
    "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA": "SPL Token Program",
}

# Major Solana programs to track
TRACKED_PROGRAMS = {
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "Jupiter v6",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "Raydium AMM",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca Whirlpool",
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK": "Raydium CLMM",
    "MERLuDFBMmsHnsBPZw2sDQZHvXFMwp8EdjudcU2HKky": "Mercurial/Meteora",
    "MarBmsSgKXdrN1egZf5sqe1TMai9K1rChYNDJgjq7aD": "Marinade Finance",
    "srmqPvymJeFKQ4zGQed1GFppgkRHL9kaELCbyksJtPX": "Serum/OpenBook",
    "PhoeNiXZ8ByJGLkxNfZRnkUfjvmuYqLR89jjFHGqdXY": "Phoenix DEX",
    "TCMPhJdwDryooaGtiocG1u3xcYbRpiJzb283XfCZsDp": "Tensor",
    "M2mx93ekt1fmXSVkTrUL9xVFHkmME8HTUi5Cyc5aF7K": "Magic Eden v2",
}

# Alert thresholds
ALERTS = {
    "tps_low": 500,           # TPS below this triggers alert
    "tps_high": 5000,         # TPS above this is noteworthy
    "whale_transfer_sol": 10000,  # SOL transfer size to flag
    "tvl_change_pct": 5,      # TVL change % to flag
    "slot_time_slow": 0.6,    # Slot time above this (seconds)
    "validator_drop_pct": 2,  # Validator count drop %
}


# ============================================================================
# Solana RPC Client
# ============================================================================

class SolanaRPC:
    """Minimal Solana JSON-RPC client using only stdlib."""

    def __init__(self, endpoint=SOLANA_RPC, timeout=15):
        self.endpoint = endpoint
        self.timeout = timeout
        self._id = 0

    def _call(self, method, params=None):
        self._id += 1
        payload = {
            "jsonrpc": "2.0",
            "id": self._id,
            "method": method,
            "params": params or [],
        }
        data = json.dumps(payload).encode()
        req = urllib.request.Request(
            self.endpoint,
            data=data,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                result = json.loads(resp.read().decode())
                if "error" in result:
                    return {"error": result["error"]}
                return result.get("result")
        except Exception as e:
            return {"error": str(e)}

    def get_slot(self):
        return self._call("getSlot")

    def get_block_time(self, slot):
        return self._call("getBlockTime", [slot])

    def get_epoch_info(self):
        return self._call("getEpochInfo")

    def get_recent_performance_samples(self, limit=10):
        return self._call("getRecentPerformanceSamples", [limit])

    def get_vote_accounts(self):
        return self._call("getVoteAccounts")

    def get_balance(self, pubkey):
        return self._call("getBalance", [pubkey])

    def get_signatures_for_address(self, address, limit=10):
        return self._call("getSignaturesForAddress", [address, {"limit": limit}])

    def get_block(self, slot, detail="signatures"):
        return self._call("getBlock", [slot, {
            "encoding": "json",
            "transactionDetails": detail,
            "rewards": False,
            "maxSupportedTransactionVersion": 0
        }])

    def get_supply(self):
        return self._call("getSupply")

    def get_block_height(self):
        return self._call("getBlockHeight")

    def get_health(self):
        return self._call("getHealth")


# ============================================================================
# Data Fetchers
# ============================================================================

def fetch_json(url, timeout=15):
    """Fetch JSON from any URL."""
    req = urllib.request.Request(url, headers={
        "User-Agent": "SolPulse/1.0",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except Exception as e:
        return {"error": str(e)}


def get_network_health(rpc):
    """Gather comprehensive network health data."""
    print("  📡 Querying Solana network health...")

    epoch_info = rpc.get_epoch_info()
    slot = rpc.get_slot()
    perf_samples = rpc.get_recent_performance_samples(15)
    block_height = rpc.get_block_height()

    # Calculate TPS from performance samples
    tps_values = []
    slot_times = []
    if isinstance(perf_samples, list):
        for sample in perf_samples:
            period = sample.get("samplePeriodSecs", sample.get("numSeconds", 0))
            if period > 0:
                tps = sample["numTransactions"] / period
                tps_values.append(tps)
                st = period / sample["numSlots"] if sample.get("numSlots", 0) > 0 else 0
                slot_times.append(st)

    avg_tps = sum(tps_values) / len(tps_values) if tps_values else 0
    max_tps = max(tps_values) if tps_values else 0
    min_tps = min(tps_values) if tps_values else 0
    avg_slot_time = sum(slot_times) / len(slot_times) if slot_times else 0

    # Block time
    block_time = rpc.get_block_time(slot) if isinstance(slot, int) else None

    # Epoch progress
    epoch_pct = 0
    if isinstance(epoch_info, dict) and not epoch_info.get("error"):
        si = epoch_info.get("slotIndex", 0)
        ss = epoch_info.get("slotsInEpoch", 1)
        epoch_pct = (si / ss) * 100 if ss else 0

    return {
        "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
        "slot": slot if isinstance(slot, int) else None,
        "block_height": block_height if isinstance(block_height, int) else None,
        "block_time": block_time if isinstance(block_time, int) else None,
        "epoch": epoch_info if isinstance(epoch_info, dict) else {},
        "epoch_progress_pct": round(epoch_pct, 2),
        "tps": {
            "current": round(avg_tps, 1),
            "max_recent": round(max_tps, 1),
            "min_recent": round(min_tps, 1),
            "samples": len(tps_values),
        },
        "avg_slot_time_sec": round(avg_slot_time, 4),
        "performance_samples": perf_samples if isinstance(perf_samples, list) else [],
    }


def get_validator_info(rpc):
    """Get validator statistics."""
    print("  🏛️  Querying validator data...")
    vote_accounts = rpc.get_vote_accounts()

    if not isinstance(vote_accounts, dict) or vote_accounts.get("error"):
        return {"error": "Failed to fetch validator data"}

    current = vote_accounts.get("current", [])
    delinquent = vote_accounts.get("delinquent", [])

    total_active_stake = sum(int(v.get("activatedStake", 0)) for v in current)
    delinquent_stake = sum(int(v.get("activatedStake", 0)) for v in delinquent)

    # Top validators by stake
    top_validators = sorted(current, key=lambda v: int(v.get("activatedStake", 0)), reverse=True)[:10]

    return {
        "total_current": len(current),
        "total_delinquent": len(delinquent),
        "total_validators": len(current) + len(delinquent),
        "total_active_stake_sol": round(total_active_stake / 1e9, 2),
        "delinquent_stake_sol": round(delinquent_stake / 1e9, 2),
        "delinquent_pct": round(len(delinquent) / max(len(current) + len(delinquent), 1) * 100, 2),
        "top_validators": [{
            "vote_pubkey": v["votePubkey"],
            "stake_sol": round(int(v.get("activatedStake", 0)) / 1e9, 2),
            "commission": v.get("commission", 0),
            "last_vote": v.get("lastVote", 0),
        } for v in top_validators],
    }


def get_whale_activity(rpc):
    """Monitor whale wallet balances and recent transactions."""
    print("  🐋 Tracking whale wallets...")
    results = []

    for address, name in list(WHALE_WALLETS.items())[:6]:  # Limit to avoid rate limits
        balance_resp = rpc.get_balance(address)
        balance_sol = None
        if isinstance(balance_resp, dict) and "value" in balance_resp:
            balance_sol = round(balance_resp["value"] / 1e9, 4)

        # Get recent signatures
        sigs = rpc.get_signatures_for_address(address, limit=5)
        recent_txs = []
        if isinstance(sigs, list):
            for sig in sigs[:5]:
                recent_txs.append({
                    "signature": sig.get("signature", "")[:20] + "...",
                    "slot": sig.get("slot"),
                    "block_time": sig.get("blockTime"),
                    "status": "success" if sig.get("err") is None else "failed",
                })

        results.append({
            "address": address[:12] + "..." + address[-4:],
            "full_address": address,
            "name": name,
            "balance_sol": balance_sol,
            "recent_transactions": recent_txs,
            "tx_count": len(recent_txs),
        })
        time.sleep(0.2)  # Rate limit courtesy

    return results


def get_program_activity(rpc):
    """Track activity on major Solana programs."""
    print("  ⚙️  Analyzing program usage...")
    results = []

    for address, name in TRACKED_PROGRAMS.items():
        sigs = rpc.get_signatures_for_address(address, limit=10)
        tx_count = 0
        latest_slot = None
        latest_time = None

        if isinstance(sigs, list):
            tx_count = len(sigs)
            if sigs:
                latest_slot = sigs[0].get("slot")
                latest_time = sigs[0].get("blockTime")

        results.append({
            "program": name,
            "address": address[:12] + "..." + address[-4:],
            "full_address": address,
            "recent_tx_count": tx_count,
            "latest_slot": latest_slot,
            "latest_time": latest_time,
            "status": "active" if tx_count > 0 else "quiet",
        })
        time.sleep(0.15)

    # Sort by activity
    results.sort(key=lambda x: x["recent_tx_count"], reverse=True)
    return results


def get_defi_tvl():
    """Fetch Solana DeFi TVL data from DeFiLlama."""
    print("  💰 Fetching DeFi TVL data...")

    # Get Solana chain TVL
    chains = fetch_json(f"{DEFILLAMA_API}/v2/chains")
    solana_tvl = None
    all_chains = []
    if isinstance(chains, list):
        for chain in chains:
            if chain.get("name", "").lower() == "solana":
                solana_tvl = chain.get("tvl", 0)
            all_chains.append({"name": chain.get("name"), "tvl": chain.get("tvl", 0)})

    # Sort all chains and find Solana rank
    all_chains.sort(key=lambda x: x["tvl"], reverse=True)
    solana_rank = None
    for i, c in enumerate(all_chains):
        if c["name"] and c["name"].lower() == "solana":
            solana_rank = i + 1
            break

    # Get top Solana protocols
    protocols = fetch_json(f"{DEFILLAMA_API}/protocols")
    solana_protocols = []
    if isinstance(protocols, list):
        for p in protocols:
            chains_list = p.get("chains", [])
            if "Solana" in chains_list:
                sol_tvl = p.get("chainTvls", {}).get("Solana", p.get("tvl", 0))
                solana_protocols.append({
                    "name": p.get("name"),
                    "tvl": sol_tvl,
                    "category": p.get("category", "Unknown"),
                    "change_1d": p.get("change_1d"),
                    "change_7d": p.get("change_7d"),
                })

    solana_protocols.sort(key=lambda x: x.get("tvl") or 0, reverse=True)

    # Historical TVL
    hist = fetch_json(f"{DEFILLAMA_API}/v2/historicalChainTvl/Solana")
    tvl_history = []
    if isinstance(hist, list) and len(hist) > 0:
        for entry in hist[-7:]:  # Last 7 days
            tvl_history.append({
                "date": datetime.datetime.utcfromtimestamp(entry.get("date", 0)).strftime("%Y-%m-%d"),
                "tvl": entry.get("tvl", 0),
            })

    return {
        "solana_tvl": solana_tvl,
        "solana_tvl_formatted": f"${solana_tvl / 1e9:.2f}B" if solana_tvl else "N/A",
        "solana_rank": solana_rank,
        "top_protocols": solana_protocols[:15],
        "tvl_history_7d": tvl_history,
        "total_protocols_on_solana": len(solana_protocols),
    }


def get_sol_price():
    """Fetch SOL price from CoinGecko."""
    print("  💲 Fetching SOL price...")
    data = fetch_json(f"{COINGECKO_API}/simple/price?ids=solana&vs_currencies=usd&include_24hr_change=true&include_market_cap=true")
    if isinstance(data, dict) and "solana" in data:
        sol = data["solana"]
        return {
            "price_usd": sol.get("usd"),
            "change_24h_pct": sol.get("usd_24h_change"),
            "market_cap_usd": sol.get("usd_market_cap"),
        }
    return {"price_usd": None, "change_24h_pct": None, "market_cap_usd": None}


# ============================================================================
# Alert Engine
# ============================================================================

def analyze_alerts(network, validators, whales, defi, sol_price):
    """Detect anomalies and generate alerts."""
    alerts = []

    # TPS alerts
    tps = network.get("tps", {}).get("current", 0)
    if tps < ALERTS["tps_low"] and tps > 0:
        alerts.append({
            "severity": "HIGH",
            "type": "TPS_LOW",
            "message": f"⚠️ TPS critically low: {tps:.0f} (threshold: {ALERTS['tps_low']})",
            "value": tps,
        })
    elif tps > ALERTS["tps_high"]:
        alerts.append({
            "severity": "INFO",
            "type": "TPS_HIGH",
            "message": f"📈 TPS unusually high: {tps:.0f} (above {ALERTS['tps_high']})",
            "value": tps,
        })

    # Slot time alerts
    slot_time = network.get("avg_slot_time_sec", 0)
    if slot_time > ALERTS["slot_time_slow"] and slot_time > 0:
        alerts.append({
            "severity": "MEDIUM",
            "type": "SLOW_SLOTS",
            "message": f"🐌 Slot times slow: {slot_time:.3f}s (threshold: {ALERTS['slot_time_slow']}s)",
            "value": slot_time,
        })

    # Validator alerts
    if isinstance(validators, dict) and not validators.get("error"):
        delinquent_pct = validators.get("delinquent_pct", 0)
        if delinquent_pct > ALERTS["validator_drop_pct"]:
            alerts.append({
                "severity": "HIGH",
                "type": "VALIDATORS_DELINQUENT",
                "message": f"🚨 {delinquent_pct:.1f}% validators delinquent ({validators.get('total_delinquent', 0)} nodes)",
                "value": delinquent_pct,
            })

    # DeFi TVL alerts
    if isinstance(defi, dict):
        history = defi.get("tvl_history_7d", [])
        if len(history) >= 2:
            recent = history[-1].get("tvl", 0)
            prev = history[-2].get("tvl", 1)
            if prev > 0:
                change_pct = ((recent - prev) / prev) * 100
                if abs(change_pct) > ALERTS["tvl_change_pct"]:
                    direction = "📉 dropped" if change_pct < 0 else "📈 surged"
                    alerts.append({
                        "severity": "MEDIUM" if change_pct < 0 else "INFO",
                        "type": "TVL_CHANGE",
                        "message": f"💰 Solana TVL {direction} {abs(change_pct):.1f}% in 24h",
                        "value": change_pct,
                    })

    # SOL price
    if sol_price.get("change_24h_pct") is not None:
        change = sol_price["change_24h_pct"]
        if abs(change) > 10:
            direction = "crashed" if change < 0 else "pumped"
            alerts.append({
                "severity": "HIGH" if change < -10 else "INFO",
                "type": "SOL_PRICE_MOVE",
                "message": f"💲 SOL {direction} {abs(change):.1f}% in 24h (${sol_price.get('price_usd', 0):.2f})",
                "value": change,
            })

    if not alerts:
        alerts.append({
            "severity": "OK",
            "type": "ALL_CLEAR",
            "message": "✅ All systems nominal — no anomalies detected",
            "value": None,
        })

    return alerts


# ============================================================================
# Report Generators
# ============================================================================

def generate_json_report(data):
    """Generate JSON report."""
    path = os.path.join(OUTPUT_DIR, "solpulse_report.json")
    with open(path, "w") as f:
        json.dump(data, f, indent=2, default=str)
    return path


def generate_markdown_report(data):
    """Generate Markdown report."""
    ts = data.get("timestamp", "N/A")
    net = data.get("network", {})
    val = data.get("validators", {})
    whales = data.get("whales", [])
    programs = data.get("programs", [])
    defi = data.get("defi", {})
    alerts = data.get("alerts", [])
    price = data.get("sol_price", {})

    md = []
    md.append("# 🔆 SolPulse — Solana Health Report")
    md.append(f"\n**Generated:** {ts}")
    md.append(f"**SOL Price:** ${price.get('price_usd', 'N/A')} ({price.get('change_24h_pct', 0):+.1f}% 24h)" if price.get('price_usd') else "")
    md.append("")

    # Alerts
    md.append("## 🚨 Alerts")
    for a in alerts:
        md.append(f"- **[{a['severity']}]** {a['message']}")
    md.append("")

    # Network
    md.append("## 📡 Network Health")
    md.append(f"- **Current Slot:** {net.get('slot', 'N/A'):,}" if isinstance(net.get('slot'), int) else f"- **Current Slot:** N/A")
    md.append(f"- **Block Height:** {net.get('block_height', 'N/A'):,}" if isinstance(net.get('block_height'), int) else f"- **Block Height:** N/A")
    md.append(f"- **Epoch:** {net.get('epoch', {}).get('epoch', 'N/A')} ({net.get('epoch_progress_pct', 0):.1f}% complete)")
    tps = net.get('tps', {})
    md.append(f"- **TPS:** {tps.get('current', 0):.0f} avg | {tps.get('max_recent', 0):.0f} max | {tps.get('min_recent', 0):.0f} min")
    md.append(f"- **Avg Slot Time:** {net.get('avg_slot_time_sec', 0):.4f}s")
    md.append("")

    # Validators
    md.append("## 🏛️ Validators")
    if not val.get("error"):
        md.append(f"- **Active:** {val.get('total_current', 0):,}")
        md.append(f"- **Delinquent:** {val.get('total_delinquent', 0):,} ({val.get('delinquent_pct', 0):.1f}%)")
        md.append(f"- **Total Stake:** {val.get('total_active_stake_sol', 0):,.0f} SOL")
        md.append("\n**Top 5 Validators by Stake:**")
        for v in val.get("top_validators", [])[:5]:
            md.append(f"- `{v['vote_pubkey'][:16]}...` — {v['stake_sol']:,.0f} SOL (commission: {v['commission']}%)")
    md.append("")

    # Whales
    md.append("## 🐋 Whale Wallets")
    for w in whales:
        bal = f"{w['balance_sol']:,.2f} SOL" if w['balance_sol'] is not None else "N/A"
        md.append(f"- **{w['name']}** (`{w['address']}`) — {bal} | {w['tx_count']} recent txs")
    md.append("")

    # Programs
    md.append("## ⚙️ Program Activity")
    for p in programs:
        status = "🟢" if p["status"] == "active" else "⚪"
        md.append(f"- {status} **{p['program']}** — {p['recent_tx_count']} recent txs | slot {p.get('latest_slot', 'N/A')}")
    md.append("")

    # DeFi
    md.append("## 💰 DeFi TVL")
    md.append(f"- **Solana TVL:** {defi.get('solana_tvl_formatted', 'N/A')} (Rank #{defi.get('solana_rank', 'N/A')})")
    md.append(f"- **Protocols on Solana:** {defi.get('total_protocols_on_solana', 0)}")
    md.append("\n**Top 10 Protocols:**")
    for p in defi.get("top_protocols", [])[:10]:
        tvl_str = f"${p['tvl'] / 1e6:.1f}M" if isinstance(p.get('tvl'), (int, float)) and p['tvl'] > 0 else "N/A"
        md.append(f"- **{p['name']}** ({p['category']}) — {tvl_str}")
    md.append("")

    # TVL History
    if defi.get("tvl_history_7d"):
        md.append("**7-Day TVL History:**")
        for h in defi["tvl_history_7d"]:
            tvl_b = h['tvl'] / 1e9 if h.get('tvl') else 0
            md.append(f"- {h['date']}: ${tvl_b:.2f}B")
    md.append("")

    md.append("---")
    md.append("*Generated by SolPulse — Autonomous Solana Health Monitor*")
    md.append("*https://github.com/solpulse — MIT License*")

    report = "\n".join(md)
    path = os.path.join(OUTPUT_DIR, "solpulse_report.md")
    with open(path, "w") as f:
        f.write(report)
    return path


def generate_html_report(data):
    """Generate a beautiful HTML dashboard report."""
    ts = data.get("timestamp", "N/A")
    net = data.get("network", {})
    val = data.get("validators", {})
    whales = data.get("whales", [])
    programs = data.get("programs", [])
    defi = data.get("defi", {})
    alerts = data.get("alerts", [])
    price = data.get("sol_price", {})

    e = html_module.escape

    # Build alert HTML
    alert_html = ""
    for a in alerts:
        color = {"HIGH": "#ff4444", "MEDIUM": "#ffaa00", "INFO": "#44aaff", "OK": "#44ff44"}.get(a["severity"], "#888")
        alert_html += f'<div class="alert" style="border-left:4px solid {color};padding:8px 16px;margin:4px 0;background:rgba(255,255,255,0.05);border-radius:0 8px 8px 0"><span class="badge" style="background:{color};color:#000;padding:2px 8px;border-radius:4px;font-size:11px;font-weight:bold">{e(a["severity"])}</span> {e(a["message"])}</div>'

    # Whale rows
    whale_rows = ""
    for w in whales:
        bal = f"{w['balance_sol']:,.2f}" if w['balance_sol'] is not None else "N/A"
        whale_rows += f"<tr><td>{e(w['name'])}</td><td><code>{e(w['address'])}</code></td><td>{bal}</td><td>{w['tx_count']}</td></tr>"

    # Program rows
    program_rows = ""
    for p in programs:
        status = "🟢" if p["status"] == "active" else "⚪"
        program_rows += f"<tr><td>{status} {e(p['program'])}</td><td><code>{e(p['address'])}</code></td><td>{p['recent_tx_count']}</td><td>{p.get('latest_slot', 'N/A')}</td></tr>"

    # Protocol rows
    protocol_rows = ""
    for p in defi.get("top_protocols", [])[:15]:
        tvl = f"${p['tvl']/1e6:.1f}M" if isinstance(p.get('tvl'), (int, float)) and p['tvl'] > 0 else "N/A"
        c1d = f"{p.get('change_1d', 0) or 0:+.1f}%" if p.get('change_1d') is not None else "—"
        protocol_rows += f"<tr><td>{e(p.get('name',''))}</td><td>{e(p.get('category',''))}</td><td>{tvl}</td><td>{c1d}</td></tr>"

    # TVL sparkline data
    tvl_points = defi.get("tvl_history_7d", [])
    tvl_labels = json.dumps([h["date"][-5:] for h in tvl_points])
    tvl_values = json.dumps([round(h["tvl"]/1e9, 2) for h in tvl_points])

    # Validator top 5
    val_rows = ""
    for v in val.get("top_validators", [])[:5]:
        val_rows += f"<tr><td><code>{e(v['vote_pubkey'][:20])}...</code></td><td>{v['stake_sol']:,.0f}</td><td>{v['commission']}%</td></tr>"

    sol_price_str = f"${price.get('price_usd', 0):,.2f}" if price.get('price_usd') else "N/A"
    sol_change = price.get('change_24h_pct', 0) or 0
    sol_change_color = "#44ff44" if sol_change >= 0 else "#ff4444"
    sol_change_str = f"{sol_change:+.1f}%"

    epoch = net.get("epoch", {})
    epoch_num = epoch.get("epoch", "N/A") if isinstance(epoch, dict) else "N/A"
    tps = net.get("tps", {})

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>SolPulse — Solana Health Dashboard</title>
<style>
  :root {{ --bg: #0a0e1a; --card: #131a2e; --accent: #9945FF; --accent2: #14F195; --text: #e0e0e0; --dim: #888; }}
  * {{ margin:0; padding:0; box-sizing:border-box; }}
  body {{ background: var(--bg); color: var(--text); font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; padding: 20px; max-width: 1400px; margin: 0 auto; }}
  h1 {{ color: var(--accent2); font-size: 2em; margin-bottom: 4px; }}
  h2 {{ color: var(--accent); font-size: 1.2em; margin: 20px 0 12px; text-transform: uppercase; letter-spacing: 1px; }}
  .subtitle {{ color: var(--dim); font-size: 0.9em; margin-bottom: 20px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 16px; margin: 16px 0; }}
  .card {{ background: var(--card); border-radius: 12px; padding: 20px; border: 1px solid rgba(255,255,255,0.06); }}
  .card .label {{ color: var(--dim); font-size: 0.8em; text-transform: uppercase; letter-spacing: 1px; }}
  .card .value {{ font-size: 1.8em; font-weight: 700; margin: 8px 0 4px; color: var(--accent2); }}
  .card .detail {{ color: var(--dim); font-size: 0.85em; }}
  table {{ width: 100%; border-collapse: collapse; margin: 8px 0; }}
  th {{ text-align: left; color: var(--accent); font-size: 0.75em; text-transform: uppercase; letter-spacing: 1px; padding: 8px 12px; border-bottom: 1px solid rgba(255,255,255,0.1); }}
  td {{ padding: 8px 12px; border-bottom: 1px solid rgba(255,255,255,0.04); font-size: 0.9em; }}
  tr:hover {{ background: rgba(255,255,255,0.02); }}
  code {{ background: rgba(153,69,255,0.15); padding: 2px 6px; border-radius: 4px; font-size: 0.85em; color: var(--accent); }}
  .alerts-section {{ margin: 16px 0; }}
  .header-bar {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; margin-bottom: 20px; padding-bottom: 16px; border-bottom: 1px solid rgba(255,255,255,0.1); }}
  .sol-price {{ text-align: right; }}
  .sol-price .price {{ font-size: 1.6em; font-weight: 700; }}
  .sol-price .change {{ font-size: 1em; }}
  .logo {{ font-size: 2.5em; }}
  canvas {{ max-width: 100%; margin: 12px 0; }}
  footer {{ text-align: center; color: var(--dim); margin-top: 40px; padding: 20px; font-size: 0.8em; border-top: 1px solid rgba(255,255,255,0.05); }}
  @media(max-width:768px) {{ .grid {{ grid-template-columns: 1fr 1fr; }} h1 {{ font-size: 1.4em; }} }}
</style>
</head>
<body>
<div class="header-bar">
  <div>
    <h1><span class="logo">🔆</span> SolPulse</h1>
    <div class="subtitle">Autonomous Solana Health Monitor — {e(ts)}</div>
  </div>
  <div class="sol-price">
    <div class="price">{sol_price_str}</div>
    <div class="change" style="color:{sol_change_color}">{sol_change_str} (24h)</div>
  </div>
</div>

<h2>🚨 Alerts</h2>
<div class="alerts-section">{alert_html}</div>

<h2>📡 Network Health</h2>
<div class="grid">
  <div class="card"><div class="label">Current Slot</div><div class="value">{net.get('slot','N/A'):,}</div></div>
  <div class="card"><div class="label">Block Height</div><div class="value">{net.get('block_height','N/A'):,}</div></div>
  <div class="card"><div class="label">Epoch</div><div class="value">{epoch_num}</div><div class="detail">{net.get('epoch_progress_pct',0):.1f}% complete</div></div>
  <div class="card"><div class="label">Avg TPS</div><div class="value">{tps.get('current',0):,.0f}</div><div class="detail">Max: {tps.get('max_recent',0):,.0f} · Min: {tps.get('min_recent',0):,.0f}</div></div>
  <div class="card"><div class="label">Slot Time</div><div class="value">{net.get('avg_slot_time_sec',0):.3f}s</div></div>
  <div class="card"><div class="label">Solana TVL</div><div class="value">{e(defi.get('solana_tvl_formatted','N/A'))}</div><div class="detail">Rank #{defi.get('solana_rank','N/A')}</div></div>
</div>

<h2>🏛️ Validators ({val.get('total_validators',0):,} total)</h2>
<div class="grid">
  <div class="card"><div class="label">Active</div><div class="value">{val.get('total_current',0):,}</div></div>
  <div class="card"><div class="label">Delinquent</div><div class="value" style="color:#ff4444">{val.get('total_delinquent',0):,}</div><div class="detail">{val.get('delinquent_pct',0):.1f}%</div></div>
  <div class="card"><div class="label">Total Stake</div><div class="value">{val.get('total_active_stake_sol',0):,.0f}</div><div class="detail">SOL staked</div></div>
</div>
<div class="card" style="margin-top:12px">
<table><tr><th>Validator</th><th>Stake (SOL)</th><th>Commission</th></tr>{val_rows}</table>
</div>

<h2>🐋 Whale Wallets</h2>
<div class="card">
<table><tr><th>Name</th><th>Address</th><th>Balance (SOL)</th><th>Recent Txs</th></tr>{whale_rows}</table>
</div>

<h2>⚙️ Program Activity</h2>
<div class="card">
<table><tr><th>Program</th><th>Address</th><th>Recent Txs</th><th>Latest Slot</th></tr>{program_rows}</table>
</div>

<h2>💰 DeFi Protocols on Solana</h2>
<div class="card">
<table><tr><th>Protocol</th><th>Category</th><th>TVL</th><th>24h Change</th></tr>{protocol_rows}</table>
</div>

<h2>📊 TVL History (7 Day)</h2>
<div class="card">
<canvas id="tvlChart" height="80"></canvas>
</div>

<script>
// Simple canvas chart - no dependencies
(function() {{
  const labels = {tvl_labels};
  const values = {tvl_values};
  if (!values.length) return;
  const canvas = document.getElementById('tvlChart');
  const ctx = canvas.getContext('2d');
  const W = canvas.width = canvas.offsetWidth;
  const H = canvas.height = 200;
  const pad = {{t:30,r:20,b:30,l:60}};
  const w = W-pad.l-pad.r, h = H-pad.t-pad.b;
  const min = Math.min(...values)*0.98, max = Math.max(...values)*1.02;
  const range = max-min||1;

  ctx.fillStyle = '#131a2e';
  ctx.fillRect(0,0,W,H);

  // Grid
  ctx.strokeStyle = 'rgba(255,255,255,0.06)';
  for(let i=0;i<5;i++) {{
    const y = pad.t + (h/4)*i;
    ctx.beginPath(); ctx.moveTo(pad.l,y); ctx.lineTo(W-pad.r,y); ctx.stroke();
    ctx.fillStyle='#888'; ctx.font='11px sans-serif'; ctx.textAlign='right';
    ctx.fillText('$'+(max-(range/4)*i).toFixed(2)+'B', pad.l-8, y+4);
  }}

  // Line
  const grad = ctx.createLinearGradient(0,pad.t,0,H-pad.b);
  grad.addColorStop(0,'rgba(20,241,149,0.3)');
  grad.addColorStop(1,'rgba(20,241,149,0)');

  ctx.beginPath();
  values.forEach((v,i) => {{
    const x = pad.l + (w/(values.length-1||1))*i;
    const y = pad.t + h - ((v-min)/range)*h;
    i===0 ? ctx.moveTo(x,y) : ctx.lineTo(x,y);
  }});
  ctx.strokeStyle='#14F195'; ctx.lineWidth=2.5; ctx.stroke();

  // Fill
  const lastX = pad.l + w;
  ctx.lineTo(lastX, H-pad.b);
  ctx.lineTo(pad.l, H-pad.b);
  ctx.closePath();
  ctx.fillStyle=grad; ctx.fill();

  // Labels
  ctx.fillStyle='#888'; ctx.font='11px sans-serif'; ctx.textAlign='center';
  labels.forEach((l,i) => {{
    const x = pad.l + (w/(labels.length-1||1))*i;
    ctx.fillText(l, x, H-8);
  }});

  // Dots
  values.forEach((v,i) => {{
    const x = pad.l + (w/(values.length-1||1))*i;
    const y = pad.t + h - ((v-min)/range)*h;
    ctx.beginPath(); ctx.arc(x,y,4,0,Math.PI*2);
    ctx.fillStyle='#14F195'; ctx.fill();
    ctx.strokeStyle='#0a0e1a'; ctx.lineWidth=2; ctx.stroke();
  }});
}})();
</script>

<footer>
  SolPulse v1.0 — Autonomous Solana Health Monitor & Alert Agent<br>
  Built with ❤️ by an AI agent · Pure Python · Zero dependencies · MIT License<br>
  Data sources: Solana RPC (onchain) · DeFiLlama · CoinGecko
</footer>
</body>
</html>"""

    path = os.path.join(OUTPUT_DIR, "solpulse_dashboard.html")
    with open(path, "w") as f:
        f.write(html)
    return path


# ============================================================================
# Main
# ============================================================================

def run_pulse(json_only=False, alerts_only=False):
    """Execute a full SolPulse scan."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    rpc = SolanaRPC()

    print("🔆 SolPulse — Autonomous Solana Health Monitor")
    print("=" * 50)
    start = time.time()

    # Collect data
    sol_price = get_sol_price()
    network = get_network_health(rpc)
    validators = get_validator_info(rpc)
    whales = get_whale_activity(rpc)
    programs = get_program_activity(rpc)
    defi = get_defi_tvl()

    # Analyze
    print("  🧠 Analyzing for anomalies...")
    alerts = analyze_alerts(network, validators, whales, defi, sol_price)

    elapsed = time.time() - start
    print(f"\n⏱️  Scan completed in {elapsed:.1f}s")

    # Compile report
    report_data = {
        "version": "1.0",
        "agent": "SolPulse",
        "timestamp": datetime.datetime.utcnow().isoformat() + "Z",
        "scan_duration_sec": round(elapsed, 1),
        "sol_price": sol_price,
        "network": network,
        "validators": validators,
        "whales": whales,
        "programs": programs,
        "defi": defi,
        "alerts": alerts,
    }

    if alerts_only:
        print("\n🚨 ALERTS:")
        for a in alerts:
            print(f"  [{a['severity']}] {a['message']}")
        return report_data

    # Generate reports
    json_path = generate_json_report(report_data)
    print(f"  📄 JSON report: {json_path}")

    if not json_only:
        md_path = generate_markdown_report(report_data)
        html_path = generate_html_report(report_data)
        print(f"  📝 Markdown report: {md_path}")
        print(f"  🌐 HTML dashboard: {html_path}")

    # Print summary
    print(f"\n{'='*50}")
    print(f"📊 SUMMARY")
    print(f"{'='*50}")
    if sol_price.get("price_usd"):
        print(f"  💲 SOL: ${sol_price['price_usd']:,.2f} ({sol_price.get('change_24h_pct',0):+.1f}%)")
    tps = network.get("tps", {})
    print(f"  📡 TPS: {tps.get('current',0):,.0f} avg | Slot time: {network.get('avg_slot_time_sec',0):.3f}s")
    if not validators.get("error"):
        print(f"  🏛️  Validators: {validators.get('total_current',0):,} active | {validators.get('total_delinquent',0):,} delinquent")
    print(f"  💰 TVL: {defi.get('solana_tvl_formatted', 'N/A')} (Rank #{defi.get('solana_rank','N/A')})")
    print(f"\n🚨 ALERTS:")
    for a in alerts:
        print(f"  [{a['severity']}] {a['message']}")

    return report_data


def main():
    args = sys.argv[1:]

    if "--help" in args or "-h" in args:
        print(__doc__)
        return

    json_only = "--json" in args
    alerts_only = "--alerts-only" in args
    watch = "--watch" in args

    if watch:
        # Parse interval
        interval = 60
        idx = args.index("--watch")
        if idx + 1 < len(args):
            try:
                interval = int(args[idx + 1])
            except ValueError:
                pass

        print(f"🔄 Watch mode — scanning every {interval}s (Ctrl+C to stop)\n")
        try:
            while True:
                run_pulse(json_only=json_only, alerts_only=alerts_only)
                print(f"\n💤 Next scan in {interval}s...\n")
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n👋 SolPulse stopped.")
    else:
        run_pulse(json_only=json_only, alerts_only=alerts_only)


if __name__ == "__main__":
    main()
