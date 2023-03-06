# -*- coding: utf-8 -*-
# Part of Odoo. See LICENSE file for full copyright and licensing details.

{
    "name": "Split production",
    "version": "11.0.0.1.0",
    "author": "Rosen Vladimirov",
    "website": "",
    "category": "Tools",
    "depends": [
        "mrp",
        "barcode_mrp_workorder",
        'europlacer',
        'stock_picking_batch',
        'queue_job',
        #"mrp_workcenter_costing",
    ],
    "data": [
        'security/ir.model.access.csv',
        'data/queue_data.xml',
        'views/product_views.xml',
        'views/mrp_workorder_views.xml',
        'views/mrp_production_views.xml',
        'wizards/mrp_collection.xml',
    ],
    'installable': True
}
