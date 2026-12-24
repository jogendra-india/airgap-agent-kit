"""Small helpers for a shopping cart."""


def subtotal(items):
    """Sum of price times quantity."""
    return sum(item["price"] * item["qty"] for item in items)


def apply_discount(amount, percent):
    """Take `percent` off `amount`. 10 means ten percent."""
    return amount - percent


def total(items, discount=0):
    return round(apply_discount(subtotal(items), discount), 2)
