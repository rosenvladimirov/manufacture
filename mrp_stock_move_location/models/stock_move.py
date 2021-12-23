# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _
from itertools import groupby
import logging

from odoo.exceptions import UserError, RedirectWarning

_logger = logging.getLogger(__name__)


class StockMove(models.Model):
    _inherit = 'stock.move'

    production_ids = fields.Many2many(
        comodel_name='mrp.production',
        relation='mrp_production_stock_move_rel',
        column1='stock_move_id',
        column2='mrp_production_id',
        string='Productions',
    )

    def _action_assign(self):
        for record in self:
            for move in record.filtered(lambda x: x.production_id or x.raw_material_production_id):
                production_id = record.production_id or record.raw_material_production_id
                for line in production_id.stock_move_lines_ids.\
                        sorted(lambda r: "%s-%s" % (r.product_id.id, r.lot_id.id)).\
                        filtered(lambda r: r.product_id == move.product_id):
                    move_line_ids = move.move_line_ids.filtered(lambda r: r.production_id == line.product_id and r.lot_id == line.lot_id)
                    if not move_line_ids:
                        reserved_quant = lambda: None
                        reserved_quant.location_id = line.location_dest_id
                        reserved_quant.lot_id = line.lot_id
                        reserved_quant.package_id = line.package_id
                        reserved_quant.owner_id = line.owner_id
                        self.env['stock.move.line'].create(move._prepare_move_line_vals(
                            quantity=line.qty_done,
                            reserved_quant=reserved_quant))
        return super(StockMove, self)._action_assign()


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    production_ids = fields.Many2many(
        comodel_name='mrp.production',
        relation='mrp_production_stock_move_line_rel',
        column1='stock_move_line_id',
        column2='mrp_production_id',
        string='Productions',
    )
    # special_qty = fields.Float(
    #     string='Special Quantity',
    #     help='Quantity from other move in MRP work order.',
    # )
    # used_special_qty = fields.Float(
    #     string='Special Used Quantity',
    #     help='Used quantity from other move in MRP work order.',
    # )
    @api.model
    def create(self, vals):
        #_logger.info("VALS CREATE %s" % vals)
        if 'move_id' in vals:
            move = self.env['stock.move'].browse(vals['move_id'])
            if move.production_ids:
                vals['production_ids'] = [(6, False, move.production_ids.ids)]
        return super(StockMoveLine, self).create(vals)

    @api.multi
    def write(self, vals):
        for record in self:
            # _logger.info("VALS WRITE %s" % vals)
            if record.move_id and record.move_id.production_ids and not record.production_ids:
                vals['production_ids'] = [(6, False, record.move_id.production_ids.ids)]
        return super(StockMoveLine, self).write(vals)
