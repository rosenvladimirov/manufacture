# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

import requests
import functools

from odoo import api, fields, models, _
from odoo.addons.cmis_field import fields as cmis

# Set system CA Certificates based SSL Certificate Validation by python code
requests.Session = functools.partial(
    requests.Session,
    ca_certs="/etc/ssl/certs/AlfrescoRepository.crt",
    verify=False,
)


class MrpRoutingWorkcenter(models.Model):
    _inherit = 'mrp.routing.workcenter'

    worksheet_alfresco = cmis.CmisFolder()
    worksheet_url = fields.Char("Link to document")
