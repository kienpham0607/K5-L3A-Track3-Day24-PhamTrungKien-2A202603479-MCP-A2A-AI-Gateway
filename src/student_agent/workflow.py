"""L3A multi-agent workflow: coordinator, specialist agents and a verifier.

Every fact comes from the MCP Evidence Gateway (``gateway``); the customer's message is only
used to decide *which question* to investigate, never as evidence. Each specialist calls only
the tools of its own domain and hands a small finding back to the coordinator; the coordinator
applies the business rules read from ``get_policy``; the verifier checks the draft before it is
returned. All steps are recorded as observable trace events (no prompts, no reasoning text).
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
MONEY_TOLERANCE = 0.01

CONF_HIGH = 0.92  # rule matched on complete, consistent evidence
CONF_CONFLICT = 0.85  # rule matched, but two sources disagreed and policy picked one
CONF_ABSENT = 0.3  # entity does not exist: we cannot conclude anything about it
CONF_DEGRADED = 0.2  # a source stayed unreachable: same value as the CLI fallback

# Which tool each actor may call (enforced in CaseContext.fetch).
TOOL_OWNERS: dict[str, set[str]] = {
    "order-agent": {"get_order", "get_order_items"},
    "payment-agent": {"get_payments"},
    "shipment-agent": {"get_shipment"},
    "refund-agent": {"get_refunds"},
    "policy-agent": {"get_policy"},
}

# Intent read from the customer message (rules only, no LLM). Order matters: first match wins.
INTENT_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("NOT_RECEIVED", re.compile(r"never received|did not receive|didn't receive", re.I)),
    ("LATE_DELIVERY", re.compile(r"\blate\b|after the promised date|delayed", re.I)),
    ("PAYMENT", re.compile(
        r"charged twice|same charge twice|double charge|more than one charge|several payments"
        r"|charged more|amount taken|does not match|overcharg", re.I)),
    ("UNAVAILABLE", re.compile(r"unavailable|out of stock", re.I)),
    ("CANCELED_REFUND", re.compile(r"cancel|refund", re.I)),
    ("GENERIC_PAYMENT", re.compile(r"paid|payment|charge", re.I)),
]
ORDER_ID = re.compile(r"\b[0-9a-f]{32}\b")


def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.strip().replace("T", " ").removesuffix("Z")
    return datetime.strptime(value[:19], TIME_FORMAT)


def _money(value: float) -> float:
    return round(value + 0.0, 2)


class DegradedError(Exception):
    """A specialist could not get evidence it needs (the gateway gave up after retries)."""

    def __init__(self, agent: str, tool: str, kind: str) -> None:
        super().__init__(f"{agent}:{tool}:{kind}")
        self.agent, self.tool, self.kind = agent, tool, kind


@dataclass
class Evidence:
    tool: str
    ref: str
    data: dict[str, Any]


@dataclass
class CaseContext:
    """Per-case message bus: tool access, evidence store and trace helpers."""

    case: dict[str, Any]
    gateway: ResilientGateway
    trace: TraceWriter
    received: dict[str, Evidence] = field(default_factory=dict)  # ref -> evidence of THIS case

    @property
    def cid(self) -> str:
        return self.case["case_id"]

    async def fetch(self, agent: str, tool: str, **arguments: str) -> Evidence:
        if tool not in TOOL_OWNERS.get(agent, set()):
            raise PermissionError(f"{agent} is not allowed to call {tool}")
        outcome = await self.gateway.try_call(tool, case_id=self.cid, **arguments)
        if not outcome.ok or outcome.evidence is None:
            kind = str(outcome.error_kind or "unknown")
            self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                            target="coordinator",
                            decision_code=f"SOURCE_UNAVAILABLE_{tool.upper()}",
                            tool_name=tool, attributes={"error_kind": kind})
            raise DegradedError(agent, tool, kind)
        evidence = Evidence(tool, outcome.evidence["evidence_ref"], outcome.evidence["data"])
        self.received[evidence.ref] = evidence
        self.trace.emit(case_id=self.cid, event_type="tool_result_consumed", actor=agent,
                        tool_name=tool, evidence_refs=[evidence.ref])
        return evidence

    def assign(self, agent: str, code: str) -> None:
        self.trace.emit(case_id=self.cid, event_type="task_assigned", actor="coordinator",
                        target=agent, decision_code=code)

    def handoff(self, agent: str, code: str, refs: list[str]) -> None:
        self.trace.emit(case_id=self.cid, event_type="handoff", actor=agent,
                        target="coordinator", decision_code=code, evidence_refs=refs or None)


# --------------------------------------------------------------------------------------------
# Specialist agents. Each returns a plain dict finding; none of them decides the case.
# --------------------------------------------------------------------------------------------
async def order_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("order-agent", "LOOKUP_ORDER")
    order = await ctx.fetch("order-agent", "get_order", order_id=order_id)
    found = order.data.get("found", True) is not False
    finding: dict[str, Any] = {"order": order, "found": found, "items": None}
    if found:
        items = await ctx.fetch("order-agent", "get_order_items", order_id=order_id)
        rows = items.data.get("items") or []
        finding["items"] = items
        finding["item_rows"] = rows
        finding["items_total"] = _money(sum(r["price"] + r["freight_value"] for r in rows))
        finding["freight_total"] = _money(sum(r["freight_value"] for r in rows))
        limits = [t for t in (_time(r.get("shipping_limit_date")) for r in rows) if t]
        finding["latest_shipping_limit"] = max(limits) if limits else None
        finding["status"] = order.data.get("order_status")
    code = f"ORDER_{str(finding.get('status') or 'NOT_FOUND').upper()}"
    refs = [order.ref] + ([finding["items"].ref] if finding["items"] else [])
    ctx.handoff("order-agent", code, refs)
    return finding


async def payment_agent(
    ctx: CaseContext, order_id: str, items_total: float | None
) -> dict[str, Any]:
    ctx.assign("payment-agent", "CHECK_PAYMENTS")
    ev = await ctx.fetch("payment-agent", "get_payments", order_id=order_id)
    rows = sorted(ev.data.get("payments") or [], key=lambda p: p.get("payment_sequential", 0))
    captured = [p for p in rows if p.get("status", "captured") == "captured"]
    total = _money(sum(p["payment_value"] for p in captured))
    duplicates: list[dict[str, Any]] = []
    seen: dict[tuple[str, float], dict[str, Any]] = {}
    for p in captured:
        key = (p.get("authorization_id"), _money(p["payment_value"]))
        if key in seen:
            duplicates.append(p)  # the later capture is the duplicate
        else:
            seen[key] = p
    finding = {
        "evidence": ev, "found": ev.data.get("found", True) is not False, "payments": captured,
        "captured_total": total, "duplicates": duplicates,
        "difference": None if items_total is None else _money(total - items_total),
    }
    if not finding["found"]:
        code = "PAYMENTS_NOT_FOUND"
    elif duplicates:
        code = "DUPLICATE_CAPTURE_FOUND"
    elif items_total is not None and total > items_total + MONEY_TOLERANCE:
        code = "CAPTURED_ABOVE_ORDER_TOTAL"
    elif len(captured) > 1:
        code = "SPLIT_CAPTURES_MATCH_TOTAL"
    else:
        code = (
            "SINGLE_CAPTURE_MATCHES_TOTAL"
            if finding["difference"] in (0, 0.0) else "CAPTURES_CHECKED"
        )
    ctx.handoff("payment-agent", code, [ev.ref])
    return finding


async def shipment_agent(ctx: CaseContext, order_id: str, order: dict[str, Any],
                         latest_limit: datetime | None) -> dict[str, Any]:
    ctx.assign("shipment-agent", "CHECK_DELIVERY")
    ev = await ctx.fetch("shipment-agent", "get_shipment", order_id=order_id)
    data = ev.data
    finding: dict[str, Any] = {"evidence": ev, "found": data.get("found", True) is not False,
                               "conflicts": []}
    if not finding["found"]:
        ctx.handoff("shipment-agent", "SHIPMENT_NOT_FOUND", [ev.ref])
        return finding
    ship_delivered = _time(data.get("delivered_at"))
    order_delivered = _time(order.get("order_delivered_customer_date"))
    if ship_delivered and order_delivered and ship_delivered != order_delivered:
        finding["conflicts"].append({"field": "delivery_date", "order": order_delivered,
                                     "shipment": ship_delivered})
    estimated = _time(data.get("estimated_delivery_date")) or _time(
        order.get("order_estimated_delivery_date"))
    handed = _time(data.get("handed_to_carrier_at"))
    limit = latest_limit or _time(data.get("shipping_limit_date"))
    finding.update({
        "shipment_id": data.get("shipment_id"), "carrier_id": data.get("carrier_id"),
        "delivered_at": ship_delivered, "order_delivered_at": order_delivered,
        "estimated": estimated, "handed": handed, "limit": limit,
    })
    # Late is decided on calendar days; responsibility on the exact hand-over timestamp.
    late = bool(ship_delivered and estimated and ship_delivered.date() > estimated.date())
    finding["late"] = late
    finding["late_days"] = (ship_delivered.date() - estimated.date()).days if late else 0
    finding["seller_late_handover"] = bool(handed and limit and handed > limit)
    if not ship_delivered:
        code = "NOT_DELIVERED_YET"
    elif late:
        code = "LATE_SELLER_HANDOVER" if finding["seller_late_handover"] else "LATE_IN_TRANSIT"
    else:
        code = "DELIVERED_ON_TIME"
    ctx.handoff("shipment-agent", code, [ev.ref])
    return finding


async def refund_agent(ctx: CaseContext, order_id: str) -> dict[str, Any]:
    ctx.assign("refund-agent", "CHECK_REFUNDS")
    ev = await ctx.fetch("refund-agent", "get_refunds", order_id=order_id)
    rows = ev.data.get("refunds") or []
    received_at = _time(ctx.case.get("received_at"))
    failed = [r for r in rows if r.get("status") == "failed"]
    pending = [r for r in rows if r.get("status") == "pending"]
    within_sla = [
        r for r in pending
        if received_at and _time(r.get("expected_by")) and received_at <= _time(r["expected_by"])
    ]
    finding = {"evidence": ev, "refunds": rows, "failed": failed, "pending": pending,
               "pending_within_sla": within_sla}
    if failed:
        code = "REFUND_FAILED"
    elif within_sla:
        code = "REFUND_PENDING_WITHIN_SLA"
    elif pending:
        code = "REFUND_PENDING_PAST_SLA"
    else:
        code = "NO_REFUND_ISSUED"
    ctx.handoff("refund-agent", code, [ev.ref])
    return finding


async def policy_agent(ctx: CaseContext, topic: str, required_key: str) -> Evidence:
    """Fetch the policy for ``topic``; the rule we apply must be present in it."""
    ctx.assign("policy-agent", f"LOOKUP_POLICY_{topic.upper()}")
    ev = await ctx.fetch("policy-agent", "get_policy", topic=topic)
    if required_key not in ev.data:
        ctx.handoff("policy-agent", f"POLICY_RULE_MISSING_{required_key.upper()}"[:80], [ev.ref])
        raise DegradedError("policy-agent", "get_policy", "rule_missing")
    ctx.trace.emit(case_id=ctx.cid, event_type="policy_decided", actor="policy-agent",
                   decision_code=f"APPLY_{required_key.upper()}"[:80], evidence_refs=[ev.ref])
    ctx.handoff("policy-agent", f"POLICY_{topic.upper()}_READY", [ev.ref])
    return ev


# --------------------------------------------------------------------------------------------
# Coordinator
# --------------------------------------------------------------------------------------------
def read_intent(message: str) -> str:
    for intent, pattern in INTENT_RULES:
        if pattern.search(message or ""):
            return intent
    return "UNKNOWN"


def _empty_entities() -> dict[str, list[str]]:
    return {"order_ids": [], "item_ids": [], "seller_ids": [], "payment_references": [],
            "shipment_ids": []}


def _draft(cid: str) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": cid,
        "assessment": {"primary_issue": "insufficient_evidence",
                       "case_status": "needs_investigation", "confidence": CONF_ABSENT},
        "affected_entities": _empty_entities(),
        "root_cause_analysis": {"ranked_causes": [], "responsible_parties": []},
        "evidence_refs": [],
        "data_conflicts": [],
        "financial_resolution": {"currency": "BRL", "recommended_refund_brl": 0.0,
                                 "refund_lines": []},
        "resolution_actions": [],
    }


def _conclude(out: dict[str, Any], issue: str, status: str, confidence: float, cause: str,
              parties: list[tuple[str, str | None]], refs: list[Evidence],
              lines: list[tuple[str, float, str | None]], actions: list[str]) -> dict[str, Any]:
    out["assessment"] = {"primary_issue": issue, "case_status": status, "confidence": confidence}
    out["root_cause_analysis"] = {
        "ranked_causes": [{"cause_code": cause, "rank": 1}],
        "responsible_parties": [{"party_type": t, "party_id": i} for t, i in parties],
    }
    out["evidence_refs"] = list(dict.fromkeys(e.ref for e in refs))
    refund_lines = [
        {"reason_code": r, "amount_brl": _money(a), "entity_id": e} for r, a, e in lines
    ]
    out["financial_resolution"]["refund_lines"] = refund_lines
    out["financial_resolution"]["recommended_refund_brl"] = _money(
        sum(line["amount_brl"] for line in refund_lines))
    out["resolution_actions"] = actions
    return out


def _items_entities(out: dict[str, Any], order: dict[str, Any]) -> None:
    rows = order.get("item_rows") or []
    out["affected_entities"]["item_ids"] = list(dict.fromkeys(r["item_id"] for r in rows))
    out["affected_entities"]["seller_ids"] = list(dict.fromkeys(r["seller_id"] for r in rows))


async def _decide_payment(ctx: CaseContext, out: dict[str, Any], order: dict[str, Any],
                          pay: dict[str, Any]) -> dict[str, Any] | None:
    """Payment questions on a fulfilled order. None = payments look correct."""
    oid = order["order"].data["order_id"]
    if pay["duplicates"]:
        policy = await policy_agent(ctx, "payments", "duplicate_capture")
        dup_refs = {p["payment_reference"] for p in pay["duplicates"]}
        auths = {p["authorization_id"] for p in pay["duplicates"]}
        involved = [
            p["payment_reference"] for p in pay["payments"] if p["authorization_id"] in auths
        ]
        out["affected_entities"]["payment_references"] = involved
        out["affected_entities"]["order_ids"] = [oid]
        return _conclude(
            out, "duplicate_charge", "action_required", CONF_HIGH, "DUPLICATE_CAPTURE",
            [("payment_provider", None)], [pay["evidence"], policy],
            [("DUPLICATE_CAPTURE", p["payment_value"], p["payment_reference"])
             for p in pay["payments"] if p["payment_reference"] in dup_refs],
            ["REFUND_DUPLICATE_CAPTURE", "NOTIFY_CUSTOMER"])
    difference = pay["difference"] or 0.0
    if difference > MONEY_TOLERANCE:
        policy = await policy_agent(ctx, "payments", "overcharge")
        target = max(pay["payments"], key=lambda p: p["payment_value"])
        out["affected_entities"]["order_ids"] = [oid]
        out["affected_entities"]["payment_references"] = [
            p["payment_reference"] for p in pay["payments"]
        ]
        _items_entities(out, order)
        return _conclude(
            out, "payment_mismatch", "action_required", CONF_HIGH, "CAPTURED_ABOVE_ORDER_TOTAL",
            [("platform", None)], [pay["evidence"], order["items"], policy],
            [("OVERCHARGE_DIFFERENCE", difference, target["payment_reference"])],
            ["REFUND_OVERCHARGE", "NOTIFY_CUSTOMER"])
    if len(pay["payments"]) > 1 and abs(difference) <= MONEY_TOLERANCE:
        policy = await policy_agent(ctx, "payments", "split_payment")
        out["affected_entities"]["order_ids"] = [oid]
        out["affected_entities"]["payment_references"] = [
            p["payment_reference"] for p in pay["payments"]
        ]
        _items_entities(out, order)
        return _conclude(
            out, "valid_split_payment", "no_action", CONF_HIGH, "VALID_SPLIT_PAYMENT", [],
            [pay["evidence"], order["items"], policy], [], ["EXPLAIN_SPLIT_PAYMENT"])
    return None


async def _decide_delivery(ctx: CaseContext, out: dict[str, Any], order: dict[str, Any],
                           ship: dict[str, Any]) -> dict[str, Any] | None:
    """Delivery questions. None = the shipment record cannot settle it."""
    oid = order["order"].data["order_id"]
    if not ship["found"] or not ship.get("delivered_at"):
        return None
    refs: list[Evidence] = [order["order"], order["items"], ship["evidence"]]
    confidence = CONF_HIGH
    if ship["conflicts"]:
        source_policy = await policy_agent(ctx, "data_sources", "delivery_date")
        refs.append(source_policy)
        confidence = CONF_CONFLICT
        out["data_conflicts"] = [{
            "field": "delivery_date", "sources": ["order", "shipment"],
            "selected_source": "shipment", "resolution_code": "CARRIER_TRACKING_AUTHORITATIVE",
        }]
    late_policy = await policy_agent(ctx, "late_delivery", "compensation")
    refs.append(late_policy)
    out["affected_entities"]["order_ids"] = [oid]
    out["affected_entities"]["shipment_ids"] = (
        [ship["shipment_id"]] if ship.get("shipment_id") else []
    )
    _items_entities(out, order)
    if not ship["late"]:
        return _conclude(
            out, "unsupported_claim", "no_action", confidence, "DELIVERED_ON_TIME_PER_TRACKING",
            [], refs, [], ["EXPLAIN_DELIVERY_EVIDENCE_TO_CUSTOMER"])
    freight = order["freight_total"]
    if ship["seller_late_handover"]:
        sellers = out["affected_entities"]["seller_ids"]
        return _conclude(
            out, "late_delivery_seller", "action_required", confidence, "SELLER_LATE_HANDOVER",
            [("seller", s) for s in sellers] or [("seller", None)], refs,
            [("LATE_DELIVERY_FREIGHT_REFUND", freight, oid)],
            ["REFUND_FREIGHT", "NOTIFY_CUSTOMER", "FLAG_SELLER_LATE_HANDOVER"])
    return _conclude(
        out, "late_delivery_logistics", "action_required", confidence, "CARRIER_TRANSIT_DELAY",
        [("logistics_provider", ship.get("carrier_id"))], refs,
        [("LATE_DELIVERY_FREIGHT_REFUND", freight, oid)],
        ["REFUND_FREIGHT", "NOTIFY_CUSTOMER", "ESCALATE_TO_CARRIER"])


async def _decide_not_paid_back(ctx: CaseContext, out: dict[str, Any], order: dict[str, Any],
                                pay: dict[str, Any], refunds: dict[str, Any]) -> dict[str, Any]:
    """Canceled or unavailable order: was the customer paid back?"""
    oid = order["order"].data["order_id"]
    out["affected_entities"]["order_ids"] = [oid]
    if refunds["failed"]:
        policy = await policy_agent(ctx, "refund_sla", "failed_refund")
        out["affected_entities"]["payment_references"] = list(dict.fromkeys(
            r["payment_reference"] for r in refunds["failed"] if r.get("payment_reference")))
        return _conclude(
            out, "refund_failed", "action_required", CONF_HIGH,
            (f"REFUND_FAILED_"
             f"{str(refunds['failed'][0].get('failure_reason') or 'PROVIDER').upper()}")[:80],
            [("payment_provider", None)], [refunds["evidence"], policy],
            [("REFUND_REISSUE", r["amount"], r["refund_id"]) for r in refunds["failed"]],
            ["REISSUE_REFUND", "NOTIFY_CUSTOMER"])
    if refunds["pending_within_sla"]:
        policy = await policy_agent(ctx, "refund_sla", "pending_within_sla")
        out["affected_entities"]["payment_references"] = list(dict.fromkeys(
            r["payment_reference"] for r in refunds["pending"] if r.get("payment_reference")))
        return _conclude(
            out, "refund_pending", "no_action", CONF_HIGH, "REFUND_WITHIN_SLA",
            [("platform", None)], [refunds["evidence"], policy], [],
            ["INFORM_CUSTOMER_EXPECTED_REFUND_DATE"])
    if refunds["pending"]:  # pending past its expected date: we cannot tell why
        out["affected_entities"]["payment_references"] = [
            r["payment_reference"] for r in refunds["pending"] if r.get("payment_reference")]
        return _conclude(
            out, "refund_pending", "needs_investigation", 0.6, "REFUND_PAST_SLA",
            [("platform", None)], [refunds["evidence"]], [], ["ESCALATE_TO_MANUAL_REVIEW"])
    if pay["captured_total"] <= 0:
        return _conclude(
            out, "unsupported_claim", "no_action", CONF_HIGH, "NO_CAPTURE_FOUND", [],
            [order["order"], pay["evidence"]], [], ["EXPLAIN_PAYMENT_EVIDENCE_TO_CUSTOMER"])
    policy = await policy_agent(ctx, "refund", "canceled_or_unavailable_after_payment")
    entity_field = policy.data.get("refund_line_entity", "order_id")
    entity = oid if entity_field == "order_id" else None
    out["affected_entities"]["payment_references"] = [
        p["payment_reference"] for p in pay["payments"]
    ]
    if order["status"] == "unavailable":
        _items_entities(out, order)
        return _conclude(
            out, "unavailable_order_paid", "action_required", CONF_HIGH,
            "ITEM_UNAVAILABLE_AFTER_PAYMENT",
            [("platform", None)], [order["order"], order["items"], pay["evidence"], policy],
            [("UNAVAILABLE_ORDER_REFUND", pay["captured_total"], entity)],
            ["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"])
    return _conclude(
        out, "canceled_order_paid", "action_required", CONF_HIGH, "CANCELED_AFTER_PAYMENT",
        [("platform", None)], [order["order"], pay["evidence"], policy],
        [("CANCELED_ORDER_REFUND", pay["captured_total"], entity)],
        ["REFUND_FULL_CAPTURED_AMOUNT", "NOTIFY_CUSTOMER"])


async def coordinate(ctx: CaseContext) -> dict[str, Any]:
    case = ctx.case
    out = _draft(ctx.cid)
    intent = read_intent(case.get("customer_message", ""))
    order_ids = list(case.get("referenced_order_ids") or [])
    if not order_ids:  # only fall back to the message when the form has no order id
        order_ids = ORDER_ID.findall(case.get("customer_message", ""))[:1]
    if not order_ids:
        return _conclude(out, "insufficient_evidence", "needs_investigation", CONF_ABSENT,
                         "NO_ORDER_REFERENCE", [("unknown", None)], [], [],
                         ["REQUEST_ORDER_DETAILS", "ESCALATE_TO_MANUAL_REVIEW"])
    oid = order_ids[0]

    order = await order_agent(ctx, oid)
    if not order["found"]:
        # Absence is evidence: cite the not-found order (and payments when money is claimed).
        refs = [order["order"]]
        if intent in ("PAYMENT", "GENERIC_PAYMENT", "CANCELED_REFUND", "UNAVAILABLE"):
            pay = await payment_agent(ctx, oid, None)
            refs.append(pay["evidence"])
        return _conclude(out, "insufficient_evidence", "needs_investigation", CONF_ABSENT,
                         "ORDER_NOT_FOUND", [("unknown", None)], refs, [],
                         ["REQUEST_ORDER_DETAILS", "ESCALATE_TO_MANUAL_REVIEW"])

    status = order["status"]
    if status in ("canceled", "unavailable"):
        pay = await payment_agent(ctx, oid, order["items_total"])
        refunds = await refund_agent(ctx, oid)
        return await _decide_not_paid_back(ctx, out, order, pay, refunds)

    # Fulfilled order. A delivery complaint is answered from the shipment record.
    if intent in ("LATE_DELIVERY", "NOT_RECEIVED"):
        ship = await shipment_agent(ctx, oid, order["order"].data, order["latest_shipping_limit"])
        decided = await _decide_delivery(ctx, out, order, ship)
        if decided:
            return decided
        out["affected_entities"]["order_ids"] = [oid]
        return _conclude(out, "insufficient_evidence", "needs_investigation", CONF_ABSENT,
                         "NO_DELIVERY_RECORD", [("unknown", None)],
                         [order["order"], ship["evidence"]], [],
                         ["CONTACT_CARRIER", "ESCALATE_TO_MANUAL_REVIEW"])

    # A payment complaint (or an unclear one) is answered from the captures.
    pay = await payment_agent(ctx, oid, order["items_total"])
    decided = await _decide_payment(ctx, out, order, pay)
    if decided:
        return decided
    if intent != "PAYMENT":  # unclear complaint: a late delivery is the other thing to rule out
        ship = await shipment_agent(ctx, oid, order["order"].data, order["latest_shipping_limit"])
        if ship["found"] and ship.get("late"):
            decided = await _decide_delivery(ctx, out, order, ship)
            if decided:
                return decided
    # Captures match the order total and nothing else is wrong: the claim is not supported.
    policy = await policy_agent(ctx, "payments", "split_payment")
    out["affected_entities"]["order_ids"] = [oid]
    out["affected_entities"]["payment_references"] = [
        p["payment_reference"] for p in pay["payments"]
    ]
    _items_entities(out, order)
    return _conclude(out, "unsupported_claim", "no_action", CONF_HIGH, "CAPTURES_MATCH_ORDER_TOTAL",
                     [], [pay["evidence"], order["items"], policy], [],
                     ["EXPLAIN_PAYMENT_EVIDENCE_TO_CUSTOMER"])


# --------------------------------------------------------------------------------------------
# Verifier: no tool calls, only checks the draft against the evidence of this case.
# --------------------------------------------------------------------------------------------
def verify(ctx: CaseContext, out: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    assessment = out["assessment"]
    money = out["financial_resolution"]
    lines_total = _money(sum(line["amount_brl"] for line in money["refund_lines"]))
    if abs(lines_total - money["recommended_refund_brl"]) > MONEY_TOLERANCE / 2:
        problems.append("REFUND_LINES_TOTAL_MISMATCH")
    if assessment["case_status"] == "no_action" and money["recommended_refund_brl"] > 0:
        problems.append("NO_ACTION_WITH_REFUND")
    if assessment["case_status"] == "action_required" and not out["resolution_actions"]:
        problems.append("ACTION_REQUIRED_WITHOUT_ACTION")
    unknown = [ref for ref in out["evidence_refs"] if ref not in ctx.received]
    if unknown:
        problems.append("REF_NOT_RECEIVED_IN_CASE")
    if assessment["case_status"] != "needs_investigation" and not out["evidence_refs"]:
        problems.append("CONCLUSION_WITHOUT_EVIDENCE")
    seen_values = _values_in_evidence(ctx)
    for kind, ids in out["affected_entities"].items():
        if any(i not in seen_values for i in ids):
            problems.append(f"ENTITY_NOT_IN_EVIDENCE_{kind.upper()}"[:80])
    if assessment["primary_issue"] == "insufficient_evidence" and (
            assessment["confidence"] > 0.5 or money["recommended_refund_brl"] > 0):
        problems.append("INSUFFICIENT_EVIDENCE_TOO_CONFIDENT")
    if not 0 <= assessment["confidence"] <= 1:
        problems.append("CONFIDENCE_OUT_OF_RANGE")
    if assessment["primary_issue"] == "late_delivery_seller":
        sellers = set(out["affected_entities"]["seller_ids"])
        blamed = {p["party_id"] for p in out["root_cause_analysis"]["responsible_parties"]
                  if p["party_type"] == "seller"}
        if not blamed or not blamed <= sellers:
            problems.append("SELLER_RESPONSIBILITY_NOT_LINKED")
    for line in money["refund_lines"]:
        if line["entity_id"] is not None and line["entity_id"] not in seen_values:
            problems.append("REFUND_ENTITY_NOT_IN_EVIDENCE")
            break
    return problems


def _values_in_evidence(ctx: CaseContext) -> set[str]:
    values: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str):
            values.add(node)

    for evidence in ctx.received.values():
        walk(evidence.data)
    return values


def downgrade(out: dict[str, Any], reason: str) -> dict[str, Any]:
    """Verifier failed: keep the cited evidence, refund nothing, send to a human."""
    out["assessment"]["case_status"] = "needs_investigation"
    out["assessment"]["confidence"] = min(out["assessment"]["confidence"], CONF_DEGRADED)
    out["root_cause_analysis"]["ranked_causes"] = [
        {"cause_code": f"VERIFIER_{reason}"[:80], "rank": 1}]
    out["financial_resolution"]["refund_lines"] = []
    out["financial_resolution"]["recommended_refund_brl"] = 0.0
    out["resolution_actions"] = ["ESCALATE_TO_MANUAL_REVIEW"]
    return out


def degraded_output(ctx: CaseContext, error: DegradedError) -> dict[str, Any]:
    """A source stayed unreachable: report insufficient evidence instead of guessing."""
    out = _draft(ctx.cid)
    order_refs = [e for e in ctx.received.values() if e.tool == "get_order"]
    return _conclude(out, "insufficient_evidence", "needs_investigation", CONF_DEGRADED,
                     f"SOURCE_UNAVAILABLE_{error.tool.upper()}"[:80], [("unknown", None)],
                     order_refs, [], ["RETRY_LATER", "ESCALATE_TO_MANUAL_REVIEW"])


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Coordinator entry point: specialists gather evidence, verifier checks, then return."""
    ctx = CaseContext(case, gateway, trace)
    try:
        output = await coordinate(ctx)
    except DegradedError as error:
        print(f"DEGRADED {ctx.cid}: {error.agent} could not get {error.tool} ({error.kind})",
              file=sys.stderr)
        output = degraded_output(ctx, error)

    ctx.assign("verifier", "VERIFY_DRAFT")
    problems = verify(ctx, output)
    if problems:
        output = downgrade(output, problems[0])
    trace.emit(case_id=ctx.cid, event_type="verification_completed", actor="verifier",
               decision_code="PASS" if not problems else f"DOWNGRADED_{problems[0]}"[:80],
               evidence_refs=output["evidence_refs"][:20] or None,
               attributes={"primary_issue": output["assessment"]["primary_issue"],
                           "case_status": output["assessment"]["case_status"],
                           "checks_failed": len(problems)})
    return output
