# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _


class MrpBom(models.Model):
    _inherit = 'mrp.bom'

    child_bom_line_ids = fields.One2many('mrp.bom.line', 'child_bom_id', 'Semi-product BoM Lines', copy=True)
    split_bom_line_ids = fields.One2many('mrp.bom.line', string='To split BoM Lines',
                                         compute="_compute_split_bom_line_ids")

    @api.multi
    def _compute_split_bom_line_ids(self):
        for record in self:
            record.split_bom_line_ids = record.bom_line_ids.filtered(lambda r: r.child_product_tmpl_id)

    @api.multi
    def split_to_child_product(self):
        for record in self:
            unlink_bom_line = self.env['mrp.bom.line']
            for line in record.bom_line_ids:
                if line.child_product_tmpl_id:
                    child_product_tmpl_id = line.child_product_tmpl_id
                    child_product_id = line.child_product_id
                    bom = child_product_tmpl_id.bom_id
                    if not bom or bom.product_id != child_product_id:
                        bom = bom.create({
                            'code': 'From %s' % record.product_tmpl_id.name,
                            'type': 'normal',
                            'product_tmpl_id': child_product_tmpl_id.id,
                            'product_id': child_product_id and child_product_id.id or False,
                            'product_qty': 1.0,
                            'product_uom_id': child_product_tmpl_id.uom_id.id,
                        })
                    bom_line = line.copy()
                    unlink_bom_line |= line
                    bom_line = bom_line._convert_to_write(bom_line._cache)
                    bom_line.update({
                        'bom_id': bom.id,
                        'child_bom_id': record.id,
                    })
                    self.env['mrp.bom.line'].create(bom_line)
            if unlink_bom_line:
                unlink_bom_line.unlink()

    @api.multi
    def merge_back_child_product(self):
        for record in self:
            unlink_bom_line = self.env['mrp.bom.line']
            for line in record.child_bom_line_ids:
                bom = line.bom_id
                bom_line = line.copy()
                unlink_bom_line |= line
                bom_line = bom_line._convert_to_write(bom_line._cache)
                bom_line.update({
                    'bom_id': record.id,
                    'child_bom_id': False,
                    'child_product_tmpl_id': bom.product_tmpl_id.id,
                    'child_product_id': bom.product_id and bom.product_id.id or False
                })
                self.env['mrp.bom.line'].create(bom_line)


class MrpBomLine(models.Model):
    _inherit = 'mrp.bom.line'

    child_bom_id = fields.Many2one('mrp.bom', 'Semi-product Parent BoM', index=True, ondelete='cascade', required=True)
    child_product_tmpl_id = fields.Many2one(
        'product.template', 'Semi-Product',
        domain="[('type', 'in', ['product', 'consu'])]")
    child_product_id = fields.Many2one(
        'product.product', 'Semi-Product Variant',
        domain="['&', ('product_tmpl_id', '=', product_tmpl_id), ('type', 'in', ['product', 'consu'])]",
        help="If a product variant is defined the BOM is available only for this product.")

    @api.onchange
    def onchange_product_id(self):
        for record in self:
            if not record.child_product_tmpl_id and record.child_product_id:
                record.child_product_tmpl_id = record.child_product_id.product_tmpl_id
