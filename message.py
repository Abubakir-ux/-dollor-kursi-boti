"""Xabarni rasmdagi ko'rinishda yig'ish."""
from html import escape as _escape

LINE = "➖" * 14


def escape(text):
    return _escape(text, quote=False)


def money(x):
    if x == int(x):
        return f"{int(x):,}".replace(",", " ")
    return f"{x:,.2f}".replace(",", " ")


def change(new, old):
    if old is None or new == old:
        return "➖ 0"
    return f"{'🔺' if new > old else '🔻'} {money(abs(new - old))}"


def names(banks, idx, value):
    return ", ".join(n for n, r in banks.items() if r[idx] == value)


def build(data, updated, previous=None, footer=""):
    banks = data["banks"]
    best_buy = max(r[0] for r in banks.values())    # bank eng qimmat oladi
    best_sell = min(r[1] for r in banks.values())   # bank eng arzon sotadi
    old_buy, old_sell = previous or (None, None)

    lines = ["💱 <b>KUNLIK VALYUTA NARXLARI ($)</b>"]
    if data["cbu"]:
        lines.append(f"🏛 <b>Markaziy bank kursi:</b> {money(data['cbu'])} so'm")
    lines += [LINE, "🏦 Bank nomi | Xarid | Sotuv", LINE]
    for name, (buy, sell) in sorted(banks.items(), key=lambda kv: (-kv[1][0], kv[1][1])):
        mark = "⭐️" if buy == best_buy or sell == best_sell else "🔹"
        lines.append(f"{mark} {escape(name)} | {money(buy)} | {money(sell)}")
    lines += [
        LINE,
        "<blockquote>"
        f"⭐️ Eng yaxshi xarid: {money(best_buy)} so'm ({change(best_buy, old_buy)}) — "
        f"{escape(names(banks, 0, best_buy))}\n"
        f"⭐️ Eng yaxshi sotuv: {money(best_sell)} so'm ({change(best_sell, old_sell)}) — "
        f"{escape(names(banks, 1, best_sell))}"
        "</blockquote>",
    ]
    if data["gold"]:
        lines += ["", "💰 <b>Quyma oltin narxlari:</b>"]
        lines += [f"🟡 {g} gramm: {money(p)} so'm" for g, p in sorted(data["gold"].items())]
    lines += ["", f"🕒 <b>Yangilandi:</b> {updated:%d.%m.%Y %H:%M}",
              f"ℹ️ Manba: {data['source']}, cbu.uz"]
    if footer:
        lines.append(escape(footer))
    return "\n".join(lines)
