# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from datetime import datetime
from itertools import groupby

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models, _
from odoo.addons.queue_job.job import job

from odoo.exceptions import UserError
from odoo.tools import float_compare, float_round
from odoo.addons import decimal_precision as dp

import logging

_logger = logging.getLogger(__name__)


class MrpWorkorder(models.Model):
    _inherit = 'mrp.workorder'

    use_buffering = fields.Boolean('Buffering', help='Please checked it if wand to buffer the activities')
    buffer_product_ids = fields.One2many('mrp.workorder.buffer', 'workorder_id', 'Buffering workorder')
    buffered_move_line_ids = fields.One2many('stock.move.line', 'buffer_workorder_id',
                                             domain=[('done_wo', '=', False)])
    buffered_qty_producing = fields.Float(
        'Buffered Produced Quantity', default=1.0,
        digits=dp.get_precision('Product Unit of Measure'),
        compute='_get_buffered_qty_producing',
    )
    buffered_final_lot_id = fields.Many2one(
        'stock.production.lot', 'Lot/Serial Number',
        compute='_get_buffered_final_lot_id'
    )

    @api.multi
    def _get_buffered_qty_producing(self):
        for record in self:
            record.buffered_qty_producing = record.buffered_move_line_ids and record.buffered_move_line_ids[-1].buffered_qty_producing or 0.0

    @api.multi
    def _get_buffered_final_lot_id(self):
        for record in self:
            record.buffered_final_lot_id = record.buffered_move_line_ids and record.buffered_move_line_ids[-1].final_lot_id or False

    @api.multi
    def toggle_use_buffering(self):
        for record in self:
            record.use_buffering = not record.use_buffering
            if record.use_buffering:
                record.work_component = True

    def record_production(self):
        for record in self:
            res = False
            if not self._context.get('no_check_buffering', False) \
                    and record.use_buffering and record.buffer_product_ids:
                for final_product_id, lines in groupby(record.buffer_product_ids.sorted(lambda r: r.final_product_id.id), lambda r: r.final_product_id):
                    to_remove = self.env['stock.move.line']
                    copy_lines = lines
                    for line in copy_lines:
                        to_remove += record.active_move_line_ids.\
                            filtered(lambda r: r.product_id == line.product_id and r.lot_id == line.lot_id and r.workorder_id)
                        to_adding = record.buffered_move_line_ids.\
                            filtered(lambda r: r.product_id == line.product_id and r.lot_id == line.lot_id)
                        if to_adding:
                            to_adding = to_adding[0]
                            to_adding_value = to_adding._convert_to_write(to_adding._cache)
                            workorder_id = to_adding_value['buffer_workorder_id']
                            to_adding_value.update({
                                'workorder_id': workorder_id,
                                'buffer_workorder_id': False
                            })
                            record.active_move_line_ids += self.env['stock.move.line'].new(to_adding_value)
                            to_adding.unlink()

                    to_remove.unlink()
                    record.product_id = final_product_id
                    record.final_lot_id = copy_lines[0].final_lot_id
                    res = record.with_context(dict(self._context, no_check_buffering=True)).record_production()

                record._generate_lot_ids()
            else:
                res = super(MrpWorkorder, self).record_production()
            return res

    def _generate_lot_ids(self):
        if self._context.get('no_check_buffering'):
            return
        return super(MrpWorkorder, self)._generate_lot_ids()

    def _assign_default_final_lot_id(self):
        if self.use_buffering:
            self.work_component = True
        else:
            super(MrpWorkorder, self)._assign_default_final_lot_id()


class MrpWorkorderBuffer(models.Model):
    _name = "mrp.workorder.buffer"
    _description = "Buffering workorder lines"

    workorder_id = fields.Many2one('mrp.workorder', 'Work Orders', index=True, required=True, ondelete='cascade')
    operation_id = fields.Many2one('mrp.routing.workcenter', 'Operation To Consume')
    product_id = fields.Many2one('product.product', 'Product', domain=[('type', 'in', ['product', 'consu'])])
    final_product_id = fields.Many2one('product.product', 'Final product')
    lot_id = fields.Many2one('stock.production.lot', 'Lot/Serial Number')
    final_lot_id = fields.Many2one('stock.production.lot', 'Lot/Serial Number')
    qty_done = fields.Float('Quantity done')
    lot_name = fields.Char('Lot name')
    qty_producing = fields.Float('Currently Produced Quantity', default=1.0,
                                 digits=dp.get_precision('Product Unit of Measure'),)
