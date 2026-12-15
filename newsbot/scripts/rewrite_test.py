from __future__ import annotations

import sys
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config
from app.rewriter import Rewriter

SAMPLE = (
    "مصدر لـ\"شبكة قدس\": الاحتلال يعتقل مسافرين اثنين خلال عودتهما إلى القطاع. "
    "اعتقلت قوات الاحتلال حماد أبو ضاهر وحسن مقاط خلال عودتهما من مصر إلى غزة، "
    "لترتفع حالات الاعتقال إلى 15 حالة هذا الشهر."
)


def main() -> None:
    config = load_config()
    rewriter = Rewriter(config)
    text = sys.argv[1] if len(sys.argv) > 1 else SAMPLE
    result = rewriter.rewrite(text)
    print(f"providers: {rewriter.providers}")
    print(f"status={result.status} provider={result.provider}")
    if result.error:
        print(f"error: {result.error[:500]}")
    print("\n--- OUTPUT ---")
    print(result.text)


if __name__ == "__main__":
    main()
