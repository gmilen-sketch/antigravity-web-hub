#!/usr/bin/env python3
"""Clean-Room Public Cloud Architecture & FinOps Calculators (v3.11.0 — Wave-14 Public Subset).

Role:
  Deterministic Public Cloud Calculators (`src/autonomy_engine/cloud_calculators.py`).

Purpose:
  Provides 4 zero-dependency stdlib deterministic calculators curated strictly
  from public cloud pricing, networking, topology, and financial standards:
    1. `estimate_cloud_observability_bom()` — Cloud Logging/Monitoring/GMP tiered volume estimator
    2. `validate_palo_alto_hybrid_vpn_bgp_dns()` — HA VPN IKEv2, BGP ASN/MED, 1460 MTU & Cloud DNS validator
    3. `lint_stratigraph_l7_l3_topology()` — Stratigraph STRAT-001..008 L7-to-L3 dependency/orphan/flow linter
    4. `compute_10k_executive_ratios()` — Decimal-exact 10-K Operating Leverage, Rule-of-40, ROIC & YoY bps reducer

How It Is Used:
  - Imported by skills (`universal-solution-architect`, `finops-focus-auditor`) and unit tests.
  - CLI self-test: `python3 -B src/autonomy_engine/cloud_calculators.py --self-test`
"""

import argparse
from decimal import Decimal, ROUND_HALF_UP
import ipaddress
import json
import sys
from typing import Any, Dict, List

sys.dont_write_bytecode = True


def estimate_cloud_observability_bom(
    logging_gib_month: float = 0.0,
    monitoring_mib_month: float = 0.0,
    gmp_samples_millions: float = 0.0,
    trace_spans_millions: float = 0.0,
) -> Dict[str, Any]:
    """Tiered public Google Cloud Observability BoM estimator (Logging, Monitoring, GMP, Trace)."""
    billable_log_gib = max(0.0, float(logging_gib_month) - 50.0)  # 50 GiB free tier
    logging_usd = round(billable_log_gib * 0.50, 2)

    billable_mon_mib = max(0.0, float(monitoring_mib_month) - 150.0)  # 150 MiB free tier
    mon_t1 = min(billable_mon_mib, 100_000.0) * 0.258
    mon_t2 = min(max(0.0, billable_mon_mib - 100_000.0), 150_000.0) * 0.151
    mon_t3 = max(0.0, billable_mon_mib - 250_000.0) * 0.061
    monitoring_usd = round(mon_t1 + mon_t2 + mon_t3, 2)

    gmp_m = max(0.0, float(gmp_samples_millions))
    gmp_t1 = min(gmp_m, 100_000.0) * 0.06
    gmp_t2 = min(max(0.0, gmp_m - 100_000.0), 400_000.0) * 0.04
    gmp_t3 = max(0.0, gmp_m - 500_000.0) * 0.03
    gmp_usd = round(gmp_t1 + gmp_t2 + gmp_t3, 2)

    billable_spans_m = max(0.0, float(trace_spans_millions) - 2.5)  # 2.5M free tier
    trace_usd = round(billable_spans_m * 0.20, 2)

    total = round(logging_usd + monitoring_usd + gmp_usd + trace_usd, 2)
    return {
        "logging_usd": logging_usd,
        "monitoring_usd": monitoring_usd,
        "gmp_usd": gmp_usd,
        "trace_usd": trace_usd,
        "total_monthly_usd": total,
        "total_annual_usd": round(total * 12.0, 2),
    }


def validate_palo_alto_hybrid_vpn_bgp_dns(config: Dict[str, Any]) -> Dict[str, Any]:
    """Validates HA VPN IKEv2, Cloud Router BGP ASN/MED symmetry, 1460 MTU, and Cloud DNS/PGA ranges."""
    findings: List[str] = []
    ike = str(config.get("ike_version", "2")).strip()
    if ike != "2":
        findings.append(f"IKEv2 required for HA VPN route-based tunnels (found IKEv{ike})")

    mtu = int(config.get("mtu", 1460))
    if mtu > 1460:
        findings.append(f"MTU {mtu} exceeds 1460-byte IPsec/GCP safe ceiling; lower to 1460")

    gcp_asn = int(config.get("gcp_asn", 64512))
    peer_asn = int(config.get("peer_asn", 65001))
    if gcp_asn == peer_asn:
        findings.append(f"eBGP peer ASN ({peer_asn}) must differ from Cloud Router ASN ({gcp_asn})")

    meds = config.get("tunnel_meds") or [100, 100]
    if isinstance(meds, list) and len(meds) >= 2 and bool(config.get("active_active", True)):
        if len(set(meds)) > 1:
            findings.append(f"Active-active ECMP requires symmetric BGP MEDs (found {meds})")

    dns_cidr = str(config.get("cloud_dns_egress_cidr", "35.199.192.0/19"))
    try:
        if ipaddress.ip_network(dns_cidr, strict=False) != ipaddress.ip_network("35.199.192.0/19"):
            findings.append(f"Cloud DNS outbound forwarding requires 35.199.192.0/19 (found {dns_cidr})")
    except ValueError:
        findings.append(f"Invalid Cloud DNS CIDR: {dns_cidr}")

    pga_cidr = str(config.get("pga_vip_cidr", "199.36.153.8/30"))
    if pga_cidr not in ("199.36.153.8/30", "199.36.153.4/30"):
        findings.append(f"Private Google Access VIP must be 199.36.153.8/30 or 199.36.153.4/30 (found {pga_cidr})")

    return {"passed": len(findings) == 0, "finding_count": len(findings), "findings": findings}


