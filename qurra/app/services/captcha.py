from __future__ import annotations

import random

# نسخة MVP: ذاكرة العملية. في الإنتاج متعدد النسخ انقلها إلى Redis.
_pending: dict[tuple[int, str], int] = {}


def issue(user_id: int, token: str) -> tuple[tuple[int, int], list[int]]:
    """ينشئ سؤالًا رياضيًا بسيطًا ويعيد ((a, b), الخيارات)."""
    a = random.randint(2, 9)
    b = random.randint(1, 9)
    correct = a + b

    options = {correct}
    while len(options) < 4:
        value = correct + random.choice([-2, -1, 1, 2])
        if value > 0:
            options.add(value)

    opts = list(options)
    random.shuffle(opts)
    _pending[(user_id, token)] = correct
    return (a, b), opts


def check(user_id: int, token: str, answer: int) -> bool:
    correct = _pending.pop((user_id, token), None)
    return correct is not None and correct == answer
