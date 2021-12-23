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
        if (self.use_bins or self.production_id.qty_produced == 0) and self.operation_id:
            # split_lot_ids = self.split_lot_ids. \
            #     filtered(lambda r: r.production_id.id == self.production_id.id and r.workorder_id.id == self.id)
            if any([x for x in self.production_id.move_raw_ids if x.operation_id == self.operation_id]):
                if self.production_id.qty_produced == 0 and self.production_id.stock_move_lines_ids:
                    self.use_bins = True
                self.split_lot_ids = False
                product_qty = {}
                product_rest_qty = {}
                moves = self.production_id.move_raw_ids.filtered(lambda move: move.state not in ('done', 'cancel')
                                                                              and move.product_id.tracking != 'none'
                                                                              and move.product_id.id != self.production_id.product_id.id)
                product_ids = moves.mapped('product_id')
                for move_line in moves:
                    if not product_qty.get(move_line.product_id):
                        product_qty[move_line.product_id] = 0.0
                    if not product_rest_qty.get(move_line.product_id):
                        product_rest_qty[move_line.product_id] = 0.0
                    product_qty[move_line.product_id] += move_line.unit_factor * self.qty_producing
                    product_rest_qty[move_line.product_id] += move_line.unit_factor * self.qty_producing
                _logger.info("TEST SPLIT BINS %s:%s" % (product_ids, self.production_id.stock_move_lines_ids))
                for line in self.production_id.stock_move_lines_ids.sorted(
                        lambda r: "%s-%s" % (r.product_id.id, r.lot_id.id)):
                    if line.lot_id and line.product_id.id in product_ids.ids:
                        products = moves.filtered(lambda r: r.product_id == line.product_id)
                        qty_used = sum([x.quantity_done for x in products])
                        qty_done = line.qty_done - qty_used
                        if qty_done <= 0 and product_rest_qty[line.product_id] == product_qty[line.product_id]:
                            continue
                        qty_new = product_qty[line.product_id]
                        # _logger.info("NEW %s-%s" % (qty_new, qty_done))
                        if qty_new > line.qty_done - qty_used:
                            qty_new = line.qty_done - qty_used

                        self.split_lot_ids += self.env['stock.production.lot.save'].new({
                            'lot_id': line.lot_id.id,
                            'production_id': self.production_id.id,
                            'workorder_id': self.id,
                            'operation_id': self.operation_id.id,
                            'product_id': line.product_id.id,
                            'qty_done': qty_new,
                        })
                        active_line_ids = self.active_move_line_ids. \
                            filtered(lambda r: r.product_id == line.product_id and not r.lot_id)
                        if active_line_ids:
                            active_line_ids.write({
                                'lot_id': line.lot_id.id,
                                'qty_done': qty_new,
                                # 'special_qty': line.qty_done,
                                # 'used_special_qty': qty_done,
                            })
                        else:
                            active_line_ids = self.active_move_line_ids. \
                                filtered(lambda r: r.product_id == line.product_id and r.lot_id == line.lot_id)
                            if qty_new > 0.0 and not active_line_ids:
                                self.env['stock.move.line'].create({
                                    'move_id': products[0].id,
                                    'product_uom_qty': 0,
                                    'product_uom_id': products[0].product_uom.id,
                                    'qty_done': qty_new,
                                    'product_id': products[0].product_id.id,
                                    'production_id': self.production_id.id,
                                    'workorder_id': self.id,
                                    'done_wo': False,
                                    'location_id': products[0].location_id.id,
                                    'location_dest_id': products[0].location_dest_id.id,
                                    'lot_id': line.lot_id.id,
                                    # 'special_qty': line.qty_done,
                                    # 'used_special_qty': qty_done,
                                })
                        product_qty[line.product_id] -= qty_new

                if self.production_id.stock_move_lines_ids:
                    active_line_ids = self.active_move_line_ids.filtered(lambda r: not r.lot_id)
                    if active_line_ids:
                        active_line_ids.unlink()

            # elif any([x for x in self.production_id.move_raw_ids if x.operation_id == self.operation_id]):
            #     for line in self.production_id.stock_move_lines_ids:
            #         moves = self.move_raw_ids.filtered(lambda move: move.state not in ('done', 'cancel')
            #                                                         and move.product_id.tracking != 'none'
            #                                                         and move.product_id.id != self.production_id.product_id.id)
            #         products = moves.filtered(lambda r: r.product_id == line.product_id)
            #         product_ids = moves.mapped('product_id')
            #         for move_line in moves:
            #             if not product_qty.get(move_line.product_id):
            #                 product_qty[move_line.product_id] = 0.0
            #             if not product_rest_qty.get(move_line.product_id):
            #                 product_rest_qty[move_line.product_id] = 0.0
            #             product_qty[move_line.product_id] += move_line.unit_factor * self.qty_producing
            #             product_rest_qty[move_line.product_id] += move_line.unit_factor * self.qty_producing
            #         _logger.info("TEST SPLIT BINS %s:%s" % (product_ids, self.production_id.stock_move_lines_ids))
            #         if line.lot_id and line.product_id.id in product_ids.ids:
            #             products = moves.filtered(lambda r: r.product_id == line.product_id)
            #             qty_used = sum([x.quantity_done for x in products])
            #             qty_done = line.qty_done - qty_used
            #             if qty_done <= 0 and product_rest_qty[line.product_id] == product_qty[line.product_id]:
            #                 continue
            #             qty_new = product_qty[line.product_id]
            #             # _logger.info("NEW %s-%s" % (qty_new, qty_done))
            #             if qty_new > line.qty_done - qty_used:
            #                 qty_new = line.qty_done - qty_used
            #
            #             if line.qty_done > qty_used:
            #                 for split_line in self.split_lot_ids. \
            #                         filtered(lambda r: r.product_id == line.product_id and r.lot_id == line.lot_id):
            #                     split_line.qty_done = qty_new
            #             else:
            #                 split_lines = self.split_lot_ids. \
            #                     filtered(lambda r: r.product_id == line.product_id and r.lot_id == line.lot_id)
            #                 split_lines.unlink()
            #             active_line_ids = self.active_move_line_ids.filtered(
            #                 lambda r: r.product_id == line.product_id and not r.lot_id)
            #             if active_line_ids:
            #                 active_line_ids.write({
            #                     'lot_id': line.lot_id.id,
            #                     'qty_done': qty_new,
            #                     'special_qty': line.qty_done,
            #                     'used_special_qty': qty_done,
            #                 })
            #             else:
            #                 active_line_ids = self.active_move_line_ids. \
            #                     filtered(lambda r: r.product_id == line.product_id and r.lot_id == line.lot_id)
            #                 if qty_new > 0.0 and not active_line_ids:
            #                     self.env['stock.move.line'].create({
            #                         'move_id': products[0].id,
            #                         'product_uom_qty': 0,
            #                         'product_uom_id': products[0].product_uom.id,
            #                         'qty_done': qty_new,
            #                         'product_id': products[0].product_id.id,
            #                         'production_id': self.production_id.id,
            #                         'workorder_id': self.id,
            #                         'done_wo': False,
            #                         'location_id': products[0].location_id.id,
            #                         'location_dest_id': products[0].location_dest_id.id,
            #                         'lot_id': line.lot_id.id,
            #                         'special_qty': line.qty_done,
            #                         'used_special_qty': qty_done,
            #                     })
            #             product_qty[line.product_id] -= qty_new
            #
            #         if self.production_id.stock_move_lines_ids:
            #             active_line_ids = self.active_move_line_ids.filtered(lambda r: not r.lot_id)
            #             if active_line_ids:
            #                 active_line_ids.unlink()

    @api.multi
    def button_empty_bins(self):
        res = super(MrpWorkorder, self).button_empty_bins()
        self._generate_lot_ids()
