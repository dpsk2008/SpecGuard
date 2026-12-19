"""Realistic 10-function corpus and 20 behavior-preserving refactors for T5.1 benchmark."""

from __future__ import annotations

from typing import List, Tuple

CORPUS_MODULES: List[Tuple[str, str, str]] = [
    (
        "pricing.py",
        "calc_discount",
        "def calc_discount(subtotal: int, tier: str) -> int:\n"
        "    if subtotal <= 0:\n"
        "        return 0\n"
        "    if tier == 'GOLD':\n"
        "        return subtotal - (subtotal // 5)\n"
        "    return subtotal\n",
    ),
    (
        "inventory.py",
        "can_fulfill",
        "def can_fulfill(stock: int, qty: int) -> bool:\n"
        "    if qty <= 0:\n"
        "        return False\n"
        "    return stock >= qty\n",
    ),
    (
        "dates.py",
        "clamp_day",
        "def clamp_day(day: int, max_days: int) -> int:\n"
        "    if day < 1:\n"
        "        return 1\n"
        "    if day > max_days:\n"
        "        return max_days\n"
        "    return day\n",
    ),
    (
        "parsing.py",
        "normalize_code",
        "def normalize_code(code: str) -> str:\n"
        "    cleaned = code.strip().upper()\n"
        "    if not cleaned:\n"
        "        return 'NONE'\n"
        "    return cleaned\n",
    ),
    (
        "validators.py",
        "is_valid_port",
        "def is_valid_port(port: int) -> bool:\n"
        "    if port < 1:\n"
        "        return False\n"
        "    if port > 65535:\n"
        "        return False\n"
        "    return True\n",
    ),
    (
        "tax.py",
        "compute_tax",
        "def compute_tax(amount: int, rate_pct: int) -> int:\n"
        "    if amount <= 0 or rate_pct <= 0:\n"
        "        return 0\n"
        "    return (amount * rate_pct) // 100\n",
    ),
    (
        "cart.py",
        "Cart.line_total",
        "class Cart:\n"
        "    def line_total(self, unit_price: int, qty: int) -> int:\n"
        "        if qty <= 0:\n"
        "            return 0\n"
        "        return unit_price * qty\n",
    ),
    (
        "ratelimit.py",
        "remaining_quota",
        "def remaining_quota(limit: int, used: int) -> int:\n"
        "    if used >= limit:\n"
        "        return 0\n"
        "    return limit - used\n",
    ),
    (
        "async_svc.py",
        "fetch_score",
        "async def fetch_score(base: int, bonus: int) -> int:\n"
        "    if base < 0:\n"
        "        return 0\n"
        "    return base + bonus\n",
    ),
    (
        "shipping.py",
        "shipping_fee",
        "def shipping_fee(weight: int, express: bool) -> int:\n"
        "    if weight <= 0:\n"
        "        return 0\n"
        "    fee = weight * 2\n"
        "    if express:\n"
        "        return fee + 15\n"
        "    return fee\n",
    ),
]

# 20 behavior-preserving refactors (negative controls; expected: 0 false alarms)
PRESERVING_REFACTORS: List[Tuple[str, str, str]] = [
    ("r01.py", "def f(x: int) -> int:\n    if x < 0:\n        return 0\n    return x\n", "def f(x: int) -> int:\n    return max(0, x)\n"),
    ("r02.py", "def f(a: int, b: int) -> int:\n    c = a + b\n    return c\n", "def f(a: int, b: int) -> int:\n    total = a + b\n    return total\n"),
    ("r03.py", "def f(x: int) -> bool:\n    if x > 10:\n        return True\n    return False\n", "def f(x: int) -> bool:\n    return x > 10\n"),
    ("r04.py", "def f(s: str) -> str:\n    t = s.strip()\n    return t.lower()\n", "def f(s: str) -> str:\n    return s.strip().lower()\n"),
    ("r05.py", "def f(n: int) -> int:\n    x = n * 2\n    y = x + 1\n    return y\n", "def f(n: int) -> int:\n    return (n * 2) + 1\n"),
    ("r06.py", "def f(a: int, b: int) -> int:\n    if a < b:\n        return b\n    return a\n", "def f(a: int, b: int) -> int:\n    return a if a >= b else b\n"),
    ("r07.py", "def f(x: int) -> int:\n    return x + 0\n", "def f(x: int) -> int:\n    val = x\n    return val\n"),
    ("r08.py", "def f(flag: bool, x: int) -> int:\n    if flag:\n        return x\n    return 0\n", "def f(flag: bool, x: int) -> int:\n    return x if flag else 0\n"),
    ("r09.py", "def f(x: int) -> bool:\n    return not (x <= 0)\n", "def f(x: int) -> bool:\n    return x > 0\n"),
    ("r10.py", "def f(s: str) -> int:\n    n = len(s)\n    return n\n", "def f(s: str) -> int:\n    length = len(s)\n    return length\n"),
    ("r11.py", "def f(a: int, b: int) -> int:\n    x = a + 1\n    y = b + 2\n    return x + y\n", "def f(a: int, b: int) -> int:\n    y = b + 2\n    x = a + 1\n    return x + y\n"),
    ("r12.py", "def f(x: int) -> int:\n    if x == 0:\n        return 1\n    return x * 2\n", "def f(x: int) -> int:\n    return 1 if x == 0 else x * 2\n"),
    ("r13.py", "def f(s: str) -> bool:\n    if s == '':\n        return True\n    return False\n", "def f(s: str) -> bool:\n    return len(s) == 0\n"),
    ("r14.py", "def f(x: int) -> int:\n    return x * 1\n", "def f(x: int) -> int:\n    res = x\n    return res\n"),
    ("r15.py", "def f(a: int, b: int) -> bool:\n    return a != b\n", "def f(a: int, b: int) -> bool:\n    return not (a == b)\n"),
    ("r16.py", "def f(x: int) -> int:\n    if x < 0:\n        return -x\n    return x\n", "def f(x: int) -> int:\n    return abs(x)\n"),
    ("r17.py", "def f(n: int) -> int:\n    total = 0\n    for i in range(min(5, max(0, n))):\n        total += i\n    return total\n", "def f(n: int) -> int:\n    k = min(5, max(0, n))\n    return sum(range(k))\n"),
    ("r18.py", "def f(x: int, y: int) -> int:\n    return (x + y) * 2\n", "def f(x: int, y: int) -> int:\n    return x * 2 + y * 2\n"),
    ("r19.py", "def f(s: str) -> str:\n    return s.upper()\n", "def f(s: str) -> str:\n    out = s.upper()\n    return out\n"),
    ("r20.py", "def f(x: int) -> bool:\n    return 1 <= x <= 10\n", "def f(x: int) -> bool:\n    return x >= 1 and x <= 10\n"),
]
