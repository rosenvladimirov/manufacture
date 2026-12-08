"""Стандартният лот на прътите (Любо 08.12) — на всеки вариант, където изборът е ясен.

1. Правило за попълване с ЕДНО подправило по лот → неговият лот (в тази дължина се
   купува; 606 от 607 в dev19).
2. Иначе: точно един лот с дължина на прът (`bar_length_mm`, от разкроя).
Попълнено на ръка не се пипа; при повече възможности не се гадае.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    chosen = {}
    children = env["stock.warehouse.orderpoint"].search(
        [("parent_id", "!=", False), ("lot_id", "!=", False)])
    for parent in children.parent_id:
        if len(parent.child_ids) == 1 and parent.child_ids.lot_id:
            chosen.setdefault(parent.product_id, set()).add(parent.child_ids.lot_id.id)
    Lot = env["stock.lot"]
    if "bar_length_mm" in Lot._fields:
        by_product = {}
        for lot in Lot.search([("bar_length_mm", ">", 0), ("product_id.tracking", "=", "lot")]):
            by_product.setdefault(lot.product_id, set()).add(lot.id)
        for product, lots in by_product.items():
            if product not in chosen and len(lots) == 1:
                chosen[product] = lots
    done = skipped = 0
    for product, lots in chosen.items():
        if product.standard_forced_lot_id:
            continue
        if len(lots) != 1:
            skipped += 1
            continue
        product.standard_forced_lot_id = Lot.browse(lots)
        done += 1
    _logger.info("Standard lot: %d variant(s) filled, %d left empty (several choices)", done, skipped)
