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
            if self.workorder_id.production_id.finished_move_line_ids.filtered(lambda r: r.lot_id == curr_lot_id):
                raise UserError(_('Using LOT/SN for panel used before.'))
            # else:
            #     try:
            #         raise RedirectWarning(_("I find this lot/SN %s in the database"
            #                                 " do you need it or do you need to go?") % curr_lot_id.name, "Delete Lot")
            #     except ValueError:
            #         _logger.info("Delete lot/SN %s" % curr_lot_id.name)
            #         curr_lot_id.unlink()
            #     else:
            #         _logger.info("Try to delete")
            # track_id = self.workorder_id.production_id.trac_ids.filtered(lambda r: r.dummy_batch == self.lot_id.name)
            production_ids = self.workorder_id.production_id.production_links_ids
            for production_id in production_ids:
                track_id |= production_id.mrp_production_id.trac_ids
            # _logger.info("WO %s(%s):%s" % (wo, track_id, self.lot_id.name))

            for trac_lines in track_id.filtered(lambda r: r.dummy_batch == curr_lot_id.name):
                sum_trac_lines |= trac_lines.mapped('lines')

            # try to search in other production orders
            # for trac in self.workorder_id.production_id.trac_links.split(","):
            #     production_ids = self.env['mrp.production'].search([('name', '=', trac)])
            #     for production_id in production_ids:
            #         _logger.info("PRODUCTION %s" % production_id)
            #         track_id = production_id.trac_ids.filtered(
            #             lambda r: r.dummy_batch == self.lot_id.name)
            #         for trac_lines in track_id:
            #             sum_trac_lines |= trac_lines.mapped('lines')
            # _logger.info("SPLIT %s" % sum_trac_lines)
            for lot, line in groupby(sum_trac_lines.sorted(lambda r: r.dummy_product_sn), lambda r: r.dummy_product_sn):
                row += 1
                lot_id = lot_obj.search([('product_id', '=', wo.product_id.id), ('name', '=', lot)])  # dummy_product_sn
                if not lot_id:
                    lot_id = lot_obj.create({
                        'name': lot,
                        'product_id': wo.product_id.id,
                        'product_uom_id': wo.product_id.product_tmpl_id.uom_id.id
                    })
                if not wo.split_production_ids.filtered(lambda r: r.lot_id == lot_id):
                    # if len(wo.split_production_ids.filtered(lambda r: r.product_id == wo.product_id and r.lot_id == lot_id).ids) == 0:
                    wo.split_production_ids += wo.split_production_ids.new({
                        'product_id': wo.product_id.id,
                        'lot_id': lot_id.id,
                        'qty_done': 1.0,
                        # 'workorder_id': wo.id,
                        # 'operation_id': wo.operation_id.id,
                    })
                # _logger.info("ADDED SPLIT %s" % wo.split_production_ids)
                unit_factor = self.move_id.unit_factor
                # if unit_factor == 0: # try to found in bom

                if row == 1:
                    self.qty_done = unit_factor
                    # _logger.info("LOT %s" % self.lot_id.name)
                else:
                    res_move_line = self._convert_to_write(self._cache)
                    res_move_line.update({
                        'qty_done': unit_factor,
                    })
                    new_row = wo.active_move_line_ids.new(res_move_line)
                    wo.active_move_line_ids += new_row
                    line_to_update |= new_row
                    # _logger.info("NEW LINE wo::%s:(%s)" % (wo, res_move_line))
                    # _logger.info("ADDED %s:%s" % (wo.split_production_ids, wo.active_move_line_ids))
                # else:
                #     try:
                #         raise RedirectWarning(_("I find this lot/SN %s in the database"
                #                                 " do you need it or do you need to go?") % lot, "Delete Lot")
                #     except ValueError:
                #         lot_id.unlink()
                #         _logger.info("Test delete")
            # line_to_update.update({'lot_id': curr_lot_id.id})
            if self.product_id.tracking == 'serial':
                sum_compare = sum([x.qty_done for x in wo.active_move_line_ids if x.lot_id == curr_lot_id])
                _logger.info("SUMS %s" % sum_compare)
                if sum_compare > 1:
                    self.qty_done = self.qty_done - (sum_compare - 1)
                elif sum_compare < 1:
                    self.qty_done = self.qty_done + (1 - sum_compare)
            # for line_up in line_to_update:
            #     _logger.info("UPDATE %s" % line_up.lot_id)

    @api.onchange('lot_name', 'lot_id')
    @api.depends('workorder_id.split_production_ids', 'workorder_id.active_move_line_ids')
    def onchange_serial_number(self):
        rtrn = super(StockMoveLine, self).onchange_serial_number()
        for record in self:
            if (record.lot_id or record.lot_name) and record.workorder_id and record.workorder_id.use_many_from_one and not self._context.get('block_split'):
                record._check_for_split()
        return rtrn

    # @api.multi
    # def write(self, vals):
    #     rtrn = super(StockMoveLine, self).write(vals)
    #     for record in self:
    #         if 'lot_id' in vals or 'lot_name' in vals:
    #             record.onchange_serial_number()
    #     return rtrn
    #
    # @api.model
    # def create(self, values):
    #     rtrn = super(StockMoveLine, self).create(values)
    #     if 'lot_id' in values or 'lot_name' in values:
    #         rtrn.onchange_serial_number()
    #     return rtrn
