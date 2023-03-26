# coding: utf-8
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models, fields, api, _

import logging

from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class MrpWorkOrderSeries(models.TransientModel):
    _name = 'mrp.workorder.series'
    _description = 'Generate SN/Lot by series in work order'
    # _inherit = ['barcodes.barcode_events_mixin']

    workorder_id = fields.Many2one('mrp.workorder', 'Manufacture Workorder')
    lot_ids = fields.Many2many('stock.production.lot', string='SN/Lots')
    range_start = fields.Char('Range start')
    range_stop = fields.Char('Range stop')
    bulk = fields.Integer('Bulk')
    product_id = fields.Many2one('product.product')
    # twin_product_id = fields.Many2one('product.product')

    @api.model
    def default_get(self, default_fields):
        res = super(MrpWorkOrderSeries, self).default_get(default_fields)
        workorder_id = False
        if res['workorder_id']:
            workorder_id = self.env['mrp.workorder'].browse(res['workorder_id'])
        if not workorder_id:
            workorder_id = self.env['mrp.workorder'].browse(self._context['active_id'])
        if workorder_id:
            res['product_id'] = workorder_id.product_id.id
        return res

    @api.onchange('range_start')
    def _onchange_range_start(self):
        _logger.info("START %s STOP %s (%s)" % (self.range_start, self.range_stop, self.bulk))
        if int(self.range_start) != 0:
            self.range_stop = str(int(self.range_start) + self.bulk)

    @api.onchange('bulk')
    @api.depends('range_stop', 'range_start')
    def _onchange_bulk(self):
        _logger.info("START %s STOP %s (%s)" % (self.range_start, self.range_stop, self.bulk))
        if int(self.range_start) != 0:
            self.range_stop = str(int(self.range_start) + self.bulk)

    @api.onchange('range_stop')
    @api.depends('lot_ids')
    def _onchange_range_stop(self):
        _logger.info("START1 %s STOP1 %s" % (self.range_start, self.range_stop))
        lot_obj = self.env['stock.production.lot']
        product_id = self.product_id
        force_company = self.workorder_id.production_id.company_id.id
        if int(self.range_start) != 0 and int(self.range_stop) != 0:
            seq_id = self.env['ir.sequence'].search([('code', '=', 'stock.lot.serial'),
                                                     ('company_id', 'in', [force_company, False])],
                                                    order='company_id', limit=1)
            for item in range(int(self.range_start), int(self.range_stop)+1):
                lot_name = seq_id.get_next_char(item)
                # _logger.info("%s = START %s STOP %s" % (lot_name, self.range_start, self.range_stop))
                lot_id = self.env['stock.production.lot'].search([
                    ('product_id', '=', product_id.id),
                    ('name', '=', lot_name)
                ])
                if not lot_id:
                    lot_id = lot_obj.create({
                        'name': lot_name,
                        'product_id': product_id.id,
                        'product_uom_id': product_id.product_tmpl_id.uom_id.id,
                    })
                self.lot_ids |= lot_id

    @api.multi
    def generate_series(self):
        self.ensure_one()
        if self._context.get('active_model') == 'mrp.workorder' and self._context.get('active_ids'):
            workorder = self.env['mrp.workorder'].browse(self._context['active_ids'])
        else:
            workorder = self.workorder_id

        if workorder and workorder.product_tracking:
            if workorder.working_state != 'blocked':
                lot_obj = self.env['stock.production.lot']

                for lot_id in self.lot_ids:
                    workorder.qty_producing = 1.0
                    workorder.button_empty_bins()
                    # if self.twin_product_id:
                    #     twin_lot_id = self.env['stock.production.lot'].search([
                    #         ('product_id', '=', self.twin_product_id.id),
                    #         ('name', '=', lot_id.name)
                    #     ])
                    #     if not twin_lot_id:
                    #         twin_lot_id = lot_obj.create({
                    #             'name': lot_id.name,
                    #             'product_id': self.twin_product_id.id,
                    #             'product_uom_id': self.twin_product_id.product_tmpl_id.uom_id.id,
                    #         })
                    #     for line in workorder.active_move_line_ids.filtered(lambda r: r.product_id == self.product_id):
                    #         line.lot_id = twin_lot_id
                    workorder.button_start()
                    if workorder.product_tracking:
                        workorder.on_barcode_scanned(lot_id.name)
                    _logger.info(
                        _('Put for produce %s in work order %s' % (workorder.qty_producing, workorder.name)))
                    try:
                        workorder.record_production()
                    except ValueError:
                        _logger.info(_('Error when validate work order'))
            else:
                raise UserError(_('The work order %s in state %s') %
                                (workorder.name, workorder.working_state))
        else:
            return {'type': 'ir.actions.act_window_close'}
