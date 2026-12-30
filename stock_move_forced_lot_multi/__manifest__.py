# Copyright 2025-2026 Rosen Vladimirov, Terraros Commerce Ltd.
# License LGPL-3.0 or later (https://www.gnu.org/licenses/lgpl).

{
    "name": "Stock Move Forced Lot Multi",
    "summary": "Force multiple lots on stock moves from MO to PO",
    "version": "19.0.4.9.0",
    "category": "Warehouse Management",
    "website": "https://github.com/rosenvladimirov/manufacture",
    "author": "Rosen Vladimirov, Terraros Commerce Ltd., Odoo Community Association (OCA)",
    "maintainers": ["rosen-vladimirov"],
    "license": "LGPL-3",
    "application": False,
    "installable": True,
    "depends": [
        "stock",
        "purchase_stock",
        "mrp",
    ],
    "data": [
        "security/ir.model.access.csv",
        "views/stock_lot_views.xml",
        "views/stock_move_views.xml",
        "views/stock_move_forced_lot_wizard_views.xml",
        "views/purchase_order_views.xml",
        "views/mrp_production_views.xml",
        "views/stock_orderpoint_views.xml",
        "views/mrp_bom_views.xml",
        "views/product_template_views.xml",
    ],
}
