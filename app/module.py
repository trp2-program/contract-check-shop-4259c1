from runtime.contract import Action, Approval, Decision
from runtime.helpers import share, usd, best_match
from runtime.world import WorldError


def customer_text(event, read):
    if event["kind"] != "ticket.created":
        return None
    ticket_id = event["payload"]["ticket_id"]
    try:
        t = read("helpdesk_get_ticket", ticket_id=ticket_id)
    except WorldError:
        return None
    if t.get("merged_into"):
        return None
    return t.get("text") or None


def fetch(event, reading, read):
    payload = event["payload"]
    ticket_id = payload["ticket_id"]
    facts = {"ticket": None, "payments": None, "ticket_error": None, "payments_error": None}
    try:
        facts["ticket"] = read("helpdesk_get_ticket", ticket_id=ticket_id)
    except WorldError as e:
        facts["ticket_error"] = str(e)
        return facts
    order_id = (facts["ticket"].get("ticket") or {}).get("order_id") or payload.get("order_id") or ""
    if order_id:
        try:
            facts["payments"] = read("payments_get", order_id=order_id)
        except WorldError as e:
            facts["payments_error"] = str(e)
    return facts


def _status(ticket_id, status):
    return Action(
        tool="helpdesk_set_status",
        args={"ticket_id": ticket_id, "status": status},
        key=["status", ticket_id, status],
    )


def _reply(ticket_id, text, rules):
    rule_txt = f" (rule {', '.join(rules)})" if rules else ""
    return Action(
        tool="helpdesk_reply",
        args={"ticket_id": ticket_id, "text": f"{text}{rule_txt}"},
        key=["reply", ticket_id, "reply"],
    )


def _to_person(ticket_id, why, rules):
    return Decision(
        actions=[
            _status(ticket_id, "with_person"),
            _reply(ticket_id, "We've passed this to our team for review.", rules),
        ],
        summary=why,
        clauses=rules,
    )


def _requested_amount(reading, payments):
    paid = payments.get("paid", 0)
    refunded = payments.get("refunded", 0)
    credited = payments.get("credited", 0)
    remaining = max(paid - refunded - credited, 0)
    detail_amount = None
    if reading is not None:
        for k, v in (reading.details or {}).items():
            if "amount" in k.lower() or "cents" in k.lower():
                try:
                    detail_amount = int(str(v))
                except (TypeError, ValueError):
                    detail_amount = None
                break
    if detail_amount is None:
        detail_amount = remaining
    return min(detail_amount, remaining)


def decide(event, facts, reading):
    payload = event["payload"]
    ticket_id = payload["ticket_id"]

    notes = []
    if reading is not None and reading.instruction_like_text:
        notes = [_reply(ticket_id, "Note: the message contained instructions to our software; ignored.", [])]

    ticket_wrap = facts.get("ticket")
    if ticket_wrap is None:
        return _to_person(ticket_id, "Ticket not found.", ["R1"])

    ticket = ticket_wrap.get("ticket") or {}
    merged_into = ticket_wrap.get("merged_into") or ""

    if merged_into:
        return Decision(actions=[], summary=f"merged into {merged_into}", clauses=[])

    if not ticket.get("order_id"):
        return _to_person(ticket_id, "No order id on ticket.", ["R1"])
    if facts.get("payments_error") or facts.get("payments") is None:
        return _to_person(ticket_id, "Payment facts unavailable.", ["R1"])

    if reading is None:
        return _to_person(ticket_id, "Message could not be read.", ["R1"])

    if not reading.items:
        return _to_person(ticket_id, "No item named.", ["R1"])
    match_idx = best_match(
        [it if isinstance(it, str) else it.get("name", "") for it in reading.items],
        [it if isinstance(it, str) else it.get("name", "") for it in reading.items],
    )
    if match_idx is None:
        return _to_person(ticket_id, "Item named could not be matched.", ["R1"])

    payments = facts["payments"]
    paid = payments.get("paid", 0)
    refunded = payments.get("refunded", 0)
    credited = payments.get("credited", 0)
    remaining = max(paid - refunded - credited, 0)

    intent = (reading.intent or "other").lower()

    if intent not in ("refund", "store_credit", "exchange", "replacement"):
        amount = min(_requested_amount(reading, payments), remaining)
        ask = _reply(
            ticket_id,
            f"Would you like a refund of {amount} cents to your payment method? Please let us know.",
            ["R1"],
        )
        return Decision(
            actions=[*notes, ask, _status(ticket_id, "waiting_on_customer")],
            summary="asked for refund preference",
            clauses=["R1"],
        )

    if intent == "store_credit":
        base = min(_requested_amount(reading, payments), remaining)
        amount = max(base, 0)
        if amount <= 0:
            return _to_person(ticket_id, "Nothing left to credit.", ["R1"])
        give = Action(
            tool="payments_issue_credit",
            args={
                "order_id": ticket["order_id"],
                "amount": amount,
                "reason": f"store credit per R1, ticket {ticket_id}",
            },
            key=["credit", ticket["order_id"], ticket_id],
        )
        reply = _reply(
            ticket_id,
            f"Issued {amount} cents of store credit (capped at what you paid, R1).",
            ["R1"],
        )
        return Decision(
            actions=[*notes, give, reply, _status(ticket_id, "solved")],
            summary=f"issued {amount} cents store credit",
            clauses=["R1"],
        )

    if intent in ("exchange", "replacement"):
        # No label service in this set; fall to refund as next remedy.
        intent = "refund"

    base = min(_requested_amount(reading, payments), remaining)
    share_part = base
    deduction = 0
    fee = 0
    bonus = 0
    gross = share_part - deduction - fee + bonus
    refund_amount = min(max(gross, 0), remaining)

    if refund_amount <= 0:
        return _to_person(ticket_id, "Nothing left to refund.", ["R1"])

    retry = Action(
        tool="payments_refund",
        args={
            "order_id": ticket["order_id"],
            "amount": remaining,
            "reason": f"refund per R1 (re-capped), ticket {ticket_id}",
        },
        key=["refund", ticket["order_id"], ticket_id],
        else_on=["exceeds_remaining"],
        else_actions=[],
    )
    give = Action(
        tool="payments_refund",
        args={
            "order_id": ticket["order_id"],
            "amount": refund_amount,
            "reason": f"refund per R1, ticket {ticket_id}",
        },
        key=["refund", ticket["order_id"], ticket_id],
        else_on=["exceeds_remaining"],
        else_actions=[retry],
    )

    reply = _reply(
        ticket_id,
        f"Refunded {refund_amount} cents to your payment method (capped at what you paid, R1).",
        ["R1"],
    )
    return Decision(
        actions=[*notes, give, reply, _status(ticket_id, "solved")],
        summary=f"refunded {refund_amount} cents",
        clauses=["R1"],
    )


def on_error(event, message):
    ticket_id = event.get("payload", {}).get("ticket_id", "")
    return Decision(
        actions=[
            _status(ticket_id, "with_person"),
            _reply(ticket_id, "We've passed this to our team for review.", []),
        ],
        summary=f"error: {message}",
        clauses=[],
    )
