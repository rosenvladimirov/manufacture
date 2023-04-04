# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_round
from collections import defaultdict
from odoo.addons.mrp.models.mrp_bom import MrpBom as mrpbom
from odoo.addons.mrp.models.mrp_bom import MrpBomLine as mrpbomline


class MrpBom(models.Model):
    """ Fix bom explore from line monkey path """
    _inherit = 'mrp.bom'

    def explode(self, product, quantity, picking_type=False):
        """
            Explodes the BoM and creates two lists with all the information you need: bom_done and line_done
            Quantity describes the number of times you need the BoM: so the quantity divided by the number created by the BoM
            and converted into its UoM
        """
        from collections import defaultdict

        graph = defaultdict(list)
        V = set()

        def check_cycle(v, visited, recStack, graph):
            visited[v] = True
            recStack[v] = True
            for neighbour in graph[v]:
                if visited[neighbour] == False:
                    if check_cycle(neighbour, visited, recStack, graph) == True:
                        return True
                elif recStack[neighbour] == True:
                    return True
            recStack[v] = False
            return False

        product_ids = set()
        product_boms = {}

        def update_product_boms(force_product_ids=False, bom_type='phantom'):
            if not force_product_ids:
                force_product_ids = product_ids
            products = self.env['product.product'].browse(force_product_ids)
            product_boms.update(self._bom_find(products, picking_type=picking_type or self.picking_type_id,
                                               company_id=self.company_id.id, bom_type=bom_type))
            # Set missing keys to default value
            for product in products:
                product_boms.setdefault(product, self.env['mrp.bom'])

        boms_done = [(self, {'qty': quantity, 'product': product, 'original_qty': quantity, 'parent_line': False})]
        lines_done = []
        V |= set([product.product_tmpl_id.id])

        bom_lines = []
        for bom_line in self.bom_line_ids:
            product_id = bom_line.product_id
            V |= set([product_id.product_tmpl_id.id])
            graph[product.product_tmpl_id.id].append(product_id.product_tmpl_id.id)
            bom_lines.append((bom_line, product, quantity, False))
            product_ids.add(product_id.id)
        update_product_boms()
        product_ids.clear()
        while bom_lines:
            current_line, current_product, current_qty, parent_line = bom_lines[0]
            bom_lines = bom_lines[1:]

            if current_line._skip_bom_line(current_product):
                continue

            line_quantity = current_qty * current_line.product_qty

            if current_line.type == 'phantom' and current_line.type != current_line.bom_id.type:
                type_product_ids = set()
                type_product_ids.add(current_line.product_id)
                update_product_boms(force_product_ids=type_product_ids, bom_type='normal')

            if current_line.product_id not in product_boms:
                update_product_boms()
                product_ids.clear()
            if current_line.force_bom_id:
                bom = current_line.force_bom_id
            else:
                bom = product_boms.get(current_line.product_id)
            if bom:
                converted_line_quantity = current_line.product_uom_id._compute_quantity(line_quantity / bom.product_qty,
                                                                                        bom.product_uom_id)
                bom_lines += [(line, current_line.product_id, converted_line_quantity, current_line) for line in
                              bom.bom_line_ids]
                for bom_line in bom.bom_line_ids:
                    graph[current_line.product_id.product_tmpl_id.id].append(bom_line.product_id.product_tmpl_id.id)
                    if bom_line.product_id.product_tmpl_id.id in V and check_cycle(
                            bom_line.product_id.product_tmpl_id.id, {key: False for key in V},
                            {key: False for key in V}, graph):
                        raise UserError(
                            _('Recursion error!  A product with a Bill of Material should not have itself in its BoM or child BoMs!'))
                    V |= set([bom_line.product_id.product_tmpl_id.id])
                    if bom_line.product_id not in product_boms:
                        product_ids.add(bom_line.product_id.id)
                boms_done.append((bom,
                                  {'qty': converted_line_quantity, 'product': current_product, 'original_qty': quantity,
                                   'parent_line': current_line}))
            else:
                # We round up here because the user expects that if he has to consume a little more, the whole UOM unit
                # should be consumed.
                rounding = current_line.product_uom_id.rounding
                line_quantity = float_round(line_quantity, precision_rounding=rounding, rounding_method='UP')
                lines_done.append((current_line,
                                   {'qty': line_quantity, 'product': current_product, 'original_qty': quantity,
                                    'parent_line': parent_line}))

        return boms_done, lines_done


mrpbom.explode = MrpBom.explode


class MrpBomLine(models.Model):
    """ Fix bom explore and type from line monkey path """
    _inherit = 'mrp.bom.line'

    force_bom_id = fields.Many2one('mrp.bom', string='Bom')
    type = fields.Selection([
        ('normal', 'Manufacture this product'),
        ('phantom', 'Kit')], 'BoM Type',
        default='normal')

    @api.onchange('force_bom_id')
    @api.depends('type')
    def _onchange_force_bom_id(self):
        for record in self:
            if record.force_bom_id:
                record.type = record.force_bom_id.type

    @api.depends('product_id', 'bom_id')
    def _compute_child_bom_id(self):
        products = self.product_id
        if self.force_bom_id:
            bom_by_product = defaultdict(lambda: self.env['mrp.bom'])
            for line in self:
                bom_by_product = {line.product_id: line.force_bom_id}
        else:
            bom_by_product = self.env['mrp.bom']._bom_find(products)
        for line in self:
            if not line.product_id:
                line.child_bom_id = False
            else:
                line.child_bom_id = bom_by_product.get(line.product_id, False)


mrpbomline._compute_child_bom_id = MrpBomLine._compute_child_bom_id
