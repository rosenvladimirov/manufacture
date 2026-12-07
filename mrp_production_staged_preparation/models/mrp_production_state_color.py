# Copyright 2026 Rosen Vladimirov, Terraros Commerce Ltd.
# License OPL-1 (Odoo Proprietary License v1.0)
"""Цветът на „Подготовка“ в диаграмата (Gantt) на производствените поръчки.

mrp_workorder (EE) добавя ``state_color`` с изчисление, което чете речник
state → цвят БЕЗ ``preparation`` (състоянието на този модул) ⇒ KeyError и
диаграмата на МО-тата не се отваря, щом в периода има МО в подготовка
(Любо 07.12, dev19).

Защо не презаписваме ``_compute_state_color``: mrp_workorder НЕ е в depends
(не е задължителен), значи редът на зареждане между него и нас зависи от
дълбочината в графа на модулите на конкретната база. Ако mrp_workorder се
зареди СЛЕД нас, неговият метод е над нашия в MRO, не вика super и поправката
не се изпълнява. Затова сме едно ниво по-ниско — в ``_compute_field_value``,
който mrp_workorder не пипа: махаме поръчките в подготовка от множеството,
преди стандартното изчисление да види речника. Без mrp_workorder полето го
няма и кодът не се задейства.
"""
from odoo import models

# оранжево: чака одобрението на разкроя, още не е в цеха
PREPARATION_STATE_COLOR = 2


class MrpProduction(models.Model):
    _inherit = "mrp.production"

    def _compute_field_value(self, field):
        if field.name != "state_color" or field.model_name != self._name:
            return super()._compute_field_value(field)
        preparation = self.filtered(lambda p: p.state == "preparation")
        for production in preparation:
            # присвояването е в защитения контекст на изчислението (кешът)
            production.state_color = PREPARATION_STATE_COLOR
        rest = self - preparation
        if rest:
            return super(MrpProduction, rest)._compute_field_value(field)
        return None
