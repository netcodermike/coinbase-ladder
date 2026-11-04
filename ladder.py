"""Pure decimal arithmetic. This module never places orders."""
import csv
import io
import re
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_DOWN, localcontext


SAMPLE = """price,percent
1.1700,5
1.1625,5
1.1550,5
1.1450,8.33
1.1350,8.33
1.1250,8.34
1.1050,8.33
1.0925,8.33
1.0800,8.34
1.0700,8.33
1.0575,8.33
1.0450,8.34
1.0000,5
0.9600,5"""


def number(value, label, allow_zero=False):
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,18})?", text):
        raise ValueError(f"{label}: use a plain decimal, with up to 12 whole and 18 fractional digits.")
    result = Decimal(text)
    if result < 0 or (result == 0 and not allow_zero):
        raise ValueError(f"{label} must be greater than zero.")
    return result


def plain(value):
    return format(value, "f")


def floor_step(value, increment):
    return (value / increment).to_integral_value(rounding=ROUND_DOWN) * increment


def ceil_step(value, increment):
    return (value / increment).to_integral_value(rounding=ROUND_CEILING) * increment


@dataclass(frozen=True)
class Rules:
    product: str
    base_step: Decimal
    quote_step: Decimal
    price_step: Decimal
    base_min: Decimal
    base_max: Decimal
    quote_min: Decimal
    quote_max: Decimal
    source: str

    @classmethod
    def demo(cls, product):
        if product != "SUI-USD":
            raise ValueError("Demo rules are only for SUI-USD. Choose Coinbase public rules for other products.")
        return cls(product, Decimal("0.01"), Decimal("0.01"), Decimal("0.0001"),
                   Decimal("0.01"), Decimal("1000000000"), Decimal("1"),
                   Decimal("1000000000"), "Illustrative demo rules — not verified with Coinbase")

    @classmethod
    def from_coinbase(cls, product, data):
        if data.get("product_id") != product:
            raise ValueError("Coinbase returned a different product.")
        if data.get("product_type") != "SPOT":
            raise ValueError("This calculator supports spot products only.")
        for flag in ("is_disabled", "trading_disabled", "cancel_only", "view_only", "auction_mode"):
            if data.get(flag):
                raise ValueError(f"Coinbase reports {flag} for this product.")
        if str(data.get("status", "")).lower() != "online":
            raise ValueError("Coinbase does not report this product as online.")
        fields = ["base_increment", "quote_increment", "price_increment", "base_min_size",
                  "base_max_size", "quote_min_size", "quote_max_size"]
        values = [number(data.get(field, ""), f"Coinbase {field}") for field in fields]
        if values[3] > values[4] or values[5] > values[6]:
            raise ValueError("Coinbase returned inconsistent size limits.")
        return cls(product, *values, source="Coinbase public product rules")


def parse_ladder(text):
    if not isinstance(text, str) or len(text) > 32000:
        raise ValueError("Paste a ladder under 32 KB.")
    lines = [line for line in text.lstrip("\ufeff").splitlines() if line.strip()]
    if not lines:
        raise ValueError("Paste at least one ladder row.")
    delimiter = "\t" if "\t" in lines[0] else ","
    parsed = []
    try:
        for index, row in enumerate(csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter, strict=True), 1):
            if index == 1 and [part.strip().lower() for part in row] == ["price", "percent"]:
                continue
            if len(row) != 2:
                raise ValueError(f"Row {index}: expected exactly two columns: price,percent.")
            price = number(row[0], f"Row {index} price")
            percent = number(row[1].strip().removesuffix("%"), f"Row {index} percent")
            if percent > 100:
                raise ValueError(f"Row {index}: percent cannot exceed 100.")
            parsed.append((price, percent))
    except csv.Error as error:
        raise ValueError("Malformed CSV. Use price,percent on each line.") from error
    if not 1 <= len(parsed) <= 200:
        raise ValueError("Use between 1 and 200 ladder rows.")
    with localcontext() as ctx:
        ctx.prec = 100
        total = sum(percent for _, percent in parsed)
    if total != 100:
        raise ValueError(f"Percentages total {plain(total)}%; they must total exactly 100%.")
    return parsed


def calculate(text, budget_text, rules, side="BUY"):
    with localcontext() as ctx:
        ctx.prec = 100
        side = str(side).strip().upper()
        if side not in ("BUY", "SELL"):
            raise ValueError("Choose BUY or SELL.")
        budget = number(budget_text, "Order budget")
        inputs = parse_ladder(text)
        rows = []
        prices_seen = set()
        for index, (requested, percent) in enumerate(inputs, 1):
            # Never make a rounded order more aggressive than the entered price:
            # buys round down and sells round up.
            price = (floor_step if side == "BUY" else ceil_step)(requested, rules.price_step)
            if price <= 0:
                raise ValueError(f"Row {index}: price rounds to zero.")
            if price in prices_seen:
                raise ValueError(f"Row {index}: duplicate limit price after rounding ({plain(price)}).")
            prices_seen.add(price)
            allocated = floor_step(budget * percent / 100, rules.quote_step)
            size = floor_step(allocated / price, rules.base_step)
            notional = size * price
            if size <= 0 or not rules.base_min <= size <= rules.base_max:
                raise ValueError(f"Row {index}: rounded quantity {plain(size)} is outside base size limits.")
            if not rules.quote_min <= notional <= rules.quote_max:
                raise ValueError(f"Row {index}: order value {plain(notional)} is outside quote size limits.")
            rows.append(dict(row=index, percent=plain(percent), requested_price=plain(requested),
                             limit_price=plain(price), allocation=plain(allocated),
                             base_size=plain(size), notional=plain(notional),
                             price_changed=requested != price))
        total = sum(Decimal(row["notional"]) for row in rows)
        quantity = sum(Decimal(row["base_size"]) for row in rows)
        if total > budget:
            raise ValueError("Calculated order value exceeds the budget.")
        return dict(product=rules.product, side=side, source=rules.source, budget=plain(budget),
                    total=plain(total), unallocated=plain(budget-total), quantity=plain(quantity),
                    rows=rows, rules={name: plain(getattr(rules, name)) for name in
                                     ("base_step", "price_step", "quote_step", "base_min", "base_max", "quote_min", "quote_max")})
