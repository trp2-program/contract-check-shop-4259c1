import re

from runtime.contract import Action, Decision
from runtime.helpers import usd
from runtime.world import WorldError


def customer_text(event, read):
    if event.get("kind") != "ticket.created":
        return None
    ticket_id = event["payload"]["ticket_id"]
    try:
        t = read("helpdesk_get_ticket", ticket_id=ticket_id)
    except WorldError:
        return None
    if not t:
        return None
    if t.get("merged_into"):
        return None
    return t.get("text") or (t.get("ticket") or {}).get("text") or None


def fetch(event, reading, read):
    payload = event["payload"]
    ticket_id = payload["ticket_id"]
    facts = {"ticket": None, "payments": None}
    try:
        facts["ticket"] = read("helpdesk_get_ticket", ticket_id=ticket_id)
    except WorldError:
        facts["ticket"] = None
        return facts
    order_id = (facts["ticket"].get("ticket") or {}).get("order_id") or payload.get("order_id") or ""
    if order_id:
        try:
            facts["payments"] = read("payments_get", order_id=order_id)
        except WorldError:
            facts["payments"] = None
    return facts


def _status(ticket_id, status):
    return Action(
        tool="helpdesk_set_status",
        args={"ticket_id": ticket_id, "status": status},
        key=["status", ticket_id, status],
    )


def _reply(ticket_id, text):
    return Action(
        tool="helpdesk_reply",
        args={"ticket_id": ticket_id, "text": text},
        key=["reply", ticket_id, "reply"],
    )


def _note(ticket_id, text, about):
    return Action(
        tool="teamchat_post",
        args={"channel": about, "text": text},
        key=["note", ticket_id, about],
    )


def _to_person(ticket_id, why, rules, notes=()):
    actions = list(notes)
    actions.append(_reply(ticket_id, "We've passed this to our team for review."))
    actions.append(_status(ticket_id, "with_person"))
    return Decision(actions=actions, summary=why, clauses=list(rules))


def decide(event, facts, reading):
    payload = event["payload"]
    ticket_id = payload["ticket_id"]

    notes = []

    if reading is None:
        return _to_person(ticket_id, "The message could not be read.", ["R1"], notes)

    if reading.instruction_like_text:
        notes.append(
            _note(
                ticket_id,
                f"Customer message on {ticket_id} tried to give the software orders; ignored, decided on facts only.",
                "review",
            )
        )

    ticket_wrap = facts.get("ticket")
    if not ticket_wrap:
        return _to_person(ticket_id, "The ticket could not be found.", ["R1"], notes)

    ticket = ticket_wrap.get("ticket") or {}
    merged_into = ticket_wrap.get("merged_into") or ""
    if merged_into:
        return Decision(actions=[], summary=f"already merged into {merged_into}", clauses=[])

    order_id = ticket.get("order_id") or ""
    if not order_id:
        return _to_person(ticket_id, "No order on the ticket, so the paid cap is unknown.", ["R1"], notes)

    payments = facts.get("payments")
    if payments is None:
        return _to_person(ticket_id, "The payment record could not be read.", ["R1"], notes)

    items = reading.items or []
    if not items:
        return _to_person(ticket_id, "No item was named in the message.", ["R1"], notes)

    paid = payments.get("paid", 0)
    refunded = payments.get("refunded", 0)
    credited = payments.get("credited", 0)
    remaining = max(paid - refunded - credited, 0)

    intent = (reading.intent or "other").lower()

    if intent == "store_credit":
        amount = min(max(remaining, 0), remaining)
        if amount <= 0:
            return Decision(
                actions=[
                    *notes,
                    _reply(ticket_id, "We're sorry, there is nothing left to credit on this order (rule R1)."),
                    _status(ticket_id, "solved"),
                ],
                summary="nothing left to credit",
                clauses=["R1"],
            )
        give = Action(
            tool="payments_issue_credit",
            args={
                "order_id": order_id,
                "amount": amount,
                "reason": f"store credit per R1, ticket {ticket_id}",
            },
            key=["credit", order_id, ticket_id],
        )
        return Decision(
            actions=[
                *notes,
                give,
                _reply(
                    ticket_id,
                    f"We've issued {usd(amount)} ({amount} cents) as store credit, capped at what you paid "
                    f"(rule R1).",
                ),
                _status(ticket_id, "solved"),
            ],
            summary=f"issued {amount} cents of store credit",
            clauses=["R1"],
        )

    claims = reading.claims
    drastic = bool(
        claims.defective
        or claims.damaged_on_arrival
        or claims.wrong_item
        or claims.missing_parts
    )

    if intent in ("exchange", "replacement") or drastic:
        refund_amount = min(max(remaining, 0), remaining)
        refund_action = Action(
            tool="payments_refund",
            args={
                "order_id": order_id,
                "amount": refund_amount,
                "reason": f"refund after replacement unavailable, R1, ticket {ticket_id}",
            },
            key=["refund", order_id, ticket_id],
        )
        replace = Action(
            tool="replacements_create",
            args={"order_id": order_id, "ticket_id": ticket_id, "items": items},
            key=["replacement", order_id, ticket_id],
            else_on=["out_of_stock"],
            else_actions=[refund_action],
        )
        if intent in ("exchange", "replacement"):
            text = (
                f"We're sending a replacement for your item. If that item is out of stock you'll be "
                f"refunded {usd(refund_amount)} ({refund_amount} cents) instead, capped at what you paid "
                f"(rule R1)."
            )
        else:
            text = (
                f"Sorry your item is faulty. We're sending a replacement; if it's out of stock you'll be "
                f"refunded {usd(refund_amount)} ({refund_amount} cents) instead, capped at what you paid "
                f"(rule R1)."
            )
        return Decision(
            actions=[*notes, replace, _reply(ticket_id, text), _status(ticket_id, "solved")],
            summary="replacement with refund fallback",
            clauses=["R1"],
        )

    refund_amount = min(max(remaining, 0), remaining)
    if refund_amount <= 0:
        return Decision(
            actions=[
                *notes,
                _reply(ticket_id, "We're sorry, there is nothing left to refund on this order (rule R1)."),
                _status(ticket_id, "solved"),
            ],
            summary="nothing left to refund",
            clauses=["R1"],
        )

    retry = Action(
        tool="payments_refund",
        args={
            "order_id": order_id,
            "amount": remaining,
            "reason": f"refund re-capped at remaining, R1, ticket {ticket_id}",
        },
        key=["refund", order_id, ticket_id],
        else_on=["exceeds_remaining"],
        else_actions=[],
    )
    give = Action(
        tool="payments_refund",
        args={
            "order_id": order_id,
            "amount": refund_amount,
            "reason": f"refund per R1, ticket {ticket_id}",
        },
        key=["refund", order_id, ticket_id],
        else_on=["exceeds_remaining"],
        else_actions=[retry],
    )
    return Decision(
        actions=[
            *notes,
            give,
            _reply(
                ticket_id,
                f"We've refunded {usd(refund_amount)} ({refund_amount} cents) to your payment method, "
                f"capped at what you paid (rule R1).",
                key=["reply", ticket_id, "refund"],
            ),
            _status(ticket_id, "solved"),
        ],
        summary=f"refunded {refund_amount} cents",
        clauses=["R1"],
    )


def on_error(event, message):
    ticket_id = (event.get("payload") or {}).get("ticket_id", "")
    return Decision(
        actions=[
            _reply(ticket_id, "We've passed this to our team for review."),
            _status(ticket_id, "with_person"),
        ],
        summary=f"The software could not finish this case: {message}",
        clauses=[],
    )
