"""The one place that builds a Razorpay client.

The library sets no time limit of its own, so a call Razorpay never answered
would keep its request, and the database transaction around it, open for good.
"""

import razorpay
import requests

# Seconds to connect, then seconds to wait for the answer.
RAZORPAY_TIMEOUT = (5, 20)

# No clear answer: too slow, unreachable, or a reply that isn't Razorpay's. The
# request may still have gone through, so callers must not report either outcome.
RazorpayNoAnswer = requests.exceptions.RequestException


class _TimeLimitedSession(requests.Session):
    def request(self, *args, **kwargs) -> requests.Response:
        kwargs.setdefault("timeout", RAZORPAY_TIMEOUT)
        return super().request(*args, **kwargs)


def make_razorpay_client(key_id: str | None, key_secret: str | None) -> razorpay.Client:
    return razorpay.Client(session=_TimeLimitedSession(), auth=(key_id, key_secret))
