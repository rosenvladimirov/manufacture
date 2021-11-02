# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime
from itertools import groupby

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools import float_compare, float_round
from odoo.addons import decimal_precision as dp

import logging
_logger = logging.getLogger(__name__)


class MrpWorkorder(models.Model):
    _inherit = 'mrp.workorder'

    use_many_from_one = fields.Boolean('Many from one', help='Please checked it if work with many from one productions')
    hold_move_line_ids = fields.One2many('stock.move.line', 'hold_workorder_id', domain=[('done_wo', '=', False)])
    split_production_ids = fields.One2many('mrp.production.split', 'workorder_id', 'Many from one production')

    @api.multi
    def toggle_use_many_from_one(self):
        for record in self:
            record.use_many_from_one = not record.use_many_from_one
            if record.use_many_from_one:
                record.work_component = True

    @api.multi
    def record_production(self):
        for record in self:
            # rtrn = {}
            res = False
            if not self._context.get('no_check_many_from_one', False) and record.use_many_from_one and record.split_production_ids:
                # calculate consumption for serial to be 1 unit
                qty = {}
                for product, lines in groupby(record.active_move_line_ids.sorted(lambda r: r.product_id.id),
                                              lambda r: r.product_id.id):
                    save_lines = list(lines)
                    qty[product] = sum([x.qty_done for x in save_lines if x.product_id.tracking == 'serial'])
                    if qty[product] != 1:
                        max_lines = sum([1 for x in save_lines if x.product_id.tracking == 'serial'])
                        qty_to_add = (1 - qty[product]) / max_lines
                        for line in save_lines:
                            if line.product_id.tracking == 'serial':
                                line.qty_done += qty_to_add
                for wo_stock_line in record.active_move_line_ids.filtered(lambda r: not r.done_wo and r.product_id != record.product_id):
                    workorder_id = wo_stock_line.workorder_id
                    wo_stock_line.write({
                        'hold_workorder_id': workorder_id.id,
                        'workorder_id': False,
                    })
                split_production_ids = record.split_production_ids
                record.split_production_ids = False
                for line_product in split_production_ids:
                    record.product_id = line_product.product_id
                    record.final_lot_id = line_product.lot_id
                    for wo_stock_line in record.hold_move_line_ids:
                        workorder_id = wo_stock_line.hold_workorder_id
                        wo_stock_line.write({
                            'workorder_id': workorder_id.id,
                            'hold_workorder_id': False
                        })
                        break
                    res = record.with_context(dict(self._context, no_check_many_from_one=True)).record_production()
                    # _logger.info("PRODUCED %s/%s:%s(%s)" % (self.qty_produced, self.production_id.product_qty, self.state, self.time_ids))
                record.hold_move_line_ids.write({'hold_workorder_id': False})
                record._generate_lot_ids()
            else:
                res = super(MrpWorkorder, self).record_production()
            return res

    def _generate_lot_ids(self):
        if self._context.get('no_check_many_from_one'):
            return
        return super(MrpWorkorder, self)._generate_lot_ids()

    def _assign_default_final_lot_id(self):
        if self.use_many_from_one:
            self.work_component = True
        else:
            super(MrpWorkorder, self)._assign_default_final_lot_id()


class MrpProductionSplit(models.Model):
    _name = "mrp.production.split"
    _description = "Many to one production"

    workorder_id = fields.Many2one('mrp.workorder', 'Work Orders')
    operation_id = fields.Many2one('mrp.routing.workcenter', 'Operation To Consume')
    product_id = fields.Many2one('product.product', 'Product', domain=[('type', 'in', ['product', 'consu'])])
    lot_id = fields.Many2one('stock.production.lot', 'Lot/Serial Number')
    qty_done = fields.Float('Quantity done')