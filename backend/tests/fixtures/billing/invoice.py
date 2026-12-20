"""Calculate an invoice total using the customer's region."""
from decimal import Decimal


TAX_RATES = {
    "domestic": Decimal("0.08"),
    "export": Decimal("0.00"),
}


def subtotal(items):
    return sum(
        Decimal(item["amount"]) * item["quantity"]
        for item in items
    )


def invoice_total(customer, items):
    amount = subtotal(items)
    if customer.get("tax_exempt"):
        return amount

    region = customer["region"]
    rate = TAX_RATES[region]
    return amount + (amount * rate).quantize(Decimal("0.01"))
