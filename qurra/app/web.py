from __future__ import annotations

import html
import json


def _js_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def render_verify_page(draw, participant_ids: list[int], winner_ids: list[int], users: dict) -> str:
    finished = draw.status == "finished"
    title = html.escape(draw.title or "سحب")
    token = html.escape(draw.token)

    seed_block = ""
    if finished:
        seed_block = (
            "<h2>البذرة المكشوفة</h2>"
            f'<code class="hash">{html.escape(draw.seed)}</code>'
            "<h2>بصمة لقطة المشاركين</h2>"
            f'<code class="hash">{html.escape(draw.snapshot_hash or "—")}</code>'
        )

    winners_html = "".join(
        f"<li><code>{uid}</code> — {html.escape(getattr(users.get(uid), 'first_name', '') or '')}</li>"
        for uid in winner_ids
    ) or "<li>لا يوجد فائزون</li>"

    data = {
        "finished": finished,
        "seed": draw.seed if finished else "",
        "participants": participant_ids,
        "winners": winner_ids,
    }

    return f"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>تحقق من السحب — {token}</title>
<style>
  :root {{ color-scheme: dark; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 24px;
    font-family: system-ui, -apple-system, "Segoe UI", Tahoma, sans-serif;
    background: #0f172a; color: #e2e8f0;
  }}
  main {{ max-width: 760px; margin: 0 auto; }}
  h1 {{ font-size: 1.5rem; margin: 0 0 4px; }}
  h2 {{ font-size: 1rem; margin: 24px 0 8px; color: #94a3b8; }}
  .muted {{ color: #94a3b8; margin: 0 0 20px; }}
  .card {{
    background: #1e293b; border: 1px solid #334155; border-radius: 12px;
    padding: 16px; display: grid; gap: 8px;
  }}
  code.hash {{
    display: block; background: #1e293b; border: 1px solid #334155;
    border-radius: 8px; padding: 12px; word-break: break-all;
    font-size: .8rem; color: #7dd3fc;
  }}
  #result {{ margin-top: 20px; padding: 14px 16px; border-radius: 10px; font-weight: 700; }}
  .pending {{ background: #1e293b; color: #94a3b8; }}
  .ok {{ background: #052e16; color: #4ade80; border: 1px solid #166534; }}
  .bad {{ background: #450a0a; color: #f87171; border: 1px solid #991b1b; }}
  ol {{ padding-inline-start: 20px; }}
  footer {{ margin-top: 32px; color: #64748b; font-size: .8rem; }}
</style>
</head>
<body>
<main>
  <h1>🔐 تحقق من نزاهة السحب</h1>
  <p class="muted">{title} — <code>{token}</code></p>

  <div class="card">
    <div>الحالة: <b>{"منتهي" if finished else "نشط"}</b></div>
    <div>عدد المشاركين: <b>{len(participant_ids)}</b></div>
    <div>عدد الفائزين: <b>{draw.winners_count}</b></div>
  </div>

  <h2>بصمة البذرة (SHA-256) — نُشرت قبل بدء المشاركة</h2>
  <code class="hash">{html.escape(draw.seed_hash)}</code>

  {seed_block}

  <div id="result" class="pending">جارٍ التحقق…</div>

  <h2>الفائزون</h2>
  <ol>{winners_html}</ol>

  <h2>طريقة التحقق</h2>
  <p>الترتيب = <code>sha256(seed + ":" + user_id)</code> تصاعديًا، وأول N مشاركين يفوزون.
     الحساب أدناه يجري في متصفحك مباشرةً.</p>

  <footer>قرعة — إثبات شفافية Commit–Reveal</footer>
</main>

<script>
const DATA = {_js_json(data)};

async function sha256(text) {{
  const bytes = new TextEncoder().encode(text);
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, "0")).join("");
}}

(async () => {{
  const el = document.getElementById("result");
  if (!DATA.finished) {{
    el.textContent = "⏳ السحب لم ينتهِ بعد — البذرة سرية حتى الإغلاق.";
    el.className = "pending";
    return;
  }}
  const ranked = [];
  for (const id of DATA.participants) {{
    ranked.push([await sha256(DATA.seed + ":" + id), id]);
  }}
  ranked.sort((a, b) => (a[0] < b[0] ? -1 : 1));
  const computed = ranked.slice(0, DATA.winners.length).map(r => r[1]);
  const ok = JSON.stringify(computed) === JSON.stringify(DATA.winners);
  el.textContent = ok
    ? "✅ التحقق ناجح — الفائزون مطابقون تمامًا للحساب المستقل"
    : "❌ غير مطابق — تواصل مع إدارة البوت";
  el.className = ok ? "ok" : "bad";
}})();
</script>
</body>
</html>"""
