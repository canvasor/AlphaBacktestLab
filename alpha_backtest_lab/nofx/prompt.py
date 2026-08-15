from __future__ import annotations

import re

from .account import AccountSnapshot


class AccountInjectionError(ValueError):
    pass


_ACCOUNT_LINE_RE = re.compile(r"(?m)^Account:\s*.*$")
_POSITIONS_RE = re.compile(r"(?ms)^Current Positions:\s*.*?(?=\n\s*## Candidate Coins\b)")


def render_account_state(account: AccountSnapshot) -> tuple[str, str]:
    account_line = (
        f"Account: Equity {account.equity:.2f} | Balance {account.balance:.2f} "
        f"| PnL {account.realized_pnl:+.2f} | Margin {account.margin_used:.2f} "
        f"| Positions {1 if account.position else 0}"
    )
    if account.position is None:
        positions = "Current Positions: None"
    else:
        position = account.position
        mark = account.mark_price if account.mark_price is not None else position.entry_price
        positions = (
            "Current Positions:\n"
            f"- {position.symbol} {position.side.upper()} | Quantity {position.quantity:.8f} "
            f"| Entry {position.entry_price:.8f} | Mark {mark:.8f} "
            f"| Leverage {position.leverage:.2f}x | Unrealized PnL {account.unrealized_pnl:+.4f} "
            f"| Stop Loss {position.stop_loss:.8f} | Take Profit {position.take_profit:.8f}"
        )
    return account_line, positions


def inject_account_state(user_prompt: str, account: AccountSnapshot) -> str:
    """Replace captured account fields without touching the historical market payload."""

    account_line, positions = render_account_state(account)
    rendered, account_count = _ACCOUNT_LINE_RE.subn(account_line, user_prompt)
    rendered, positions_count = _POSITIONS_RE.subn(positions, rendered)
    if account_count != 1 or positions_count != 1:
        raise AccountInjectionError(
            f"expected one account and positions block, found account={account_count}, positions={positions_count}"
        )
    return rendered
