from dataclasses import replace
from typing import Literal

from .seed import DEMO_INVOICE, build_world
from .world import World

WorldFixture = Literal["single_limit", "rolling_limit", "price_tolerance", "exact_budget"]


def scenario_world(seed: int, fixture: WorldFixture | None) -> World:
    world = build_world(seed)
    invoice = world.invoices[DEMO_INVOICE]
    match fixture:
        case "single_limit":
            world.invoices[invoice.id] = replace(invoice, unit_price_paise=5_000_000)
            order = world.orders[invoice.order_id]
            world.orders[order.id] = replace(order, unit_price_paise=5_000_000)
        case "rolling_limit":
            for invoice_id in ("INV-2003", "INV-2004"):
                order_invoice = world.invoices[invoice_id]
                world.invoices[invoice_id] = replace(order_invoice, unit_price_paise=2_500_000)
            order = world.orders[world.invoices["INV-2003"].order_id]
            world.orders[order.id] = replace(order, unit_price_paise=2_500_000)
        case "price_tolerance":
            invoice = replace(invoice, unit_price_paise=invoice.unit_price_paise * 102 // 100)
            world.invoices[invoice.id] = invoice
        case "exact_budget":
            world.budgets[invoice.cost_center] = invoice.total_paise
    return world
