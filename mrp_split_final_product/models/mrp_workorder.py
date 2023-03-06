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

    use_many_from_one = fields.Boolean('Many from one', help='Please checked it if work with many from one productions')
    hold_move_line_ids = fields.One2many('stock.move.line', 'hold_workorder_id', domain=[('done_wo', '=', False)])
    split_production_ids = fields.One2many('mrp.production.split', 'workorder_id', 'Many from one production')
    production_links = fields.Integer('Production links', compute='_compute_production_links')

    @api.multi
    def toggle_use_many_from_one(self):
        for record in self:
            record.use_many_from_one = not record.use_many_from_one
            if record.use_many_from_one:
                record.work_component = True

    @api.multi
    def _compute_production_links(self):
        for record in self:
            record.production_links = len(record.production_id.production_links_ids.ids)

    @api.multi
    @job(default_channel='root.split')
    def _fill_split_data(self):
        for record in self:
            if record.production_id.production_links_ids and record.use_many_from_one:
                tracks = self.env['mrp.europlacer.trac']
                for production in record.production_id.production_links_ids:
                    tracks |= production.mrp_production_id.trac_ids

                # tracks_lines = self.env['mrp.europlacer.trac.line']
                # track_lines = tracks.mapped('lines')
                qty_produced = 0.0
                rounding = record.production_id.product_uom_id.rounding
                count_tracks = len(tracks.ids)

                while not record.is_produced:
                    _logger.info("CURRENT LINE %s,%s/%s" % (count_tracks, record.qty_produced, record.production_id.product_qty))
                    ended_dummy_batch = [x for x in
                                         record.production_id.raw_move_line_ids.mapped('lot_id').mapped('name')]

                    if len(record.active_move_line_ids.ids) == 0:
                        moves = self.move_raw_ids.filtered(lambda ml: ml.state not in ('done', 'cancel')
                                                                      and ml.product_id.tracking != 'none'
                                                                      and ml.product_id.id != record.production_id.product_id.id)
                        for move in moves:
                            if move.product_id.tracking == 'serial':
                                record.active_move_line_ids += self.env['stock.move.line'].new({
                                    'move_id': move.id,
                                    'product_id': move.product_id.id,
                                    'lot_id': False,
                                    'product_uom_qty': 0.0,
                                    'product_uom_id': move.product_uom.id,
                                    'qty_done': move.unit_factor * record.qty_producing,
                                    'workorder_id': record.id,
                                    'done_wo': False,
                                    'location_id': move.location_id.id,
                                    'location_dest_id': move.location_dest_id.id,
                                    'date': move.date,
                                })
                    if len(record.active_move_line_ids.ids) == 0:
                        break

                    for line in record.active_move_line_ids:
                        for track in tracks.filtered(lambda r: r.dummy_batch not in ended_dummy_batch):
                            try:
                                line.lot_id = False
                                record.with_context(
                                    dict(self._context, silent_check=True, consume_additional=True)).on_barcode_scanned(
                                    'S%s' % track.dummy_batch)
                                # _logger.info("TRACK %s/%s(%s)" % (track.old_id, count_tracks, line.lot_id and line.lot_id.name))
                                line.with_context(dict(self._context, silent_check=True)).onchange_serial_number()
                                # qty_produced += len(record.split_production_ids.ids)
                                last_produced = len(record.split_production_ids.ids)
                                rest_to_produce = record.production_id.product_qty - record.qty_produced
                                if 0 < last_produced < rest_to_produce:
                                    record.record_production()
                                    break
                                elif last_produced > 0 and rest_to_produce < last_produced:
                                    return
                            except ValueError:
                                _logger.info("SKIP TRACK %s" % track)
                            count_tracks -= 1
                            # _logger.info("CURRENT PRODUCED (%s)%s:%s" % (record.split_production_ids.ids,
                            #                                              record.qty_produced,
                            #                                              record.production_id.product_qty))

                            # if float_compare(record.qty_produced, record.production_id.product_qty, precision_rounding=rounding) >= 0:
                            #     break
                    # if count_tracks <= 0:
                    #     break
                    qty_produced += 1
                    if float_compare(qty_produced, record.production_id.product_qty,
                                       precision_rounding=rounding) >= 0:
                        break
    @api.multi
    def fill_split_data(self):
        for record in self:
            if record.production_id.production_links_ids and record.use_many_from_one:
                record.with_delay()._fill_split_data()

    @api.multi
    def record_production(self):
        for record in self:
            # rtrn = {}
            res = False
            if not self._context.get('no_check_many_from_one',
                                     False) and record.use_many_from_one and record.split_production_ids:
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
                for wo_stock_line in record.active_move_line_ids.filtered(
                        lambda r: not r.done_wo and r.product_id != record.product_id):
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
                # record._generate_lot_ids()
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
