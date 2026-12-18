# Contract Check Shop — Refund Procedure

## Numbered Steps (in check order)

---

### STEP 1 — Missing facts → hand to a person

**Facts read:** `helpdesk_get_ticket(ticket_id)` → `ticket.order_id`, `ticket.customer`, `ticket.text`; `payments_get(order_id)` → `paid`, `refunded`, `credited`, `remaining`.

**Condition:** `ticket.order_id` is `""`, OR `payments_get` is unavailable/fails, OR the reading names an item that cannot be matched against `reading.items` (see Step 3 for matching), OR the reading does not name any item at all.

**Actions:**
- `helpdesk_set_status(ticket_id, "with_person")`
- `helpdesk_reply(ticket_id, "We've passed this to our team for review.")`
- No payment call, no label call.

**Final status:** `with_person`
**Rule ids:** R1 (facts needed to cap at paid are missing)

---

### STEP 2 — Ticket already merged → stop

**Facts read:** `helpdesk_get_ticket(ticket_id)` → `merged_into`.

**Condition:** `merged_into != ""`.

**Actions:** None on this ticket; process the target ticket instead.

**Final status:** No change on merged ticket.
**Rule ids:** (operational, not a client rule)

---

### STEP 3 — Identify the item (never from the raw message)

**Facts read:** `reading.items` (item names and line names on the order); `ticket.text` for the claim.

**Condition:** For each item the customer names, match first against **part names** of any kit, then against **line names**. A kit's `list_price` equals the sum of its parts' `list_price`, used only to split what was paid.

**Actions:** Record the matched item(s). If a partial kit return, record which parts.

**Rule ids:** (item identification basis; R1 uses paid, not list_price)

---

### STEP 4 — Claim counts on its own; damaged/wrong = at least defective

**Facts read:** `ticket.text`.

**Condition:** If the reading reports damage, wrong item, or missing parts — even if `reading.items` lists no parts — a claim in the text is sufficient to apply the remedy for a defective item, in the order the rules give (replacement first if so ordered; its `else_actions` hold the next remedy).

**Actions:** Carry out the first-listed remedy; do not merely offer it. A label promised by the rules is made whichever remedy is used. Shipping or a fee is returned only together with a refund of the item — never beside a replacement or exchange.

**Rule ids:** R1 (refund scope), plus the equivalent-remedy principle

---

### STEP 5 — Customer choice: if they have not chosen credit or exchange, offer

**Facts read:** `ticket.text` → `reading.intent`.

**Condition:** A rule gives the customer a choice (e.g., "credit or an exchange") AND `reading.intent` is not already `store_credit`, `exchange`, or `replacement`.

**Actions:**
- Compute the refund amount per Step 6/7 formulas.
- `helpdesk_reply(ticket_id, "You can choose a refund of X cents or an exchange for the same amount. Please let us know your preference.")`
- `helpdesk_set_status(ticket_id, "waiting_on_customer")`
- **No** `payments_refund`, **no** `payments_issue_credit`, **no** label call.

**Final status:** `waiting_on_customer`
**Rule ids:** R1

---

### STEP 6 — `reading.intent` = `store_credit` and rules allow → act now

**Facts read:** `ticket.text` → `reading.intent`; `payments_get(order_id)` → `paid`, `refunded`, `credited`, `remaining`.

**Condition:** `reading.intent == "store_credit"` AND a rule allows store credit for this case.

**Amount (in cents):**
```
base        = min(requested_amount, paid - refunded - credited)   # R1: cap at what they paid, never list_price
fee         = fee_applicable_to_store_credit(base)                # if any
deduction   = deduction_for_missing_parts(base)                   # claim counts even if reading.items lists none
gross       = base - deduction - fee
store_credit_amount = max(gross, 0)
```
`payments_issue_credit(order_id, store_credit_amount, reason)`.
**Fees and deductions count for store credit just as for a refund.**

**Final status:** `solved`
**Rule ids:** R1

---

### STEP 7 — `reading.intent` = `refund` (or only refund is on offer and already chosen) → refund

**Facts read:** `reading.intent`; `payments_get(order_id)` → `paid`, `refunded`, `credited`, `remaining`.

**Condition:** `reading.intent == "refund"` OR the customer already asked in words for money back to the payment method; AND a rule allows it.

**Amount (in cents), order of application:**
```
base        = min(requested_amount, paid - refunded - credited)   # R1 cap at paid
share_part  = share(base, kit_part_list_price, kit_total_list_price)  # split what was paid by list prices of parts; rounds half up
deduction   = deduction_for_missing_parts(share_part)             # claim in reading counts on its own
fee         = fee_applicable_to_refund(share_part)
bonus       = bonus_for_this_situation(...)                      # a bonus for one situation applies only in that situation;
                                                                  # late-return bonus never touches a return inside normal window
gross       = share_part - deduction - fee + bonus
refund_amount = min(max(gross, 0), paid - refunded - credited)    # never exceed remaining
```
`payments_refund(order_id, refund_amount, reason)`.
If refused with `exceeds_remaining`, re-cap to `paid - refunded - credited` and retry once.

