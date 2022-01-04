# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _

import logging

_logger = logging.getLogger(__name__)


class MrpWorkorder(models.Model):
    _inherit = 'mrp.workorder'

    # stock_move_lines_ids = fields.Many2many(
    #    comodel_name='mrp.production',
    #    relation='mrp_production_stock_move_line_rel',
    #    column1='mrp_production_id',
    #    column2='stock_move_line_id',
    #    string='Stock moves',
    # )

    def _generate_lot_ids(self):
        super(MrpWorkorder, self)._generate_lot_ids()
        # _logger.info("_generate_lot_ids %s:%s" % (self.production_id.stock_move_lines_ids,
        #                                           self.move_raw_ids.mapped('move_line_ids')))
        if len(self.production_id.stock_move_lines_ids.ids) > 0 and len(self.move_raw_ids.ids) > 0:
            product_qty = {}
            stock_move_lines_ids = self.production_id.stock_move_lines_ids.mapped('product_id').ids
            active_line_unlink_ids = self.env['stock.move.line']
            used_special_qty_ids = self.move_raw_ids
            for line in used_special_qty_ids.mapped('move_line_ids').\
                    filtered(lambda r: r.lot_id and r.product_id.id in stock_move_lines_ids):
                if not product_qty.get(line.product_id):
                    product_qty[line.product_id] = {}
                if not product_qty[line.product_id].get(line.lot_id):
                    product_qty[line.product_id][line.lot_id] = (0.0, 0.0, False)
                product_qty[line.product_id][line.lot_id] = (
                    product_qty[line.product_id][line.lot_id][0] + line.product_qty,
                    product_qty[line.product_id][line.lot_id][1] + line.qty_done,
                    line.move_id,
                )
            # _logger.info("MOVES %s" % product_qty)
            for product_id, lot_ids in product_qty.items():
                qty_to_use = 0.0
                for lot_id, line in lot_ids.items():
                    if not lot_id:
                        continue
                    active_line_not_lot_ids = self.active_move_line_ids. \
                        filtered(lambda r: r.product_id == product_id and not r.lot_id)
                    active_line_lot_ids = self.active_move_line_ids. \
                        filtered(lambda r: r.product_id == product_id and r.lot_id == lot_id and r.qty_done != 0.0)
                    move_id = line[2]
                    qty_done = move_id.unit_factor * self.qty_producing
                    qty_rest = line[0] - line[1]
                    qty_to_use += qty_rest > qty_done and qty_done or qty_rest
                    _logger.info("PRODUCT-LOT %s:%s(%s=%s)" % (product_id.display_name, lot_id.name, qty_rest, qty_to_use))
                    if qty_rest > 0:
                        if self.use_bins:
                            if not self.split_lot_ids.\
                                    filtered(lambda r: r.product_id == move_id.product_id and r.lot_id == lot_id):
                                self.split_lot_ids += self.env['stock.production.lot.save'].new({
                                    'lot_id': lot_id.id,
                                    'production_id': self.production_id.id,
                                    'workorder_id': self.id,
                                    'operation_id': self.operation_id.id,
                                    'product_id': move_id.product_id.id,
                                    'qty_done': qty_rest > qty_done and qty_done or qty_rest,
                                })

                        if active_line_not_lot_ids:
                            active_line_not_lot_ids.write({
                                'lot_id': lot_id.id,
                                'qty_done': qty_rest > qty_done and qty_done or qty_rest,
                            })
                        elif active_line_lot_ids:
                            active_line_lot_ids.write({
                                'qty_done': qty_rest > qty_done and qty_done or qty_rest,
                            })
                        else:
                            self.env['stock.move.line'].create({
                                'move_id': move_id.id,
                                'product_uom_qty': 0,
                                'product_uom_id': move_id.product_uom.id,
                                'qty_done': qty_rest > qty_done and qty_done or qty_rest,
                                'product_id': move_id.product_id.id,
                                'production_id': self.production_id.id,
                                'workorder_id': self.id,
                                'done_wo': False,
                                'location_id': move_id.location_id.id,
                                'location_dest_id': move_id.location_dest_id.id,
                                'lot_id': lot_id.id,
                            })
                    else:
                        active_line_unlink_ids |= active_line_lot_ids
            for line in active_line_unlink_ids:
                line.unlink()

    @api.multi
    def button_empty_bins(self):
        res = super(MrpWorkorder, self).button_empty_bins()
        self.active_move_line_ids = False
        # if not self.active_move_line_ids:
        #     self.active_move_line_ids = self.move_raw_ids.mapped('move_line_ids')
        self._generate_lot_ids()
        # self.invalidate_cache(fnames=['active_move_line_ids'])
        # _logger.info("active_move_line_ids %s" % self.active_move_line_ids)
