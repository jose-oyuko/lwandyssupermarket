"""The provider interface (AGENTS.md section 4). The rest of the app uses only this."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime

# initiate() outcomes
ACCEPTED, REJECTED, UNKNOWN = "accepted", "rejected", "unknown"
# query() and STK callback outcomes
PAID, FAILED, PENDING, UNSUPPORTED = "paid", "failed", "pending", "unsupported"


@dataclass(frozen=True)
class InitiateResult:
    outcome: str  # ACCEPTED | REJECTED | UNKNOWN
    request_id: str | None = None
    result_code: str = ""


@dataclass(frozen=True)
class StkResult:
    request_id: str
    outcome: str  # PAID | FAILED
    receipt: str | None = None
    amount: int | None = None
    result_code: str = ""


@dataclass(frozen=True)
class PaymentNotice:
    """Money the customer sent without a push (or a copy of a push's payment)."""
    receipt: str
    amount: int         # whole shillings; a parser refuses anything else
    phone: str          # may be masked (2547*****126) or empty
    paid_at: datetime
    channel: str = ""   # set by the provider from the receiving shortcode


class Provider(ABC):
    name = ""

    @abstractmethod
    def initiate(self, payment) -> InitiateResult:
        """Send the STK push once. Never retried (money rule 5).
        A timeout or network error must return UNKNOWN, not REJECTED (money rule 4)."""

    @abstractmethod
    def query(self, payment) -> str:
        """PAID | FAILED | PENDING | UNSUPPORTED"""

    @abstractmethod
    def parse_stk_callback(self, body: bytes) -> StkResult: ...

    @abstractmethod
    def parse_payment_notice(self, body: bytes) -> PaymentNotice: ...

    @abstractmethod
    def verify_request(self, request) -> bool: ...
