"""Xabarni rasmdagi ko'rinishda yig'ish."""
from html import escape as _escape

LINE = "━" * 18


def escape(text):
    return _escape(text, quote=False)


def money(x):
    if x == int(x):
        return f"{int(x):,}".replace(",", " ")
    return f"{x:,.2f}".replace(",", " ")


def change(new, old):
    if old is None:
        return "—"  # kechagi kurs hali yo'q
    if new == old:
        return "➖ 0"
    return f"{'🔺' if new > old else '🔻'} {money(abs(new - old))}"


# Telefonda uzun qatorlar o'ralib qoladi, shuning uchun uzun nomlar qisqartiriladi
SHORT = {"O'zsanoatqurilishbank": "SQB bank", "Orient Finans Bank": "Orient Finans",
         "Asia Alliance Bank": "Asia Alliance", "Madad Invest Bank": "Madad Invest",
         "Ipak Yo'li bank": "Ipak Yo'li"}


def short(name):
    return SHORT.get(name, name)


def names(banks, idx, value, limit=3):
    found = [short(n) for n, r in banks.items() if r[idx] == value]
    more = f" va yana {len(found) - limit} ta" if len(found) > limit else ""
    return ", ".join(found[:limit]) + more


def build(data, updated, previous=None, footer=""):
    banks = data["banks"]
    best_buy = max(r[0] for r in banks.values())    # bank eng qimmat oladi
    best_sell = min(r[1] for r in banks.values())   # bank eng arzon sotadi
    old_buy, old_sell = previous or (None, None)

    lines = ["💱 <b>KUNLIK VALYUTA NARXLARI ($)</b>"]
    if data["cbu"]:
        lines.append(f"🏛 <b>Markaziy bank:</b> {money(data['cbu'])} so'm")
    lines += [LINE, "🏦 Bank | Xarid | Sotuv", LINE]
    for name, (buy, sell) in sorted(banks.items(), key=lambda kv: (-kv[1][0], kv[1][1])):
        mark = "⭐️" if buy == best_buy or sell == best_sell else "🔹"
        lines.append(f"{mark} {escape(short(name))} | {money(buy)} | {money(sell)}")
    lines += [
        LINE,
        "<blockquote>"
        "⭐️ <b>Eng yaxshi xarid</b>\n"
        f"{money(best_buy)} so'm ({change(best_buy, old_buy)})\n"
        f"{escape(names(banks, 0, best_buy))}\n\n"
        "⭐️ <b>Eng yaxshi sotuv</b>\n"
        f"{money(best_sell)} so'm ({change(best_sell, old_sell)})\n"
        f"{escape(names(banks, 1, best_sell))}"
        "</blockquote>",
    ]
    if data["gold"]:
        lines += ["", "💰 <b>Quyma oltin narxlari:</b>"]
        lines += [f"🟡 {g} gramm: {money(p)} so'm" for g, p in sorted(data["gold"].items())]
    lines += ["", f"🕒 <b>Yangilandi:</b> {updated:%d.%m.%Y %H:%M}"]
    if footer:
        lines.append(escape(footer))
    return "\n".join(lines)


def dm(iso):
    """'2026-12-15' -> '15.12'"""
    return f"{iso[8:10]}.{iso[5:7]}"


def avg(entries, key):
    return sum(rec[key] for _, rec in entries) / len(entries)


def build_report(entries, footer="", monthly=False):
    """entries: [(sana 'YYYY-MM-DD', {'b': xarid, 's': sotuv, 'c': MB kursi}), ...] eskidan yangiga."""
    (d0, first), (d1, last) = entries[0], entries[-1]
    word, name = ("Oy", "OYLIK") if monthly else ("Hafta", "HAFTALIK")
    trend = last["b"] - first["b"]
    summary = (f"📈 {word} davomida dollar <b>qimmatlashdi</b>" if trend > 0 else
               f"📉 {word} davomida dollar <b>arzonlashdi</b>" if trend < 0 else
               f"➖ {word} davomida kurs <b>o'zgarmadi</b>")
    lines = [f"📊 <b>{name} HISOBOT ($)</b>", f"🗓 {dm(d0)} — {dm(d1)}.{d1[:4]}", LINE, summary, ""]
    for title, key, note in (("Eng yaxshi xarid", "b", "bank oladi"),
                             ("Eng yaxshi sotuv", "s", "bank sotadi")):
        series = [(rec[key], d) for d, rec in entries]
        hi, lo = max(series), min(series)
        lines += [f"💵 <b>{title}</b> ({note})",
                  f"Oldin: {money(first[key])} so'm",
                  f"Hozir: <b>{money(last[key])} so'm</b> ({change(last[key], first[key])})",
                  f"⚖️ O'rtacha: {money(round(avg(entries, key)))} so'm",
                  f"📈 Eng baland: {money(hi[0])} ({dm(hi[1])})",
                  f"📉 Eng past: {money(lo[0])} ({dm(lo[1])})", ""]
    cb = [(d, r) for d, r in entries if r.get("c")]
    if len(cb) >= 2:
        lines += ["🏛 <b>Markaziy bank kursi</b>",
                  f"Oldin: {money(cb[0][1]['c'])} so'm",
                  f"Hozir: <b>{money(cb[-1][1]['c'])} so'm</b> ({change(cb[-1][1]['c'], cb[0][1]['c'])})",
                  f"⚖️ O'rtacha: {money(round(avg(cb, 'c')))} so'm", ""]
    lines.append(LINE)
    if monthly:  # 7 kunlik bo'laklar bo'yicha o'rtacha
        lines.append("📅 <b>Haftalar bo'yicha o'rtacha</b> (xarid | sotuv)")
        for k in range(0, len(entries), 7):
            ch = entries[k:k + 7]
            lines.append(f"{dm(ch[0][0])}–{dm(ch[-1][0])} — "
                         f"{money(round(avg(ch, 'b')))} | {money(round(avg(ch, 's')))}")
    else:
        lines.append("📅 <b>Kunlar bo'yicha</b> (xarid | sotuv)")
        lines += [f"{dm(d)} — {money(rec['b'])} | {money(rec['s'])}" for d, rec in entries]
    if footer:
        lines += ["", escape(footer)]
    return "\n".join(lines)


def build_weekly(entries, footer=""):
    return build_report(entries, footer)


def build_monthly(entries, footer=""):
    return build_report(entries, footer, monthly=True)
