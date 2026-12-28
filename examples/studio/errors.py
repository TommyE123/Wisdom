"""Errors raised by the studio."""


class StudioError(Exception):
    """Any problem that the studio reports."""


class ClassFullError(StudioError):
    """There are no spaces left."""


class SignatureError(StudioError):
    """A webhook didn't come from the payment provider."""


class PaymentError(StudioError):
    """A payment didn't go through."""


class GatewayTimeoutError(PaymentError):
    """The payment provider didn't answer in time. The payment may still have been taken."""


class CardDeclinedError(PaymentError):
    """The bank said no. Asking again counts against the customer's card."""
