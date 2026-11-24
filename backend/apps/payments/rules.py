"""
The payment decision rules, with NO database and NO Django, so every situation
can be tested exhaustively. services.py applies these decisions inside locked
database transactions.

Safety principles:
  * Money received is never ignored: if it cannot be applied to the order it is
    flagged "refund due".
  * Decisions are snapshots (not additions), so applying the same gateway
    answer twice gives the same result.
  * A PAID payment is never downgraded by a later FAILED/EXPIRED message.
  * Once a refund is marked DONE, nothing may change that payment again.
"""
from dataclasses import dataclass, replace
from decimal import Decimal

TWO = Decimal('0.01')
ZERO = Decimal('0.00')

# Payment statuses
INITIATED, PAID, FAILED, EXPIRED = 'INITIATED', 'PAID', 'FAILED', 'EXPIRED'
# Issues
NO_ISSUE = ''
UNDERPAID, OVERPAID = 'UNDERPAID', 'OVERPAID'
LATE_PAYMENT, DUPLICATE_PAYMENT, REVERSED = 'LATE_PAYMENT', 'DUPLICATE_PAYMENT', 'REVERSED'
# Refund statuses
REFUND_NONE, REFUND_DUE, REFUND_DONE = 'NONE', 'DUE', 'DONE'

# Issues under which the money still counts towards the order
APPLIED_ISSUES = (NO_ISSUE, OVERPAID)

# Order statuses (same strings as orders.Order.Status)
ORDER_CLOSED = ('CANCELLED', 'REJECTED')

MONEY_STATUSES = ('PAID', 'OVERPAID', 'PARTIALLY_PAID')   # gateway says some money arrived
FAIL_STATUSES = {'FAILED': FAILED, 'CANCELLED': FAILED, 'EXPIRED': EXPIRED, 'ABANDONED': EXPIRED}


def q(value):
    return Decimal(str(value)).quantize(TWO)


@dataclass(frozen=True)
class State:
    status: str
    issue: str
    amount_received: Decimal
    refund_status: str
    refund_amount: Decimal


@dataclass(frozen=True)
class Decision:
    status: str
    issue: str
    amount_received: Decimal
    refund_status: str
    refund_amount: Decimal
    note: str

    @property
    def applied(self):
        """True when this payment's money counts towards paying the order."""
        return self.status == PAID and self.issue in APPLIED_ISSUES


def _same(state, note):
    return Decision(state.status, state.issue, q(state.amount_received),
                    state.refund_status, q(state.refund_amount), note)


def decide(*, state, expected, gw_status, gw_paid, order_status, other_applied):
    """
    state          current stored State of this payment
    expected       amount we asked for (from our own database)
    gw_status      the gateway's paymentStatus (verified server-to-server)
    gw_paid        total the gateway says was received for this transaction
    order_status   current status of the order
    other_applied  True if ANOTHER payment already paid this order
    """
    expected, gw_paid = q(expected), q(gw_paid)
    gw_status = (gw_status or '').upper()

    if state.refund_status == REFUND_DONE:
        return _same(state, 'refund already completed; payment is frozen')

    # ── money has arrived ────────────────────────────────────────────────
    if gw_status in MONEY_STATUSES and gw_paid > ZERO:
        if gw_paid < expected:
            if state.status == PAID:      # never downgrade
                return _same(state, 'gateway reports less than already applied; kept as is')
            if state.status == INITIATED:  # customer may still top up before it expires
                return Decision(INITIATED, UNDERPAID, gw_paid, REFUND_NONE, ZERO,
                                'less than the order total received; waiting for the rest')
            # checkout already closed locally: the partial money must go back
            return Decision(state.status, UNDERPAID, gw_paid, REFUND_DUE, gw_paid,
                            'partial payment received after the checkout closed')

        # enough money: decide where it goes
        if order_status in ORDER_CLOSED:
            return Decision(PAID, LATE_PAYMENT, gw_paid, REFUND_DUE, gw_paid,
                            'paid after the order was cancelled/rejected/expired')
        if other_applied:
            return Decision(PAID, DUPLICATE_PAYMENT, gw_paid, REFUND_DUE, gw_paid,
                            'order was already paid by another payment')
        if gw_paid == expected:
            return Decision(PAID, NO_ISSUE, gw_paid, REFUND_NONE, ZERO, 'paid in full')
        excess = gw_paid - expected
        return Decision(PAID, OVERPAID, gw_paid, REFUND_DUE, excess,
                        'paid more than the order total; excess is refundable')

    # ── the gateway reversed money it had received ─────────────────────────
    if gw_status == 'REVERSED':
        if state.status == PAID:
            return Decision(PAID, REVERSED, q(state.amount_received), REFUND_NONE, ZERO,
                            'payment was reversed by the gateway; needs review')
        return Decision(FAILED, state.issue, q(state.amount_received),
                        state.refund_status, q(state.refund_amount), 'payment reversed before completion')

    # ── the payment did not go through ─────────────────────────────────────
    if gw_status in FAIL_STATUSES:
        if state.status == PAID:
            return _same(state, f'gateway says {gw_status} but payment is already PAID; kept as is')
        new_status = FAIL_STATUSES[gw_status]
        received = state.amount_received
        if received > ZERO and state.refund_status == REFUND_NONE:
            return Decision(new_status, state.issue, q(received), REFUND_DUE, q(received),
                            'payment closed after partial money was received')
        return Decision(new_status, state.issue, q(received), state.refund_status,
                        q(state.refund_amount), f'gateway reports {gw_status}')

    if gw_status in ('PENDING', '') or gw_status in MONEY_STATUSES:
        return _same(state, 'still pending at the gateway')
    return _same(state, f'unknown gateway status {gw_status}; no change')


def decide_on_order_closed(state):
    """The order was cancelled, rejected or expired: settle what this payment owes."""
    if state.refund_status == REFUND_DONE:
        return _same(state, 'refund already completed; payment is frozen')
    if state.status == PAID:
        if state.issue in (REVERSED, LATE_PAYMENT, DUPLICATE_PAYMENT) and state.refund_status == REFUND_DUE:
            return _same(state, 'refund already due')
        if state.issue == REVERSED:
            return _same(state, 'reversed payment; nothing to refund')
        return Decision(PAID, state.issue, q(state.amount_received), REFUND_DUE,
                        q(state.amount_received), 'order closed after payment: full refund due')
    if state.status == INITIATED:
        received = q(state.amount_received)
        if received > ZERO:
            return Decision(EXPIRED, state.issue, received, REFUND_DUE, received,
                            'order closed with partial money received: refund due')
        return Decision(EXPIRED, state.issue, received, state.refund_status, q(state.refund_amount),
                        'checkout closed because the order closed')
    received = q(state.amount_received)
    if received > ZERO and state.refund_status == REFUND_NONE:
        return Decision(state.status, state.issue, received, REFUND_DUE, received,
                        'order closed with money held: refund due')
    return _same(state, 'nothing to settle')
