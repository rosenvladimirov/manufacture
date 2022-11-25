# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _
from itertools import groupby
import logging

from odoo.exceptions import UserError, RedirectWarning

_logger = logging.getLogger(__name__)


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    buffer_workorder_id = fields.Many2one('mrp.workorder', 'Work Order', check_company=True)

    def _check_for_buffering(self):
        if self.workorder_id and self.workorder_id.use_buffering:
            lot_id = self.lot_id
            lot_name = self.lot_name
            qty_done = self.qty_done
            wo = self.workorder_id
            res_move_line = self._convert_to_write(self._cache)
            res_move_line.update({
                'qty_done': qty_done != 0.0 and qty_done or res_move_line['product_uom_qty'],
                'workorder_id': False,
                'buffer_workorder_id': res_move_line['workorder_id'],
            })
            # self.lot_id = False
            # self.lot_name = False
            # self.qty_done = 0.0
            # _logger.info("ADD LINE %s" % res_move_line)
            new_row = wo.active_move_line_ids.new(res_move_line)
            wo.buffered_move_line_ids += new_row
            wo.buffer_product_ids += self['mrp.workorder.buffer'].new({
                'product_id': self.product_id.id,
                'final_product_id': wo.product_id.id,
                'workorder_id': wo.id,
                'operation_id': wo.operation_id.id,
                'lot_id': lot_id and lot_id.id or False,
                'lot_name': lot_name,
                'final_lot_id': wo.final_lot_id and wo.final_lot_id.id or False,
                'qty_done': res_move_line['product_uom_qty'],
            })

    @api.onchange('lot_name', 'lot_id')
    @api.depends('workorder_id.buffer_product_ids', 'workorder_id.active_move_line_ids')
    def onchange_serial_number(self):
        res = super(StockMoveLine, self).onchange_serial_number()
        for record in self:
            if (record.lot_id or record.lot_name) \
                    and record.workorder_id \
                    and record.workorder_id.use_buffering \
                    and not self._context.get('block_split'):
                # _logger.info("TEST FOR LOT %s" % record.lot_id and record.lot_id.name)
                record._check_for_buffering()
        return res
