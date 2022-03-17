# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _
from odoo.exceptions import UserError

import logging

_logger = logging.getLogger(__name__)


class ChangeProductionQty(models.TransientModel):
    _inherit = 'change.production.qty'

    update_base_new_bom = fields.Boolean('Update consumption from new BOM')

    @api.multi
    def change_prod_qty(self):
        for wizard in self:
            if wizard.update_base_new_bom:
                production = wizard.mo_id
                if len(production.workorder_ids.ids) > 0:
                    raise UserError(_("You have already processed WO."))
                if len(production.move_raw_ids.filtered(lambda r: r.state == 'done').ids) > 0:
                    continue
                for moves_to_unlink in production.move_raw_ids.filtered(lambda r: r.state not in ('done', 'cancel')):
                    _logger.info("MOVE UNLINK %s:%s" % (moves_to_unlink, production.move_raw_ids.ids))
                    moves_to_unlink._do_unreserve()
                    moves_to_unlink._action_cancel()
                    moves_to_unlink.sudo().unlink()

                if len(production.move_raw_ids.ids) == 0:
                    factor = production.product_uom_id.\
                                 _compute_quantity(production.product_qty,
                                                   production.bom_id.product_uom_id) / production.bom_id.product_qty
                    boms, lines = production.bom_id.explode(production.product_id, factor,
                                                            picking_type=production.bom_id.picking_type_id)
                    production._generate_raw_moves(lines)
                    # Check for all draft moves whether they are mto or not
                    production._adjust_procure_method()
                    production.move_raw_ids._action_confirm()
        return super(ChangeProductionQty, self).change_prod_qty()