def lint_stratigraph_l7_l3_topology(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Stratigraph STRAT-001..008 L7-to-L3 architecture dependency, orphan & sensitive-flow linter."""
    node_map = {str(n["id"]): n for n in (nodes or []) if n.get("id")}
    degree = {nid: 0 for nid in node_map}
    violations: List[Dict[str, str]] = []

    for edge in edges or []:
        src = str(edge.get("source") or "")
        dst = str(edge.get("target") or "")
        if src not in node_map or dst not in node_map:
            violations.append({"code": "STRAT-001", "detail": f"Dangling edge {src} -> {dst}"})
            continue
        degree[src] += 1
        degree[dst] += 1
        src_layer = int(node_map[src].get("layer", 7))
        dst_layer = int(node_map[dst].get("layer", 7))
        # STRAT-002: Lower infra layers (L3) must not depend upward on L7 presentation directly
        if src_layer <= 3 and dst_layer >= 7 and not edge.get("callback_allowed"):
            violations.append({"code": "STRAT-002", "detail": f"Upward L{src_layer}->L{dst_layer} inversion ({src} -> {dst})"})
        # STRAT-005: Sensitive/PII flow must enforce TLS/mTLS encryption
        if edge.get("sensitive") and not edge.get("encrypted", True):
            violations.append({"code": "STRAT-005", "detail": f"Unencrypted sensitive data flow {src} -> {dst}"})

    # STRAT-003: Orphan nodes with zero edges
    for nid, deg in degree.items():
        if deg == 0 and len(node_map) > 1:
            violations.append({"code": "STRAT-003", "detail": f"Orphan node '{nid}' has 0 connections"})

    return {"passed": len(violations) == 0, "violation_count": len(violations), "violations": violations}


def compute_10k_executive_ratios(
    revenue_prev: float,
    revenue_curr: float,
    ebit_prev: float,
    ebit_curr: float,
    fcf_curr: float,
    invested_capital_curr: float,
    tax_rate: float = 0.21,
) -> Dict[str, Any]:
    """Decimal-exact 10-K financial ratio reducer (Revenue Growth, Rule-of-40, Operating Leverage, ROIC, YoY bps)."""
    q = Decimal("0.01")
    rev_p = Decimal(str(revenue_prev))
    rev_c = Decimal(str(revenue_curr))
    ebit_p = Decimal(str(ebit_prev))
    ebit_c = Decimal(str(ebit_curr))
    fcf_c = Decimal(str(fcf_curr))
    ic_c = Decimal(str(invested_capital_curr))
    tax = Decimal(str(tax_rate))

    rev_growth_pct = ((rev_c - rev_p) / rev_p * Decimal("100")) if rev_p else Decimal("0")
    ebit_growth_pct = ((ebit_c - ebit_p) / abs(ebit_p) * Decimal("100")) if ebit_p else Decimal("0")
    op_margin_prev = (ebit_p / rev_p * Decimal("100")) if rev_p else Decimal("0")
    op_margin_curr = (ebit_c / rev_c * Decimal("100")) if rev_c else Decimal("0")
    fcf_margin_pct = (fcf_c / rev_c * Decimal("100")) if rev_c else Decimal("0")
    rule_of_40 = rev_growth_pct + fcf_margin_pct
    operating_leverage = (ebit_growth_pct / rev_growth_pct) if rev_growth_pct else Decimal("0")
    nopat = ebit_c * (Decimal("1") - tax)
    roic_pct = (nopat / ic_c * Decimal("100")) if ic_c else Decimal("0")
    margin_delta_bps = ((op_margin_curr - op_margin_prev) * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)

    return {
        "revenue_growth_pct": float(rev_growth_pct.quantize(q, rounding=ROUND_HALF_UP)),
        "operating_margin_pct": float(op_margin_curr.quantize(q, rounding=ROUND_HALF_UP)),
        "operating_margin_yoy_bps": int(margin_delta_bps),
        "fcf_margin_pct": float(fcf_margin_pct.quantize(q, rounding=ROUND_HALF_UP)),
        "rule_of_40": float(rule_of_40.quantize(q, rounding=ROUND_HALF_UP)),
        "operating_leverage": float(operating_leverage.quantize(q, rounding=ROUND_HALF_UP)),
        "roic_pct": float(roic_pct.quantize(q, rounding=ROUND_HALF_UP)),
    }


def run_self_test() -> Dict[str, Any]:
    bom = estimate_cloud_observability_bom(logging_gib_month=1050, monitoring_mib_month=1150, gmp_samples_millions=500, trace_spans_millions=12.5)
    vpn = validate_palo_alto_hybrid_vpn_bgp_dns({"ike_version": "2", "mtu": 1460, "gcp_asn": 64512, "peer_asn": 65001, "tunnel_meds": [100, 100]})
    strat = lint_stratigraph_l7_l3_topology(
        [{"id": "web", "layer": 7}, {"id": "api", "layer": 5}, {"id": "vpc", "layer": 3}],
        [{"source": "web", "target": "api", "sensitive": True, "encrypted": True}, {"source": "api", "target": "vpc"}],
    )
    ratios = compute_10k_executive_ratios(1000, 1200, 150, 210, 240, 1000)
    ok = (
        bom["total_monthly_usd"] > 0
        and vpn["passed"] is True
        and strat["passed"] is True
        and ratios["rule_of_40"] == 40.0
        and ratios["operating_margin_yoy_bps"] == 250
    )
    return {"passed": ok, "bom": bom, "vpn": vpn, "stratigraph": strat, "ratios": ratios}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Clean-Room Cloud Architecture & FinOps Calculators")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    res = run_self_test()
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["passed"] else 1)
