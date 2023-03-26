# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _, tools
from odoo.tools import safe_eval

import logging
_logger = logging.getLogger(__name__)


class MrpWorkorder(models.Model):
    _inherit = 'mrp.workorder'

    def _post_record_production(self):
        if self.final_lot_id and self.product_id and self.product_id.ref_lot:
            render_result = self.product_id.ref_lot
            locals_dict = {
                'save': True,
                'object': self,
            }
            for line in self.active_move_line_ids:
                locals_dict.update({
                    'components': line,
                })
                msg = render_result
                try:
                    render_result = safe_eval(msg, locals_dict)
                except Exception:
                    _logger.info("Failed to render template %r using values %r" % (msg, locals_dict), exc_info=True)
                    continue

                if not render_result:
                    render_result = self.product_id.ref_lot
                    continue

            if render_result:
                self.final_lot_id.ref = render_result
        return True
