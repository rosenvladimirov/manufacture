"""Стандартният лот на прътите (Любо 08.12): попълва се там, където изборът е ясен.

Продукт по лот с точно един лот с дължина на прът (`bar_length_mm`, от разкроя) —
това е лотът, в който се купува (армировката „6000“, профилите „6500“). Попълнено
на ръка не се пипа; при два и повече лота по дължина не се гадае.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Lot = env["stock.lot"]
    if "bar_length_mm" not in Lot._fields:
        return
    lots = Lot.search([("bar_length_mm", ">", 0), ("product_id.tracking", "=", "lot")])
    by_template = {}
    for lot in lots:
        by_template.setdefault(lot.product_id.product_tmpl_id, env["stock.lot"])
        by_template[lot.product_id.product_tmpl_id] |= lot
    done = 0
    for template, tmpl_lots in by_template.items():
        if template.standard_forced_lot_id or len(tmpl_lots) != 1:
            continue
        template.standard_forced_lot_id = tmpl_lots
        done += 1
    _logger.info("Standard lot: %d product(s) filled, %d with several bar lengths left empty",
                 done, sum(1 for t, l in by_template.items() if len(l) > 1))
