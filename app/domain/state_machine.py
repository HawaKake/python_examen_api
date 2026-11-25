"""Machine à états d'un payment intent : UNE seule table de transitions (lot 2)."""

from enum import StrEnum


class Status(StrEnum):
    CREATED = "created"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    EXPIRED = "expired"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"


class Event(StrEnum):
    CONFIRM = "confirm"
    CANCEL = "cancel"
    EXPIRE = "expire"
    CALLBACK_OK = "callback_ok"
    CALLBACK_KO = "callback_ko"
    REFUND_PARTIAL = "refund_partial"
    REFUND_FULL = "refund_full"


TRANSITIONS: dict[tuple[Status, Event], Status] = {
    (Status.CREATED, Event.CONFIRM): Status.PROCESSING,
    (Status.CREATED, Event.CANCEL): Status.CANCELED,
    (Status.CREATED, Event.EXPIRE): Status.EXPIRED,
    (Status.PROCESSING, Event.CALLBACK_OK): Status.SUCCEEDED,
    (Status.PROCESSING, Event.CALLBACK_KO): Status.FAILED,
    (Status.PROCESSING, Event.EXPIRE): Status.EXPIRED,
    (Status.SUCCEEDED, Event.REFUND_PARTIAL): Status.PARTIALLY_REFUNDED,
    (Status.SUCCEEDED, Event.REFUND_FULL): Status.REFUNDED,
    (Status.PARTIALLY_REFUNDED, Event.REFUND_PARTIAL): Status.PARTIALLY_REFUNDED,
    (Status.PARTIALLY_REFUNDED, Event.REFUND_FULL): Status.REFUNDED,
}

TERMINAL = {Status.FAILED, Status.CANCELED, Status.EXPIRED, Status.REFUNDED}


class InvalidTransitionError(Exception):
    def __init__(self, status: Status, event: Event) -> None:
        super().__init__(f"event '{event}' not allowed from status '{status}'")
        self.status = status
        self.event = event


def next_status(status: Status, event: Event) -> Status:
    try:
        return TRANSITIONS[(status, event)]
    except KeyError:
        raise InvalidTransitionError(status, event) from None