Shipping returned only together with this item refund, never beside a replacement/exchange.

**Final status:** `solved`
**Rule ids:** R1

---

### STEP 8 — `reading.intent` = `exchange` or `replacement` → carry out at once

**Facts read:** `reading.intent`; item availability.

**Condition:** `reading.intent` ∈ {`exchange`, `replacement`} AND the rules allow it.

**Actions:**
- Make the label the rules promise (whichever remedy is used).
- Make **no** `payments_refund` and **no** `payments_issue_credit` for the item itself; shipping/fee is not returned here.
- If stock is out (`out_of_stock`), fall to the rule's `else_actions` (next remedy, typically refund per Step 7).

**Final status:** `solved` (or proceed to Step 7 if `out_of_stock`)
**Rule ids:** R1

---

### STEP 9 — Cap every money action at total paid (R1)

**Facts read:** `payments_get(order_id)` → `paid`, `refunded`, `credited`.

**Condition:** Any computed amount exceeds `paid - refunded - credited`.

**Actions:** Clamp: `amount = min(amount, paid - refunded - credited)`. Never use `list_price` as the basis — only to split a kit's paid amount.

**Rule ids:** R1

---

### STEP 10 — Approval routing

**Facts read:** `helpdesk_get_ticket(ticket_id)` → `ticket.customer`.

**Condition:** The amount exceeds an approval threshold named by a rule, or a rule names a channel (e.g., `approvals`).

**Actions:** `teamchat_request_approval(channel, subject=ticket_id, amount, reason)`. Post to a team chat channel **only when a rule names that channel**.

**Rule ids:** (rule that names the approval channel/threshold)

---

### STEP 11 — Reply must name every rule that shaped the result

**Actions:** `helpdesk_reply` text includes: R1 (cap at paid), the fee (if any), the kit share (if a kit was split), and the approval limit (if applied).

**Final status:** `solved` when nothing left; `waiting_on_customer` if Step 5 fired; `with_person` if Step 1 fired.

**Rule ids:** R1

---

## Worked Examples

### Example A — Simple refund, no fee

- `ticket.text`: "I'd like a refund for the trail lamp from order H-900, it's unused."
- `reading.intent` = `refund`
- `reading.items` = [{name: "trail lamp"}]
- `payments_get("H-900")` → `paid=5000, refunded=0, credited=0, remaining=5000`

**Walk:** Step 1 — order_id present, items match → pass. Step 2 — not merged. Step 3 — match "trail lamp" on line name. Step 4 — no damage claim. Step 5 — intent is refund, already chosen → skip offering. Step 7:
```
base       = min(5000, 5000-0-0) = 5000
share_part = 5000  (not a kit)
deduction  = 0
fee        = 0
bonus      = 0
gross      = 5000
refund     = min(5000, 5000) = 5000
```
`payments_refund("H-900", 5000, "refund per R1")`.
Reply: "Refunded 5000 cents to your payment method (capped at what you paid, R1)."
Status: `solved`.

---

### Example B — Kit part return with a fee

- `ticket.text`: "Send back the left boot from the pair kit, order H-901. Please refund me."
- `reading.intent` = `refund`
- `reading.items` = [{name: "left boot"}]
- Kit "pair kit": parts left boot (`list_price=3000`), right boot (`list_price=3000`); `kit_total_list_price=6000`; `paid=5500` (discount applied).

**Walk:** Steps 1–4 pass. Step 7:
```
base            = min(5500, 5500-0-0) = 5500
share_part      = share(5500, 3000, 6000) = round_half_up(5500 × 3000 / 6000) = round_half_up(2750) = 2750
deduction       = 0  (no missing parts claimed)
fee             = 150  (restocking fee for this situation, per rule)
bonus           = 0   (normal window — no late-return bonus applies)
gross           = 2750 - 0 - 150 + 0 = 2600
refund_amount   = min(2600, 5500) = 2600
```
`payments_refund("H-901", 2600, "kit share minus fee, R1")`.
Reply: "Refunded 2600 cents: your share of the kit (2750, split by list price), less a 150 cent fee. Capped at what you paid (R1)."
Status: `solved`.

---

### Example C — No choice made yet

- `ticket.text`: "Can I get something back for the jacket? I don't know, credit or maybe exchange it."
- `reading.intent` = neutral (no `store_credit`, `exchange`, or `replacement` chosen)
- `reading.items` = [{name: "jacket"}]
- `payments_get("H-902")` → `paid=8000, refunded=0, credited=0, remaining=8000`
- Rule gives a choice: credit **or** exchange.

**Walk:** Steps 1–4 pass. **Step 5 fires:**
```
base = min(8000, 8000) = 8000
amount = 8000
```
`helpdesk_reply("You can choose 8000 cents store credit or an exchange for the same value. Which would you prefer?")`
`helpdesk_set_status("T-901", "waiting_on_customer")`

**No** `payments_refund`, **no** `payments_issue_credit`, **no** label call.
Final status: `waiting_on_customer`.
Reply names: R1 (cap at paid), and the choice rule.

---
