# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _
from itertools import groupby
import logging

from odoo.exceptions import UserError, RedirectWarning

_logger = logging.getLogger(__name__)


class StockMoveLine(models.Model):
    _inherit = 'stock.move.line'

    split_product_id = fields.Many2one('mrp.production.split', 'Split final product')
    hold_workorder_id = fields.Many2one('mrp.workorder', 'Work Order')

    def _check_for_split(self):
        if self.workorder_id and self.workorder_id.use_many_from_one:
            row = 0
            curr_lot_id = self.lot_id
            line_to_update = self
            lot_obj = self.env['stock.production.lot']
            track_id = self.env['mrp.europlacer.trac']
            sum_trac_lines = self.env['mrp.europlacer.trac.line']
            wo = self.workorder_id

            production_ids = self.workorder_id.production_id.production_links_ids
            for production_id in production_ids:
                track_id |= production_id.mrp_production_id.trac_ids
            track_ids = track_id.filtered(lambda r: r.dummy_batch == curr_lot_id.name)
            if len(track_ids.ids) == 0:
                raise UserError(_('This LOT/SN from search panel missing in linked production order.'))

            for trac_lines in track_ids:
                sum_trac_lines |= trac_lines.mapped('lines')

            # _logger.info("SEARCH TRACKS %s:%s" % (curr_lot_id.name, track_ids))
            for lot, line in groupby(sum_trac_lines.sorted(lambda r: r.dummy_product_sn), lambda r: r.dummy_product_sn):
                row += 1
                lot_id = lot_obj.search([('product_id', '=', wo.product_id.id), ('name', '=', lot)])  # dummy_product_sn
                if not lot_id:
                    lot_id = lot_obj.create({
                        'name': lot,
                        'product_id': wo.product_id.id,
                        'product_uom_id': wo.product_id.product_tmpl_id.uom_id.id
                    })

                # _logger.info("SEARCH FOR ADD %s" % lot)
                if self.workorder_id.production_id.finished_move_line_ids.filtered(lambda r: r.lot_id == lot_id):
                    if self._context.get('silent_check'):
                        continue
                    raise UserError(_('Using LOT/SN for panel used before in production order.'))

                if len(wo.split_production_ids.filtered(lambda r: r.lot_id == lot_id).ids) > 0:
                    if self._context.get('silent_check'):
                        continue
                    raise UserError(_('Using LOT/SN for panel used in some work order.'))

                wo.split_production_ids += wo.split_production_ids.new({
                    'product_id': wo.product_id.id,
                    'lot_id': lot_id.id,
                    'qty_done': 1.0,
                })
                # _logger.info("ADDED SPLIT %s" % wo.split_production_ids)
                unit_factor = self.move_id.unit_factor
                # if unit_factor == 0: # try to found in bom
                if row == 1:
                    self.qty_done = unit_factor
                    # _logger.info("LOT %s" % self.lot_id.name)
                else:
                    res_move_line = self._convert_to_write(self._cache)
                    if 'product_uom_qty' in res_move_line:
                        del res_move_line['product_uom_qty']
                    if 'product_qty' in res_move_line:
                        del res_move_line['product_qty']
                    # del res_move_line['write_date']

                    res_move_line.update({
                        'qty_done': unit_factor,
                        # 'product_qty': unit_factor,
                    })
                    # self.move_id.product_qty += unit_factor
                    # _logger.info("ADD LINE %s" % res_move_line)
                    new_row = wo.active_move_line_ids.new(res_move_line)
                    wo.active_move_line_ids += new_row
                    line_to_update |= new_row

            if self.product_id.tracking == 'serial':
                sum_compare = sum([x.qty_done for x in wo.active_move_line_ids if x.lot_id == curr_lot_id])
                # _logger.info("SUMS %s,  %s" % (sum_compare , self.qty_done))
                if sum_compare > 1:
                    if sum_compare < self.qty_done + 1:
                        self.qty_done = self.qty_done - (sum_compare - 1)
                    else:
                        self.qty_done = 0
                elif sum_compare < 1:
                    self.qty_done = self.qty_done + (1 - sum_compare)

    @api.onchange('lot_name', 'lot_id')
    @api.depends('workorder_id.split_production_ids', 'workorder_id.active_move_line_ids')
    def onchange_serial_number(self):
        rtrn = super(StockMoveLine, self).onchange_serial_number()
        for record in self:
            if (
                    record.lot_id or record.lot_name) and record.workorder_id and record.workorder_id.use_many_from_one and not self._context.get(
                    'block_split'):
                # _logger.info("TEST FOR LOT %s" % record.lot_id and record.lot_id.name)
                record._check_for_split()
        return rtrn
