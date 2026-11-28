from __future__ import annotations

import hashlib
import secrets


def new_token() -> str:
    """رمز قصير للسحب يستخدم في أزرار الكولباك والروابط."""
    return secrets.token_urlsafe(6)


def new_seed() -> str:
    """بذرة عشوائية 256-bit — لا تُنشر قبل نهاية السحب."""
    return secrets.token_hex(32)


def hash_seed(seed: str) -> str:
    """بصمة البذرة — تُنشر قبل بدء السحب (Commit)."""
    return hashlib.sha256(seed.encode()).hexdigest()


def rank(seed: str, user_id: int) -> str:
    """ترتيب حتمي لكل مشارك: sha256(seed:user_id)."""
    return hashlib.sha256(f"{seed}:{user_id}".encode()).hexdigest()


def pick_winners(seed: str, user_ids: list[int], count: int) -> list[int]:
    """اختيار الفائزين — حتمي 100% ويمكن لأي شخص إعادة حسابه."""
    ordered = sorted(set(user_ids), key=lambda uid: rank(seed, uid))
    return ordered[: max(0, count)]


def hash_ids(user_ids: list[int]) -> str:
    """بصمة لقطة المشاركين وقت السحب (Snapshot)."""
    joined = "-".join(str(i) for i in sorted(user_ids))
    return hashlib.sha256(joined.encode()).hexdigest()
