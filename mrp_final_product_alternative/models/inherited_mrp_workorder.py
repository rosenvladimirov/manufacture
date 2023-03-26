# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models, fields, api, _

import logging

_logger = logging.getLogger(__name__)


class MrpWorkorder(models.Model):
    _inherit = 'mrp.workorder'

    mrp_production_ids = fields.Many2many('mrp.production', string='Production orders')
    alternative_stock_move_ids = fields.Many2many('stock.move.line', string='Stock move',
                                                  compute='_compute_alternatives')

    @api.multi
    def _compute_alternatives(self):
        for record in self:
            record.alternative_stock_move_ids = self.env['stock.move.line']
            for line in record.mrp_production_ids:
                record.alternative_stock_move_ids |= line.mapped('move_raw_ids').mapped('move_line_ids')

    @api.onchange('mrp_production_ids')
    def onchange_mrp_production_ids(self):
        for record in self:
            if len(record.mrp_production_ids.ids) > 0:
                record._compute_alternatives()

    def _check_product(self, product, qty=1.0, lot=False, code=False, use_date=False):
        if len(self.mrp_production_ids.ids) > 0:
            stock_move_line_id = self.alternative_stock_move_ids.filtered(lambda r: r.lot_id.name == lot)
            if len(stock_move_line_id.ids) > 1:
                stock_move_line_id = stock_move_line_id[0]
            if stock_move_line_id:
                lot = stock_move_line_id.lot_produced_id.name
        return super(MrpWorkorder, self)._check_product(product, qty=qty, lot=lot, code=code, use_date=use_date)
