"""Plan availability for public pricing and checkout, not subscriber access."""

# BILL-07 closes Lite to new sales. Keep both plan rows for subscriber access
# and billing history.
RETIRED_PLAN_KEYS = frozenset({"pro_lite_monthly", "pro_lite_annual"})
