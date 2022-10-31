# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models, _

import logging

_logger = logging.getLogger(__name__)


class Location(models.Model):
    _inherit = "stock.location"

    def get_putaway_strategy(self, product):
        putaway_location = self.env['stock.location']
        # _logger.info("Block pathway strategy %s" % self._context.get('block_putaway_strategy', False))
        if self._context.get('block_putaway_strategy', False):
            return putaway_location
        return super(Location, self).get_putaway_strategy(product)
